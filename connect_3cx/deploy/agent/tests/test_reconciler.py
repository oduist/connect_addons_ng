"""Config pull and participant reconciliation."""
from unittest.mock import AsyncMock, MagicMock

from connect_3cx_agent.config import load_runtime_cache, write_private_json
from connect_3cx_agent.handler import CallControlHandler
from connect_3cx_agent.reconciler import (
    Reconciler,
    live_participant_entities,
)
from connect_3cx_agent.state import ParticipantRegistry


def test_live_participant_entities_defensive():
    dump = [
        {"dn": "101", "participants": [{"id": 5}, {"id": 6}]},
        {"number": "102", "participants": [{"id": 1}]},
        {"dn": "103"},                     # no participants key
        {"participants": [{"id": 9}]},     # no dn -> skipped
        "garbage",
    ]
    assert live_participant_entities(dump) == {
        "/callcontrol/101/participants/5",
        "/callcontrol/101/participants/6",
        "/callcontrol/102/participants/1",
    }
    assert live_participant_entities(None) == set()
    assert live_participant_entities({"dn": "101"}) == set()


async def test_reconcile_emits_removes_for_stale(settings):
    registry = ParticipantRegistry()
    registry.on_upsert("/callcontrol/101/participants/5", "101", "5",
                       {"status": "Connected", "callid": 1, "legid": 1})
    registry.on_upsert("/callcontrol/101/participants/6", "101", "6",
                       {"status": "Ringing", "callid": 2, "legid": 1})
    tcx = MagicMock()
    tcx.configured.return_value = True
    tcx.callcontrol_state = AsyncMock(return_value=[
        {"dn": "101", "participants": [{"id": 6}]},
    ])
    odoo = MagicMock()
    handler = CallControlHandler(tcx=tcx, odoo=odoo, registry=registry)
    reconciler = Reconciler(settings=settings, odoo=odoo, tcx=tcx,
                            handler=handler, registry=registry)
    await reconciler.run_once({"participants"})
    events = [call.args[0] for call in odoo.enqueue_event.call_args_list]
    assert len(events) == 1
    assert events[0]["event"] == "remove"
    assert events[0]["entity"] == "/callcontrol/101/participants/5"
    assert registry.active_entities() == {
        "/callcontrol/101/participants/6"}


async def test_config_pull_updates_credentials(settings, tmp_path):
    odoo = MagicMock()
    odoo.get = AsyncMock(return_value={
        "pbx_url": "https://new-pbx.test",
        "client_id": "new-id",
        "client_secret": "new-secret",
        "recordings_enabled": False,
    })
    tcx = MagicMock()
    registry = ParticipantRegistry()
    handler = CallControlHandler(tcx=tcx, odoo=odoo, registry=registry)
    reconciler = Reconciler(settings=settings, odoo=odoo, tcx=tcx,
                            handler=handler, registry=registry)
    await reconciler.run_once({"config"})
    assert settings.pbx_url == "https://new-pbx.test"
    assert settings.client_id == "new-id"
    assert settings.recordings_enabled is False
    tcx.invalidate_token.assert_called()
    cache_path = tmp_path / "config.json"
    assert cache_path.is_file()
    assert "new-secret" in cache_path.read_text()


def make_reconciler(settings, dump, entity_state=None):
    registry = ParticipantRegistry()
    tcx = MagicMock()
    tcx.configured.return_value = True
    tcx.callcontrol_state = AsyncMock(return_value=dump)
    tcx.get_entity = AsyncMock(return_value=entity_state)
    odoo = MagicMock()
    handler = CallControlHandler(tcx=tcx, odoo=odoo, registry=registry)
    return Reconciler(settings=settings, odoo=odoo, tcx=tcx,
                      handler=handler, registry=registry)


async def test_reconcile_recovers_missed_answer(settings):
    entity = "/callcontrol/101/participants/5"
    state = {"id": 5, "status": "Connected", "callid": 1, "legid": 1}
    reconciler = make_reconciler(
        settings, [{"dn": "101", "participants": [state]}], state)
    reconciler.registry.on_upsert(entity, "101", "5",
                                  {"status": "Ringing", "callid": 1})
    await reconciler.run_once({"participants"})
    await reconciler.run_once({"participants"})
    events = [c.args[0]
              for c in reconciler.odoo.enqueue_event.call_args_list]
    assert [e["event"] for e in events] == ["upsert"]
    assert events[0]["answered_at"] is not None


async def test_reconcile_ignores_participant_removed_meanwhile(settings):
    entity = "/callcontrol/101/participants/5"
    reconciler = make_reconciler(settings, [])
    reconciler.registry.on_upsert(entity, "101", "5", {"callid": 1})

    async def dump():
        await reconciler.handler.handle_message(
            {"event": {"event_type": 1, "entity": entity}})
        return []

    reconciler.tcx.callcontrol_state = dump
    await reconciler.run_once({"participants"})
    assert reconciler.odoo.enqueue_event.call_count == 1


