"""Offline call-control and CDR recovery tests for the Pipecat worker."""
import asyncio
from unittest.mock import AsyncMock, patch

import httpx
import pytest

from connect_pipecat_service.bot import CallState, run_call
from connect_pipecat_service.odoo_client import OdooClient


@pytest.mark.asyncio
async def test_disconnect_waits_for_transfer_reply():
    odoo = AsyncMock()
    state = CallState('leg', 1, odoo)
    stopped = asyncio.Event()
    transferred = asyncio.Event()

    async def transfer(*args):
        stopped.set()
        await transferred.wait()
        return {'ok': True}

    odoo.transfer.side_effect = transfer
    task = asyncio.create_task(state.transfer())
    await stopped.wait()
    disconnect = asyncio.create_task(state.hangup_unless_transferred())
    await asyncio.sleep(0)
    transferred.set()
    assert await task
    await disconnect
    odoo.hangup.assert_not_awaited()


@pytest.mark.asyncio
async def test_rejected_commands_do_not_mark_call_ended():
    odoo = AsyncMock()
    state = CallState('leg', 1, odoo)
    odoo.transfer.return_value = {'ok': False}
    assert not await state.transfer()
    odoo.hangup.side_effect = [{'ok': False}, {'ok': True}]
    assert not await state.hangup_unless_transferred()
    assert not state.hangup_sent
    assert await state.hangup_unless_transferred()
    assert state.hangup_sent


@pytest.mark.asyncio
async def test_startup_error_releases_parked_caller():
    odoo = AsyncMock()
    odoo.get_agent.side_effect = RuntimeError('missing configuration')
    odoo.hangup.return_value = {'ok': True}
    with pytest.raises(RuntimeError, match='missing configuration'):
        await run_call(None, 'leg', 1, odoo)
    odoo.hangup.assert_awaited_once_with('leg')


@pytest.mark.asyncio
async def test_delayed_cdr_and_no_transfer_replay():
    client = OdooClient('https://pbx.invalid', 'test')
    request = httpx.Request('POST', 'https://pbx.invalid')
    missing = httpx.Response(404, request=request)
    ok = httpx.Response(200, request=request, json={'ok': True})
    try:
        with patch.object(client._client, 'request', new_callable=AsyncMock) as send, \
                patch('asyncio.sleep', new_callable=AsyncMock) as sleep:
            send.side_effect = [missing] * 8 + [ok]
            assert await client.post_call_result('leg', 'Hello', '', transferred=True) == {'ok': True}
            assert sleep.await_count == 8
            assert max(call.args[0] for call in sleep.await_args_list) == 30
            send.reset_mock()
            send.side_effect = [httpx.ReadTimeout('unknown outcome'), ok]
            with pytest.raises(RuntimeError):
                await client.transfer('leg', 1)
            assert send.await_count == 1
    finally:
        await client.close()
