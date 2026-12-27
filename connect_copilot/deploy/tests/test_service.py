import asyncio
import os
from unittest import IsolatedAsyncioTestCase
from unittest.mock import patch

from aiohttp import web, WSServerHandshakeError
from aiohttp.test_utils import TestClient, TestServer

import copilot

HEADERS = {'Authorization': 'Bearer ' + 'c' * 40}
CONFIG = {'language': 'ru', 'prompt': 'Listen carefully', 'leg': 'unique'}
FRAME = b'\x11\x00\x22\x00' * 320


class TestService(IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        env = patch.dict(os.environ, COPILOT_TOKEN='c' * 40, DEEPGRAM_API_KEY='test', OPENAI_API_KEY='test')
        env.start()
        self.addCleanup(env.stop)
        self.received = []
        self.failure = False
        upstream = web.Application()
        upstream.router.add_get('/listen', self.listen)
        upstream.router.add_post('/chat', self.chat)
        self.upstream = TestServer(upstream)
        await self.upstream.start_server()
        self.addAsyncCleanup(self.upstream.close)
        urls = patch.multiple(copilot, LISTEN=str(self.upstream.make_url('/listen')),
                              CHAT=str(self.upstream.make_url('/chat')))
        urls.start()
        self.addCleanup(urls.stop)
        self.client = TestClient(TestServer(copilot.application()))
        await self.client.start_server()
        self.addAsyncCleanup(self.client.close)

    async def listen(self, request):
        self.assertEqual(request.query['multichannel'], 'true')
        self.assertEqual(request.query['channels'], '2')
        self.assertEqual(request.query['language'], 'ru')
        ws = web.WebSocketResponse()
        await ws.prepare(request)
        async for message in ws:
            self.assertEqual(message.data, FRAME)
            for index, text, final in [(0, 'Hello', True), (1, 'May', False), (1, 'До пятницы?', True)]:
                await ws.send_json(dict(type='Results', channel_index=[index, 2], is_final=final,
                                        channel={'alternatives': [{'transcript': text}]}))
        return ws

    async def chat(self, request):
        self.received.append(await request.json())
        if self.failure:
            raise web.HTTPServiceUnavailable()
        return web.json_response({'choices': [{'message': {'content': 'Ask what matters.'}}]})

    async def start(self):
        response = await self.client.post('/sessions', headers=HEADERS, json=CONFIG)
        data = await response.json()
        self.path = '/sessions/' + data['key']
        self.media = '/media/' + data['key'] + '/' + data['ticket']
        self.ws = await self.client.ws_connect(self.media)

    async def wait_for(self, field):
        async with asyncio.timeout(4):
            while True:
                result = await self.client.get(self.path, headers=HEADERS)
                data = await result.json()
                if data[field]:
                    return data
                await asyncio.sleep(.03)

    async def test_stereo_to_advice_and_stop(self):
        await self.start()
        await self.ws.send_bytes(FRAME)
        data = await self.wait_for('tip')
        self.assertEqual(data['tip'], 'Ask what matters.')
        self.assertEqual(data['lines'], [{'speaker': 'employee', 'text': 'Hello'},
                                         {'speaker': 'customer', 'text': 'До пятницы?'}])
        self.assertIn('До пятницы?', self.received[0]['messages'][1]['content'])
        self.assertFalse(self.received[0]['store'])
        self.assertNotIn('"May"', self.received[0]['messages'][1]['content'])
        self.assertEqual((await self.client.delete(self.path, headers=HEADERS)).status, 204)
        await self.ws.receive(timeout=2)
        self.assertTrue(self.ws.closed)
        self.assertEqual((await self.client.get(self.path, headers=HEADERS)).status, 410)

    async def test_auth_duplicate_and_expiry(self):
        self.assertEqual((await self.client.post('/sessions', json=CONFIG)).status, 401)
        with patch.object(copilot, 'LEASE', .3):
            await self.start()
            self.assertEqual((await self.client.get(self.path)).status, 401)
            self.assertEqual((await self.client.post('/sessions', headers=HEADERS, json=CONFIG)).status, 409)
            with self.assertRaises(WSServerHandshakeError):
                await self.client.ws_connect(self.media)
            await self.ws.receive(timeout=2)
            self.assertTrue(self.ws.closed)
            self.assertEqual((await self.client.get(self.path, headers=HEADERS)).status, 410)

    async def test_llm_failure_keeps_captions(self):
        self.failure = True
        await self.start()
        await self.ws.send_bytes(FRAME)
        data = await self.wait_for('degraded')
        self.assertEqual(data['state'], 'live')
        self.assertEqual(len(data['lines']), 2)
        self.assertFalse(data['tip'])
        await self.ws.close()