async def test_long_live_call_is_not_evicted(settings):
    entity = "/callcontrol/101/participants/5"
    reconciler = make_reconciler(
        settings, [{"dn": "101", "participants": [{"id": 5}]}])
    reconciler.registry.on_upsert(
        entity, "101", "5", {"callid": 1}).created_at = 0
    await reconciler.run_once({"participants"})
    assert reconciler.registry.get(entity) is not None


async def test_cache_holds_only_odoo_values(settings, tmp_path):
    """Env credentials must not come back from the cache after a rotation,
    and a custom state path must not share its file with the cache."""
    settings.state_path = str(tmp_path / "agent.json")
    write_private_json(settings.state_path, {"last_rec_id": 7})
    reconciler = make_reconciler(settings, [])
    reconciler.on_pbx_change = AsyncMock()
    reconciler.odoo.get = AsyncMock(return_value={
        "pbx_url": "https://new-pbx.test", "client_id": "",
        "client_secret": "", "recordings_enabled": False})
    await reconciler.run_once({"config"})
    await reconciler.run_once({"config"})
    cache = tmp_path / "config.json"
    assert load_runtime_cache(str(cache)) == {
        "pbx_url": "https://new-pbx.test", "recordings_enabled": False}
    assert cache.stat().st_mode & 0o777 == 0o600
    assert load_runtime_cache(settings.state_path) == {"last_rec_id": 7}
    reconciler.on_pbx_change.assert_awaited_once_with()


async def test_restart_ends_calls_finished_while_down(settings, tmp_path):
    ended = "/callcontrol/101/participants/5"
    live = "/callcontrol/101/participants/6"
    path = str(tmp_path / "participants.json")
    before = ParticipantRegistry(path=path)
    before.on_upsert(ended, "101", "5",
                     {"status": "Connected", "callid": 1, "legid": 1})
    before.on_upsert(live, "101", "6",
                     {"status": "Connected", "callid": 2, "legid": 1})
    answered_at = before.get(live).answered_at
    before.save()
    state = {"id": 6, "status": "Connected", "callid": 2, "legid": 1}
    reconciler = make_reconciler(
        settings, [{"dn": "101", "participants": [state]}], state)
    reconciler.registry.path = path
    reconciler.registry.load()
    saved_at = reconciler.registry.get(ended).last_seen
    await reconciler.run_once({"participants"})
    events = [c.args[0]
              for c in reconciler.odoo.enqueue_event.call_args_list]
    # The live call is sent again: its last events may have been lost.
    assert [(e["event"], e["entity"]) for e in events] == [
        ("upsert", live), ("remove", ended)]
    assert events[0]["answered_at"] == answered_at
    assert events[1]["state"]["callid"] == 1
    assert events[1]["answered_at"] is not None
    # Not the time of the restart: that would inflate the duration.
    assert events[1]["ts"] == saved_at
    # Once is enough.
    reconciler.odoo.enqueue_event.reset_mock()
    await reconciler.run_once({"participants"})
    reconciler.odoo.enqueue_event.assert_not_called()


async def test_reconcile_detects_reused_participant_id(settings):
    entity = "/callcontrol/101/participants/5"
    state = {"id": 5, "status": "Connected", "callid": 2, "legid": 1}
    reconciler = make_reconciler(
        settings, [{"dn": "101", "participants": [state]}], state)
    old = reconciler.registry.on_upsert(
        entity, "101", "5", {"status": "Connected", "callid": 1, "legid": 1})
    old.answered_at = 100.0
    await reconciler.run_once({"participants"})
    events = [c.args[0]
              for c in reconciler.odoo.enqueue_event.call_args_list]
    assert [(e["event"], e["state"]["callid"]) for e in events] == [
        ("remove", 1), ("upsert", 2)]
    assert events[1]["answered_at"] != 100.0


async def test_call_ended_during_pbx_outage_ends_when_last_seen(settings):
    entity = "/callcontrol/101/participants/5"
    state = {"id": 5, "status": "Connected", "callid": 1, "legid": 1}
    reconciler = make_reconciler(
        settings, [{"dn": "101", "participants": [state]}], state)
    info = reconciler.registry.on_upsert(entity, "101", "5", state)
    info.confirmed_at = 100.0
    await reconciler.run_once({"participants"})
    assert info.confirmed_at > 100.0
    info.confirmed_at = 100.0
    reconciler.registry.confirm_all()
    assert info.confirmed_at > 100.0
    # The connection was lost long before the next successful dump.
    info.confirmed_at = 200.0
    reconciler.tcx.callcontrol_state = AsyncMock(return_value=[])
    await reconciler.run_once({"participants"})
    event = reconciler.odoo.enqueue_event.call_args.args[0]
    assert (event["event"], event["ts"]) == ("remove", 200.0)
