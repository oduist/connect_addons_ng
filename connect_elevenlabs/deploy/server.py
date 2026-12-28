"""Run with python -m deploy.server from the add-on directory."""
import asyncio
import json
import os
from urllib.parse import urlsplit

import httpx
from websockets.asyncio.server import serve
from websockets.exceptions import ConnectionClosed

from .auth import Access
from .session import run_session


class Completions:
    """OpenAI-compatible streaming chat completions."""

    def __init__(self, client, url, model, key='', instruction=''):
        parts = urlsplit(url)
        local = parts.scheme == 'http' and parts.hostname in ('localhost', '127.0.0.1', '::1')
        if ((parts.scheme != 'https' and not local) or not parts.hostname or parts.username
                or parts.fragment or parts.query or not model):
            raise ValueError('Specify an HTTPS or loopback completion endpoint and model.')
        self.client, self.url, self.model, self.instruction = client, url, model, instruction
        self.headers = {'Authorization': 'Bearer ' + key} if key else {}

    async def __call__(self, messages):
        if self.instruction:
            messages = [{'role': 'system', 'content': self.instruction}] + messages
        body = {'messages': messages, 'model': self.model, 'stream': True}
        async with self.client.stream('POST', self.url, headers=self.headers, json=body) as response:
            response.raise_for_status()
            async for line in response.aiter_lines():
                if not line.startswith('data:'):
                    continue
                payload = line[5:].strip()
                if payload == '[DONE]':
                    return
                event = json.loads(payload)
                if event.get('error'):
                    raise ValueError('Completion provider error.')
                for choice in event.get('choices') or []:
                    if choice.get('index', 0) == 0:
                        text = (choice.get('delta') or {}).get('content')
                        if isinstance(text, str) and text:
                            yield text
        raise ValueError('Interrupted completion.')


async def main():
    access = Access(os.environ['ENGINE_PUBLIC_FILE'], os.environ['WORKSPACE_ID'], os.environ['ENGINE_ID'],
                    os.environ['ENGINE_URL'], os.environ.get('REPLAY_DB', 'replay.sqlite3'))
    async with httpx.AsyncClient(follow_redirects=False, trust_env=False, timeout=30) as client:
        complete = Completions(client, os.environ['COMPLETION_URL'], os.environ['COMPLETION_MODEL'],
                               os.getenv('COMPLETION_KEY'), os.getenv('SYSTEM_PROMPT'))

        async def handler(socket):
            try:
                await run_session(socket, complete)
            except ConnectionClosed:
                pass

        async with serve(handler, '127.0.0.1', int(os.getenv('PORT', '8098')),
                         compression=None, max_size=1024 * 1024, max_queue=8,
                         process_request=access.before_upgrade, server_header=None):
            await asyncio.Future()


if __name__ == '__main__':
    asyncio.run(main())
