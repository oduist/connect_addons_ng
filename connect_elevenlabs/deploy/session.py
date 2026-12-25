"""Speech Engine upstream protocol. No Odoo or network dependencies."""
import asyncio
import json
from contextlib import suppress


def conversation(events):
    if not isinstance(events, list) or not events or len(events) > 1024:
        raise ValueError('Invalid history.')
    messages = []
    for event in events:
        role = {'user': 'user', 'agent': 'assistant'}.get(event.get('role'))
        if not role or not isinstance(event.get('content'), str):
            raise ValueError('Invalid turn.')
        messages.append({'role': role, 'content': event['content']})
    return messages


async def run_session(socket, complete):
    latest = -1
    task = None

    async def send(kind, **values):
        await socket.send(json.dumps(dict(type=kind, **values), ensure_ascii=False))

    async def reply(uid, messages):
        try:
            async with asyncio.timeout(90):
                async for text in complete(messages):
                    if uid != latest:
                        return
                    if text:
                        await send('agent_response', event_id=uid, content=text, is_final=False)
                if uid == latest:
                    await send('agent_response', event_id=uid, content='', is_final=True)
        except Exception:
            # Never include upstream error bodies, prompts or tokens in close reasons.
            await socket.close(1011, 'Completion unavailable')

    async def interrupt():
        if task:
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task

    try:
        init = json.loads(await asyncio.wait_for(socket.recv(), 10))
        if init.get('type') != 'init' or not init.get('conversation_id'):
            raise ValueError('Expected init.')
        await send('init_ack', auth_scheme='ml-dsa-44')
        while True:
            event = json.loads(await asyncio.wait_for(socket.recv(), 120))
            kind = event.get('type')
            if kind == 'ping':
                await send('pong')
            elif kind in ('close', 'error'):
                return
            elif kind == 'user_transcript':
                uid = event['event_id']
                if type(uid) is not int or uid < 0:
                    raise ValueError('Invalid event ID.')
                if uid <= latest:
                    continue
                latest = uid
                await interrupt()
                messages = conversation(event['user_transcript'])
                task = asyncio.create_task(reply(uid, messages))
    except (ValueError, KeyError, TypeError, AttributeError, RecursionError, TimeoutError):
        await socket.close(1008, 'Invalid or inactive session')
    finally:
        await interrupt()
