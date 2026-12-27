"""Exercise the agent API and the durable HTTP delivery contract."""
import asyncio
from contextlib import suppress
import json
import sqlite3
import time
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest

from connect_asterisk_agent import healthcheck, http_server, odoo_client, pbx
from connect_asterisk_agent.ami import AMIClient
from connect_asterisk_agent.ami_handler import AMIHandler
from connect_asterisk_agent.call_state import CallState
from connect_asterisk_agent.config import AgentSettings
from connect_asterisk_agent.http_server import build_app
from connect_asterisk_agent.odoo_client import OdooClient, PersistentClient


@pytest.mark.parametrize("host,expected", [("0.0.0.0", "127.0.0.1"), ("::", "::1"),
                                            ("10.0.0.10", "10.0.0.10")])
def test_probe_follows_bind_address(monkeypatch, host, expected):
    connection = MagicMock()
    monkeypatch.setattr(healthcheck, "HTTPConnection", connection)
    monkeypatch.setenv("HTTP_BIND_HOST", host)
    monkeypatch.setenv("HTTP_BIND_PORT", "8123")
    reply = connection.return_value.getresponse.return_value.__enter__.return_value
    reply.status = 503
    assert not healthcheck.healthy("/asterisk/healthz")
    connection.assert_called_once_with(expected, 8123, timeout=4)
    connection.return_value.request.assert_called_once_with("GET", "/asterisk/healthz")
    connection.return_value.close.assert_called_once()
    reply.status = 200
    assert healthcheck.healthy("/healthz")


@pytest.mark.parametrize("status,body", [(200, "maintenance"), (204, ""), (201, "OK"), (200, "OK")])
async def test_media_requires_positive_acknowledgement(status, body):
    client = OdooClient("https://odoo.invalid", "token")
    def reply(request):
        assert request.content == b"audio"
        return httpx.Response(status, text=body)
    async with httpx.AsyncClient(base_url=client.base, transport=httpx.MockTransport(reply)) as http:
        client._http = http
        if status == 200 and body == "OK":
            assert await client.put_file("/audio", b"audio") == "OK"
            assert client.last_call_ok
        else:
            with pytest.raises(ValueError, match="acknowledgement"):
                await client.put_file("/audio", b"audio")
            assert not client.last_call_ok


async def test_durable_outbox_replays_in_order_after_missing_ack(tmp_path, monkeypatch):
    monkeypatch.setattr(odoo_client, "SEND_FAIL_DELAY", 0.001)
    db = tmp_path / "events.sqlite"
    client = PersistentClient("https://odoo.invalid", "token", spool=db)
    for n in range(3):
        client.enqueue_event({"Uniqueid": str(n)})
    await client.close()
    client = PersistentClient("https://odoo.invalid", "token", spool=db, batch_size=2, batch_window=0.001)
    batches = []
    def reply(request):
        batches.append([event["Uniqueid"] for event in json.loads(request.content)])
        return httpx.Response(200, json={"ok": len(batches) > 1})
    client._http = httpx.AsyncClient(base_url=client.base, transport=httpx.MockTransport(reply))
    task = asyncio.create_task(client.outbox_worker())
    try:
        async with asyncio.timeout(2):
            while client.outbox_depth():
                await asyncio.sleep(0.005)
        assert batches == [["0", "1"], ["0", "1"], ["2"]]
    finally:
        task.cancel()
        with suppress(asyncio.CancelledError):
            await task
        await client.close()


