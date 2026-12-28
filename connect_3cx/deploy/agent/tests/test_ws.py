"""Call Control WebSocket loop."""
import asyncio
from unittest.mock import AsyncMock, MagicMock

from websockets.asyncio.server import serve

from connect_3cx_agent import ws as ws_module
from connect_3cx_agent.tcx_api import ThreeCXClient
from connect_3cx_agent.ws import CallControlWS


async def test_reconnect_moves_to_new_pbx(settings, monkeypatch):
    monkeypatch.setattr(ws_module, "BACKOFF_MIN", 0.01)
    seen = {"old": asyncio.Event(), "new": asyncio.Event()}

    def pbx(name):
        async def accept(connection):
            seen[name].set()
            await connection.wait_closed()
        return serve(accept, "127.0.0.1", 0)

    def url(server):
        return "http://127.0.0.1:%d" % server.sockets[0].getsockname()[1]

    async with pbx("old") as old, pbx("new") as new:
        settings.pbx_url = url(old)
        tcx = ThreeCXClient(settings)
        tcx.token = AsyncMock(return_value="tok")
        ws = CallControlWS(tcx=tcx, handler=MagicMock())
        connected = asyncio.Event()
        ws.on_connect = connected.set
        task = asyncio.create_task(ws.run())
        try:
            await asyncio.wait_for(connected.wait(), timeout=5)
            assert seen["old"].is_set()
            settings.pbx_url = url(new)
            ws.handler.registry.confirm_all.assert_not_called()
            await ws.reconnect()
            await asyncio.wait_for(seen["new"].wait(), timeout=5)
            ws.handler.registry.confirm_all.assert_called_once_with()
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
