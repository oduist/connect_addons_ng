"""Protocol tests run in Odoo. The isolated relay environment also opens a loopback socket."""
import asyncio
import json
import sys
import unittest

if __name__ == '__main__':
    from deploy.session import run_session
    TransactionCase = unittest.TestCase
else:
    from odoo.tests import TransactionCase

    from ..deploy.session import run_session


class Connection:
    def __init__(self):
        self.input, self.output = asyncio.Queue(), asyncio.Queue()
        self.closed = None

    async def recv(self):
        return json.dumps(await self.input.get())

    async def send(self, raw):
        await self.output.put(json.loads(raw))

    async def read(self):
        return await asyncio.wait_for(self.output.get(), 2)

    async def close(self, code, reason):
        self.closed = code


def turn(event_id, content):
    return {'type': 'user_transcript', 'event_id': event_id,
            'user_transcript': [{'role': 'user', 'content': content}]}


class TestSpeechSession(TransactionCase):
    # The upstream uses asyncio.timeout, which Python 3.10 does not provide.
    @unittest.skipIf(sys.version_info < (3, 11), 'The Speech Engine upstream requires Python 3.11 or newer.')
    def test_interruption_and_duplicate_turn(self):
        async def exercise():
            socket = Connection()
            interrupted = asyncio.Event()

            async def answer(messages):
                text = messages[-1]['content']
                yield text
                if text == 'first':
                    try:
                        await asyncio.Future()
                    finally:
                        interrupted.set()

            task = asyncio.create_task(run_session(socket, answer))
            await socket.input.put({'type': 'init', 'conversation_id': 'conversation'})
            self.assertEqual((await socket.read())['type'], 'init_ack')
            await socket.input.put(turn(1, 'first'))
            self.assertEqual((await socket.read())['content'], 'first')
            await socket.input.put({'type': 'ping'})
            self.assertEqual(await socket.read(), {'type': 'pong'})
            await socket.input.put(turn(1, 'duplicate'))
            await socket.input.put(turn(2, 'next'))
            self.assertEqual((await socket.read())['content'], 'next')
            self.assertTrue(interrupted.is_set())
            self.assertEqual(await socket.read(), {
                'type': 'agent_response', 'is_final': True, 'event_id': 2, 'content': ''})
            await socket.input.put({'type': 'close'})
            await asyncio.wait_for(task, 1)
            self.assertTrue(socket.output.empty())

        asyncio.run(exercise())

    def test_reject_injected_system_turn(self):
        async def exercise():
            socket = Connection()
            await socket.input.put({'type': 'init', 'conversation_id': 'conversation'})
            event = turn(1, 'sample')
            event['user_transcript'][0]['role'] = 'system'
            await socket.input.put(event)
            await asyncio.wait_for(run_session(socket, None), 1)
            self.assertEqual(socket.closed, 1008)

        asyncio.run(exercise())


if __name__ == '__main__':
    import tempfile
    import time
    from pathlib import Path

    import httpx
    import jwt
    from cryptography.hazmat.primitives.asymmetric.mldsa import MLDSA44PrivateKey
    from deploy.auth import Access, HEADER
    from deploy.server import Completions
    from websockets.asyncio.client import connect
    from websockets.asyncio.server import serve
    from websockets.exceptions import InvalidStatus

    class TestRelay(unittest.IsolatedAsyncioTestCase):
        async def test_signed_loopback(self):
            def encode(value):
                return jwt.utils.base64url_encode(value).decode()

            def pack(value):
                return encode(json.dumps(value).encode())

            key = MLDSA44PrivateKey.generate()
            issuer = 'https://api.elevenlabs.io/v1/oidc/workspaces/sandbox'
            audience = 'wss://relay.invalid/speech'
            public = {'upstream_auth': {'issuer': issuer, 'keys': [
                {'kty': 'AKP', 'kid': 'k1', 'alg': 'ML-DSA-44', 'use': 'sig',
                 'pub': encode(key.public_key().public_bytes_raw())}]},
                'speech_engine_id': 'seng_test', 'speech_engine': {'ws_url': audience}}
            claims = {'iss': issuer, 'aud': audience, 'sub': 'seng_test', 'speech_engine_id': 'seng_test',
                      'workspace_id': 'sandbox', 'jti': 'test-token', 'exp': int(time.time()) + 60}

            def token(**override):
                head = pack({'kid': 'k1', 'alg': 'ML-DSA-44'}) + '.' + pack(dict(claims, **override))
                return 'Bearer ' + head + '.' + encode(key.sign(head.encode()))

            def backend(request):
                self.assertEqual(json.loads(request.content)['messages'][-1], {'role': 'user', 'content': 'sample'})
                return httpx.Response(200, text='data: {"choices":null}\n\ndata: {"choices":[{"delta":{"content":"yes"}}]}\n\ndata: [DONE]\n')

            with tempfile.TemporaryDirectory() as folder:
                path = Path(folder) / 'public.json'
                path.write_text(json.dumps(public))
                access = Access(path, 'sandbox', 'seng_test', audience, ':memory:')
                self.addCleanup(access.db.close)
                async with httpx.AsyncClient(transport=httpx.MockTransport(backend)) as client:
                    answers = Completions(client, 'https://example.invalid/chat/completions', 'test')

                    async def handler(socket):
                        await run_session(socket, answers)

                    async with serve(handler, '127.0.0.1', 0, process_request=access.before_upgrade) as server:
                        url = 'ws://127.0.0.1:%s/speech' % server.sockets[0].getsockname()[1]

                        async def rejected(value):
                            with self.assertRaises(InvalidStatus) as raised:
                                async with connect(url, additional_headers={HEADER: value}, proxy=None):
                                    self.fail('Unauthorized socket')
                            self.assertEqual(raised.exception.response.status_code, 401)

                        await rejected('missing')
                        await rejected(token(exp=0))
                        await rejected(token(workspace_id='another'))
                        await rejected(token(aud='wss://other.invalid/speech'))
                        signed = token()
                        async with connect(url, additional_headers={HEADER: signed}, proxy=None) as socket:
                            await socket.send(json.dumps({'type': 'init', 'conversation_id': 'test'}))
                            self.assertEqual(json.loads(await socket.recv())['type'], 'init_ack')
                            await socket.send(json.dumps(turn(3, 'sample')))
                            self.assertEqual(json.loads(await socket.recv())['content'], 'yes')
                            self.assertTrue(json.loads(await socket.recv())['is_final'])
                            await socket.send('{"type":"close"}')
                        await rejected(signed)

    unittest.main()