async def test_control_endpoints_and_liveness(tmp_path, monkeypatch):
    settings = AgentSettings(odoo_url="https://odoo.invalid", agent_token="test", managed_pbx=True)
    ami = AMIClient("localhost", 5038, "test", "test")
    ami.action = AsyncMock(return_value={"Response": "Success"})
    client = OdooClient(settings.odoo_url, settings.agent_token)
    state, recordings, sync = CallState(), MagicMock(), MagicMock()
    recordings.pending_count.return_value = recordings.uploaded_count = 0
    app = build_app(settings, ami, client, AMIHandler(client, state, recordings),
                    state, recordings, sync, time.time())
    monkeypatch.setattr(pbx, "HOME", tmp_path)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://agent") as http:
        assert (await http.get("/healthz")).status_code == 200
        assert (await http.get("/asterisk/healthz")).status_code == 503
        for path in ("/originate", "/ami_action", "/recording_fetch", "/api/supervision", "/sync"):
            assert (await http.post(path, json={})).status_code == 401
        assert (await http.get("/api/status")).status_code == 401
        http.headers["Authorization"] = "Bearer test"
        ami.is_connected = True
        assert (await http.get("/asterisk/healthz")).status_code == 200
        assert (await http.get("/api/status")).json()["outbox_depth"] == 0
        assert (await http.post("/sync", json={"scope": "config"})).status_code == 200
        sync.trigger.assert_called_once_with(scope="config")
        for path in ("/originate", "/ami_action"):
            assert (await http.post(path, content=b"")).status_code == 400
            assert (await http.post(path, json={})).status_code == 400
            assert (await http.post(path, json={"action": {"Action": "Originate"}})).status_code == 403
        ami.action.assert_not_awaited()
        action = dict(Action="Originate", Channel="PJSIP/101", Context="from-internal",
                      Priority=1, Exten="+12025550123")
        assert (await http.post("/originate", json={"action": action})).status_code == 200
        ami.action.assert_awaited_once_with(action, timeout=15)
        status = {"action": {"Action": "CoreStatus"}}
        assert (await http.post("/ami_action", json=status)).status_code == 200
        ami.action.side_effect = TimeoutError("busy")
        assert (await http.post("/ami_action", json=status)).status_code == 502
        assert (await http.post("/originate", json={"action": action})).status_code == 502
        assert (await http.post("/api/supervision", json={})).status_code == 409
        monkeypatch.setattr(http_server, "MONITOR", tmp_path.resolve())
        path = str(tmp_path / "123.1.wav")
        assert (await http.post("/recording_fetch", json={"sid": "123.1"})).status_code == 404
        assert (await http.post("/recording_fetch", json={"sid": "other", "path": path})).status_code == 404
        assert (await http.post("/recording_fetch", json={"sid": "123.1", "path": path})).status_code == 200
        recordings.schedule.assert_called_once_with("123.1", path)
        recordings.enabled = False
        assert (await http.post("/recording_fetch", json={})).status_code == 400
        settings.managed_pbx = False
        assert (await http.post("/api/supervision", json={})).status_code == 404


async def test_malformed_control_requests_are_client_errors():
    settings = AgentSettings(odoo_url="https://odoo.invalid", agent_token="test")
    ami, sync = MagicMock(), MagicMock()
    app = build_app(settings, ami, MagicMock(), MagicMock(), CallState(), MagicMock(), sync, time.time())
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://agent") as http:
        reply = await http.get("/api/status", headers={"Authorization": b"Bearer t\xe9st"})
        assert reply.status_code == 401
        http.headers["Authorization"] = "Bearer test"
        for path in ("/originate", "/ami_action", "/recording_fetch"):
            assert (await http.post(path, json=["unexpected"])).status_code == 400
        bad = {"action": {"Action": "Ping"}, "timeout": "soon"}
        assert (await http.post("/ami_action", json=bad)).status_code == 400
        assert (await http.post("/sync", json={"scope": ["all"]})).status_code == 400
        sync.trigger.assert_not_called()


async def test_outbox_survives_a_transient_database_error(tmp_path, monkeypatch):
    monkeypatch.setattr(odoo_client, "SEND_FAIL_DELAY", 0.001)
    client = PersistentClient("https://odoo.invalid", "token", spool=tmp_path / "events.sqlite", batch_window=0)
    client.enqueue_event({"Uniqueid": "1"})
    client.post = AsyncMock(return_value={"ok": True})
    db, failures = client.db, [sqlite3.OperationalError("disk I/O error")]

    def execute(query, *args):
        if query.startswith("SELECT id") and failures:
            raise failures.pop()
        return db.execute(query, *args)

    client.db = MagicMock(execute=execute, close=db.close)
    task = asyncio.create_task(client.outbox_worker())
    try:
        async with asyncio.timeout(2):
            while client.outbox_depth():
                await asyncio.sleep(0.005)
        client.post.assert_awaited_once()
    finally:
        task.cancel()
        with suppress(asyncio.CancelledError):
            await task
        await client.close()


@pytest.mark.parametrize("online", [True, False])
async def test_shutdown_delivers_events_left_in_memory(online):
    client = OdooClient("https://odoo.invalid", "token", batch_size=2, batch_window=10)
    client.post = AsyncMock(return_value={"ok": True})
    client.last_call_ok = online
    task = asyncio.create_task(client.outbox_worker())
    client.enqueue_event({"Uniqueid": "1"})
    for _ in range(5):
        await asyncio.sleep(0)
    assert client.outbox_depth() == 0
    task.cancel()
    with suppress(asyncio.CancelledError):
        await task
    for uid in ("2", "3"):
        client.enqueue_event({"Uniqueid": uid})
    await client.close()
    sent = [event["Uniqueid"] for call in client.post.await_args_list for event in call.args[1]]
    assert sent == (["1", "2", "3"] if online else [])
