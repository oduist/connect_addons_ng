"""Event outbox delivery."""
import asyncio
import json

import httpx
import pytest

from connect_3cx_agent import odoo_client
from connect_3cx_agent.odoo_client import OdooClient


@pytest.fixture(autouse=True)
def no_delay(monkeypatch):
    monkeypatch.setattr(odoo_client, "SEND_FAIL_DELAY", 0)


def make_client(respond):
    client = OdooClient("http://odoo.test", "token", batch_window=0.01)
    client._http = httpx.AsyncClient(
        base_url=client.base, transport=httpx.MockTransport(respond))
    return client


async def test_rejected_event_does_not_block_the_queue():
    accepted = []

    def respond(request):
        if b'"bad"' in request.content:
            return httpx.Response(503, json={"error": "processing_failed"})
        accepted.append(request.content)
        return httpx.Response(200, json={"ok": True})

    client = make_client(respond)
    for entity in ("one", "bad", "two"):
        client.enqueue_event({"event": "remove", "entity": entity})
    await client._collect_batch()
    await asyncio.wait_for(client._deliver_batch(), timeout=5)
    assert len(accepted) == 2
    assert b"one" in accepted[0] and b"two" in accepted[1]
    assert client.outbox_depth() == 0


async def test_outage_keeps_events():
    attempts = []

    def respond(request):
        attempts.append(request)
        if len(attempts) < 10:
            return httpx.Response(503, text="Service Unavailable")
        return httpx.Response(200, json={"ok": True})

    client = make_client(respond)
    client.enqueue_event({"event": "remove", "entity": "one"})
    await client._collect_batch()
    await asyncio.wait_for(client._deliver_batch(), timeout=5)
    assert len(attempts) == 10


async def test_flush_sends_interrupted_batch_and_queue():
    started = asyncio.Event()
    bodies = []

    async def respond(request):
        if not started.is_set():
            started.set()
            await asyncio.Event().wait()
        bodies.append(request.content)
        return httpx.Response(200, json={"ok": True})

    client = make_client(respond)
    client.enqueue_event({"entity": "one"})
    worker = asyncio.create_task(client.outbox_worker())
    await started.wait()
    client.enqueue_event({"entity": "two"})
    worker.cancel()
    await asyncio.gather(worker, return_exceptions=True)
    await client.flush()
    assert b"one" in bodies[0] and b"two" in bodies[0]
    assert client.outbox_depth() == 0


async def test_undelivered_events_survive_a_restart(tmp_path):
    path = tmp_path / "outbox.json"
    client = make_client(lambda request: httpx.Response(502))
    client._batch = [{"entity": "one"}]
    client.enqueue_event({"entity": "two"})
    with pytest.raises(httpx.HTTPStatusError):
        await client.flush()
    client.save_outbox(str(path))
    assert path.stat().st_mode & 0o777 == 0o600

    bodies = []

    def respond(request):
        bodies.append(json.loads(request.content))
        return httpx.Response(200, json={"ok": True})

    client = make_client(respond)
    client.load_outbox(str(path))
    await client.flush()
    assert bodies == [[{"entity": "one"}, {"entity": "two"}]]
    assert not path.exists()
    # Nothing is left to keep.
    client.save_outbox(str(path))
    assert not path.exists()
