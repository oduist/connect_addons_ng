"""Runtime changes and reporting without a live Odoo, ESL or host firewall."""
import asyncio
import base64
import json
from unittest.mock import AsyncMock, Mock, call, patch

import httpx
import pytest

from connect_firewall_service import __main__ as service
from connect_firewall_service import ipset_manager, iptables_manager
from connect_firewall_service.config import ServiceSettings, apply_cache_to_settings, load_runtime_cache
from connect_firewall_service.constants import IPSET_BANNED, IPSET_EXPIRE_LONG, IPTABLES_CHAIN
from connect_firewall_service.esl import ESLClient
from connect_firewall_service.esl_handler import ESLHandler
from connect_firewall_service.event_bus import ATTEMPT_WINDOW_SEC, TOP_IP_WINDOW_SEC, EventBus
from connect_firewall_service.http_server import build_app
from connect_firewall_service.odoo_client import OdooClient
from connect_firewall_service.reconciler import Reconciler


@pytest.fixture
def settings(tmp_path):
    return ServiceSettings(
        odoo_url="https://odoo.invalid",
        agent_token="test-token",
        firewall_enabled=False,
        config_cache_path=str(tmp_path / "config.json"),
    )


def test_enable_edit_disable_and_reenable(settings):
    cfg = {"firewall_enabled": True, "firewall_tcp_ports": "5080", "firewall_udp_ports": False}
    odoo = Mock()
    odoo.get = AsyncMock(side_effect=lambda path: cfg if path == "/config" else [])
    sync = Reconciler(settings, odoo)
    with patch.object(ipset_manager, "ensure_set"), \
            patch.object(ipset_manager, "replace_contents", return_value=(0, 0)) as replace, \
            patch.object(iptables_manager, "apply_baseline") as install, \
            patch.object(iptables_manager, "hooks_installed", return_value=True), \
            patch.object(iptables_manager, "teardown") as detach:
        asyncio.run(sync._sync_once("settings"))
        install.assert_called_once_with("5080", "")
        assert replace.call_count == 4
        cfg["firewall_tcp_ports"] = "5090"
        asyncio.run(sync._sync_once("settings"))
        assert install.call_args == call("5090", "")
        asyncio.run(sync._sync_once("settings"))
        assert install.call_count == 2

        cfg["firewall_enabled"] = False
        asyncio.run(sync._sync_once("settings"))
        detach.assert_called_once_with()
        assert not settings.firewall_enabled
        assert load_runtime_cache(settings.config_cache_path)["firewall_enabled"] is False
        asyncio.run(sync._sync_once("all"))
        assert replace.call_count == 4
        cfg["firewall_enabled"] = True
        asyncio.run(sync._sync_once("settings"))
        assert install.call_count == 3
        assert replace.call_count == 8


def test_cache_explicitly_disabled():
    settings = ServiceSettings(odoo_url="https://odoo.invalid", agent_token="test-token")
    apply_cache_to_settings(settings, {"firewall_enabled": False})
    assert "firewall_enabled" in settings.model_fields_set
    with patch.object(iptables_manager, "teardown") as detach:
        Reconciler(settings, Mock()).apply_baseline()
        detach.assert_called_once_with()


def test_retry_when_kernel_update_failed(settings):
    settings.firewall_enabled = True
    sync = Reconciler(settings, Mock())
    with patch("connect_firewall_service.reconciler._install_baseline",
               side_effect=[RuntimeError("busy"), None]) as install:
        with pytest.raises(RuntimeError, match="busy"):
            sync.apply_baseline()
        sync.apply_baseline()
        assert install.call_count == 2


def test_previous_ports_are_removed_without_touching_other_rules():
    other = "-A INPUT -p tcp -m multiport --dports 2222 -j OTHER"
    old = f"-A INPUT -p udp -m multiport --dports 5060,5061 -j {IPTABLES_CHAIN}"
    rules = Mock(stdout=f"-P INPUT ACCEPT\n{other}\n{old}\n{old}\n")
    with patch.object(iptables_manager, "_run", return_value=rules) as run:
        iptables_manager._detach_input("ip6tables")
    remove = call(["ip6tables", "-D", *old.split()[1:]], check=True)
    assert run.call_args_list == [call(["ip6tables", "-S", "INPUT"], check=True), remove, remove]


def test_whitelisted_ip_is_not_banned(settings):
    settings.firewall_enabled = True
    odoo, events = Mock(), EventBus()
    with patch.object(ipset_manager, "is_member",
                      side_effect=lambda name, ip: name == "connect_fw_whitelist"), \
            patch.object(ipset_manager, "add_entry") as add:
        ESLHandler(odoo, events, settings).handle(
            {"Event-Subclass": "sofia::register_failure", "network-ip": "192.0.2.6"})
    add.assert_not_called()
    odoo.enqueue_event.assert_not_called()
    assert not events.recent()


def test_refused_ban_is_reported_as_an_error(settings):
    settings.firewall_enabled = True
    odoo, events = Mock(), EventBus()
    with patch.object(ipset_manager, "_run", return_value=Mock(returncode=1, stderr="full")) as run:
        ESLHandler(odoo, events, settings).handle(
            {"Event-Subclass": "sofia::register_failure", "network-ip": "192.0.2.6"})
    assert odoo.enqueue_event.call_args.args[0]["event_type"] == "service_error"
    assert not events.recent()
    assert not any(c.args[0][1] == "del" for c in run.call_args_list)


@pytest.mark.parametrize("reply", [None, {"error": "x"}])
def test_malformed_list_does_not_wipe_the_live_set(settings, reply):
    settings.firewall_enabled = True
    odoo = Mock()
    odoo.get = AsyncMock(return_value=reply)
    with patch.object(ipset_manager, "replace_contents") as replace:
        with pytest.raises(ValueError):
            asyncio.run(Reconciler(settings, odoo)._sync_once("whitelist"))
    replace.assert_not_called()


def test_failed_sync_is_retried_in_full_by_a_narrow_trigger(settings):
    sync = Reconciler(settings, Mock())
    scopes = []

    async def sync_once(scope):
        scopes.append(scope)
        if len(scopes) == 1:
            raise RuntimeError("Odoo is down")

    async def scenario():
        task = asyncio.create_task(sync.run())
        for expected in (1, 2, 3):
            sync.trigger("whitelist")
            while len(scopes) < expected:
                await asyncio.sleep(0)
        task.cancel()

    with patch.object(sync, "_sync_once", side_effect=sync_once), \
            patch("connect_firewall_service.reconciler.DEBOUNCE_SECONDS", 0):
        asyncio.run(asyncio.wait_for(scenario(), 5))
    assert scopes == ["all", "all", "whitelist"]


@pytest.mark.parametrize("action", [
    lambda: iptables_manager.apply_baseline("5060", "5060"), iptables_manager.teardown])
def test_unusable_ipv4_is_reported_after_ipv6_is_handled(action):
    with patch.object(iptables_manager, "_family_available",
                      side_effect=lambda binary: binary == "ip6tables"), \
            patch.object(iptables_manager, "_run",
                         return_value=Mock(returncode=0, stdout="")) as run:
        with pytest.raises(RuntimeError, match="iptables is unusable"):
            action()
    assert run.called
    assert all(c.args[0][0] == "ip6tables" for c in run.call_args_list)


def test_failed_command_reports_the_reason():
    with patch.object(iptables_manager.subprocess, "run",
                      return_value=Mock(returncode=4, stderr="lock held")):
        with pytest.raises(RuntimeError, match="lock held"):
            iptables_manager._run(["iptables", "-S", "INPUT"], check=True)


def test_empty_token_is_refused():
    with pytest.raises(ValueError):
        ServiceSettings(odoo_url="https://odoo.invalid", agent_token="")


def test_esl_reads_live_timeouts_and_master_switch(settings):
    odoo, events = Mock(), EventBus()
    handler = ESLHandler(odoo, events, settings)
    action = {"Event-Subclass": "sofia::register_failure", "network_ip": "192.0.2.6"}
    with patch.object(ipset_manager, "add_entry") as add, \
            patch.object(ipset_manager, "del_entry"), \
            patch.object(ipset_manager, "is_member", return_value=False):
        handler.handle(action)
        add.assert_not_called()
        odoo.enqueue_event.assert_not_called()
        settings.firewall_enabled = True
        settings.firewall_banned_timeout = 121
        handler.handle(action)
        assert add.call_args.kwargs["timeout"] == 121
        settings.firewall_authenticated_timeout = 456
        handler.handle({**action, "Event-Subclass": "sofia::register"})
        assert add.call_args.kwargs["timeout"] == 456
        settings.firewall_expire_short_timeout = 90
        settings.firewall_expire_long_timeout = 1234
        handler.handle({**action, "Event-Subclass": "sofia::pre_register"})
        assert [c.kwargs["timeout"] for c in add.call_args_list[-2:]] == [90, 1234]
        settings.firewall_enabled = False
        handler.handle(action)
        assert add.call_count == 4


def test_stat_windows_expire_without_readers():
    events = EventBus()
    with patch("connect_firewall_service.event_bus.time.time", return_value=1) as now:
        events.record({"ip": "192.0.2.1", "type": "auto_ban"})
        now.return_value = ATTEMPT_WINDOW_SEC + 2
        events.record({"ip": "192.0.2.2", "type": "auth_success"})
        assert len(events._attempts) == 1
        assert len(events._ip_hits) == 2
        now.return_value += TOP_IP_WINDOW_SEC + 1
        events.record({"type": "challenge"})
        assert not events._attempts
        assert not events._ip_hits


@pytest.mark.parametrize("removed", [False, True])
def test_unban_only_reports_confirmed_removals(settings, removed):
    odoo, events = Mock(), EventBus()
    app = build_app(settings, Mock(), odoo, Mock(), events, 0)

    async def request():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                     base_url="http://test.invalid") as client:
            return await client.delete(
                "/firewall/api/bans/192.0.2.1", headers={"Authorization": "Bearer test-token"})

    with patch.object(ipset_manager, "_run", return_value=Mock(
            returncode=0 if removed else 1, stderr="absent")) as run:
        response = asyncio.run(request())
    commands = [call(["ipset", "del", IPSET_BANNED, "192.0.2.1"])]
    if removed:
        commands.append(call(["ipset", "del", "-exist", IPSET_EXPIRE_LONG, "192.0.2.1"]))
    assert run.call_args_list == commands
    assert response.json() == {"removed": removed}
    assert odoo.enqueue_event.call_count == int(removed)
    assert len(events.recent()) == int(removed)


@pytest.mark.parametrize("ports", ["99999", "1234:100", ",".join(["123"] * 16)])
def test_invalid_ports_leave_current_rules_in_place(ports):
    with patch.object(iptables_manager, "_run") as run:
        with pytest.raises(ValueError):
            iptables_manager.apply_baseline("5080", ports)
        run.assert_not_called()


def test_default_config_is_cached_on_first_sync(settings):
    odoo = Mock()
    odoo.get = AsyncMock(return_value={"firewall_enabled": False})
    sync = Reconciler(settings, odoo)
    with patch.object(iptables_manager, "teardown") as detach:
        asyncio.run(sync._sync_once("settings"))
        detach.assert_called_once_with()
    assert load_runtime_cache(settings.config_cache_path)["firewall_enabled"] is False

def test_both_families_remove_only_owned_hooks_on_disable():
    with patch.object(iptables_manager, "_family_available", return_value=True), \
            patch.object(iptables_manager, "_detach_input") as detach, \
            patch.object(iptables_manager, "_run") as run:
        iptables_manager.teardown()
        assert detach.call_args_list == [call("iptables"), call("ip6tables")]
        run.assert_not_called()


def test_port_ranges_keep_working():
    with patch.object(iptables_manager, "_family_available", return_value=True), \
            patch.object(iptables_manager, "_run", return_value=Mock(returncode=0, stdout="")) as run:
        iptables_manager.apply_baseline("5060:5061,5080", "")
    hooks = [c.args[0] for c in run.call_args_list if "-I" in c.args[0]]
    assert len(hooks) == 2
    assert all("5060:5061,5080" in hook and "tcp" in hook for hook in hooks)


def test_hostile_user_agent_cannot_prevent_a_ban(settings):
    settings.firewall_enabled = True
    handler = ESLHandler(Mock(), EventBus(), settings)
    with patch.object(ipset_manager, "_run", return_value=Mock(returncode=1, stderr="")) as run:
        handler.handle({"Event-Subclass": "sofia::register_failure", "network-ip": "192.0.2.6",
                        "user-agent": 'x"\n' + "\u00e9" * 300})
    add = next(c.args[0] for c in run.call_args_list if c.args[0][1] == "add")
    comment = add[add.index("comment") + 1]
    assert '"' not in comment and "\n" not in comment
    assert len(comment.encode()) <= ipset_manager.MAX_COMMENT_BYTES


@pytest.mark.parametrize("result", ["SUCCESS", "RENEWED"])
def test_authenticated_invite_is_trusted_not_challenged(settings, result):
    settings.firewall_enabled = True
    odoo = Mock()
    handler = ESLHandler(odoo, EventBus(), settings)
    with patch.object(ipset_manager, "add_entry") as add, \
            patch.object(ipset_manager, "del_entry"):
        handler.handle({"Event-Subclass": "sofia::register_attempt", "network-ip": "192.0.2.6",
                        "auth-result": result})
    assert [c.args[0] for c in add.call_args_list] == ["connect_fw_authenticated"]
    odoo.enqueue_event.assert_not_called()


def test_timeouts_stay_within_ipset_limits(settings):
    sync = Reconciler(settings, Mock())
    asyncio.run(sync._apply_settings({
        "firewall_authenticated_timeout": 2592000, "firewall_banned_timeout": 0,
        "firewall_tcp_ports": "5060, 5061,",
    }))
    assert settings.firewall_authenticated_timeout == ipset_manager.MAX_TIMEOUT
    assert settings.firewall_banned_timeout == 86400
    assert settings.firewall_tcp_ports == "5060,5061"


def test_cached_timeouts_stay_within_ipset_limits(settings):
    apply_cache_to_settings(settings, {
        "firewall_banned_timeout": 0, "firewall_authenticated_timeout": 2592000,
        "firewall_expire_short_timeout": 45,
    })
    assert settings.firewall_banned_timeout == 86400
    assert settings.firewall_authenticated_timeout == ipset_manager.MAX_TIMEOUT
    assert settings.firewall_expire_short_timeout == 45


def test_lists_sync_when_ports_are_invalid(settings):
    cfg = {"firewall_enabled": True, "firewall_tcp_ports": "sip"}
    odoo = Mock()
    odoo.get = AsyncMock(side_effect=lambda path: cfg if path == "/config" else [])
    with patch.object(ipset_manager, "ensure_set"), \
            patch.object(ipset_manager, "replace_contents", return_value=(0, 0)) as replace:
        with pytest.raises(ValueError):
            asyncio.run(Reconciler(settings, odoo)._sync_once("all"))
    assert replace.call_count == 4


def test_rejected_rule_is_reported_after_hooks_are_attached():
    def run(args, *, check=False):
        failed = "--match-set" in args
        return Mock(returncode=int(failed), stdout="", stderr="no set match" if failed else "")

    with patch.object(iptables_manager, "_family_available", return_value=True), \
            patch.object(iptables_manager, "_run", side_effect=run) as calls:
        with pytest.raises(RuntimeError, match="no set match"):
            iptables_manager.apply_baseline("5060", "5060")
    assert sum("-I" in c.args[0] for c in calls.call_args_list) == 4


def test_outbox_stamps_events_and_drops_refused_ones():
    received = []

    def respond(request):
        received.append(json.loads(request.content))
        return httpx.Response(400 if len(received) == 1 else 200, json={"ok": True})

    async def scenario():
        client = OdooClient("https://odoo.invalid", "test-token")
        client._http = httpx.AsyncClient(
            base_url=client.base, transport=httpx.MockTransport(respond))
        client.enqueue_event({"event_type": "auto_ban"})
        client.enqueue_event({"event_type": "auth_success"})
        worker = asyncio.create_task(client.outbox_worker())
        while len(received) < 2:
            await asyncio.sleep(0.01)
        worker.cancel()
        await client.close()

    asyncio.run(asyncio.wait_for(scenario(), 5))
    assert [e["event_type"] for e in received] == ["auto_ban", "auth_success"]
    assert all(len(e["ts"]) == 19 for e in received)


def test_non_ascii_credentials(settings):
    settings.dashboard_password = "p\u00e4ss"
    app = build_app(settings, Mock(), Mock(), Mock(is_connected=True), EventBus(), 0)

    async def status(header):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                     base_url="http://test.invalid") as client:
            response = await client.get(
                "/firewall/api/top-ips", headers={"Authorization": header})
            return response.status_code

    basic = base64.b64encode("admin:p\u00e4ss".encode()).decode()
    assert asyncio.run(status("Basic " + basic)) == 200
    assert asyncio.run(status("Bearer \u00e4".encode("latin-1"))) == 401


def test_flushed_hooks_are_reinstalled(settings):
    settings.firewall_enabled = True
    hook = f"-A INPUT -p {{}} -m multiport --dports 5060 -j {IPTABLES_CHAIN}\n"
    listing = Mock(returncode=0, stdout=hook.format("tcp") + hook.format("udp"))
    sync = Reconciler(settings, Mock())
    with patch("connect_firewall_service.reconciler._install_baseline") as install, \
            patch.object(iptables_manager, "_run", return_value=listing):
        sync.apply_baseline()
        sync.apply_baseline()
        assert install.call_count == 1
        listing.stdout = "-P INPUT ACCEPT\n"
        sync.apply_baseline()
        assert install.call_count == 2


def test_escaped_nul_in_user_agent_is_removed():
    body = b"Event-Subclass: sofia::register_failure\nuser-agent: scan%00ner\n\n"

    async def read():
        client = ESLClient("test.invalid", 8021, "")
        client._reader = asyncio.StreamReader()
        client._reader.feed_data(
            b"Content-Length: %d\nContent-Type: text/event-plain\n\n" % len(body) + body)
        return await client._read_message()

    assert asyncio.run(read())["user-agent"] == "scanner"


def test_unanswered_challenges_do_not_extend_the_pass(settings):
    settings.firewall_enabled = True
    handler = ESLHandler(Mock(), EventBus(), settings)
    members = set()
    with patch.object(ipset_manager, "is_member",
                      side_effect=lambda name, ip: (name, ip) in members), \
            patch.object(ipset_manager, "add_entry",
                         side_effect=lambda name, ip, **kw: members.add((name, ip))) as add:
        for _attempt in range(3):
            handler.handle({"Event-Subclass": "sofia::pre_register", "network-ip": "192.0.2.6"})
    names = [c.args[0] for c in add.call_args_list]
    assert names.count("connect_fw_expire_short") == 1
    assert names.count("connect_fw_expire_long") == 3


def test_refused_list_entry_fails_the_sync_after_applying_the_rest(settings):
    settings.firewall_enabled = True
    odoo = Mock()
    odoo.get = AsyncMock(return_value=[
        {"name": "a", "ip_or_cidr": "192.0.2.1"},
        {"name": "b", "ip_or_cidr": "192.0.2.2"},
        {"name": "c", "ip_or_cidr": "2001:db8::1"},
    ])

    def run(args):
        refused = args[1] == "add" and args[3:5] == ["connect_fw_whitelist", "192.0.2.1"]
        return Mock(returncode=int(refused), stdout="", stderr="set is full")

    with patch.object(ipset_manager, "_run", side_effect=run) as calls:
        with pytest.raises(RuntimeError, match="refused 1 entries: 192.0.2.1"):
            asyncio.run(Reconciler(settings, odoo)._sync_lists("all"))
    added = [tuple(c.args[0][3:5]) for c in calls.call_args_list if c.args[0][1] == "add"]
    assert ("connect_fw_whitelist", "192.0.2.2") in added
    assert ("connect_fw_whitelist6", "2001:db8::1") in added
    assert ("connect_fw_blacklist", "192.0.2.1") in added


def test_sync_rewrites_only_changed_comments():
    listing = (
        "Name: x\nMembers:\n"
        '192.0.2.1 packets 0 bytes 0 comment "office"\n'
        '192.0.2.2 packets 0 bytes 0 comment "old"\n'
    )
    with patch.object(ipset_manager, "_run", return_value=Mock(
            returncode=0, stdout=listing, stderr="")) as run:
        assert ipset_manager.replace_contents(
            "x", [("192.0.2.1", "office"), ("192.0.2.2", "new")]) == (0, 0)
    assert [c.args[0] for c in run.call_args_list] == [
        ["ipset", "list", "x"],
        ["ipset", "add", "-exist", "x", "192.0.2.2", "comment", "new"],
    ]


def test_unreadable_set_fails_the_sync():
    with patch.object(ipset_manager, "_run", return_value=Mock(
            returncode=1, stdout="", stderr="Kernel error")) as run:
        with pytest.raises(RuntimeError, match="Kernel error"):
            ipset_manager.replace_contents("x", ["192.0.2.1"])
    run.assert_called_once()


@pytest.mark.parametrize("reply", [None, [], {"error": "x"}])
def test_malformed_config_fails_the_sync(settings, reply):
    odoo = Mock()
    odoo.get = AsyncMock(return_value=reply)
    sync = Reconciler(settings, odoo)
    with patch.object(sync, "apply_baseline") as apply:
        with pytest.raises(ValueError):
            asyncio.run(sync._sync_once("all"))
    apply.assert_not_called()


def test_repeated_ban_errors_are_reported_once_a_minute(settings):
    settings.firewall_enabled = True
    odoo = Mock()
    handler = ESLHandler(odoo, EventBus(), settings)
    event = {"Event-Subclass": "sofia::register_failure", "network-ip": "192.0.2.6"}
    with patch.object(ipset_manager, "_run", return_value=Mock(returncode=1, stderr="full")), \
            patch("connect_firewall_service.esl_handler.time.monotonic") as now:
        for now.return_value in (5, 6, 64, 65):
            handler.handle(event)
    assert odoo.enqueue_event.call_count == 2


def test_shorter_heartbeat_interval_applies_without_waiting(settings):
    settings.firewall_heartbeat_interval = 3600
    odoo = Mock(post=AsyncMock())
    clock = [0.0]

    async def sleep(seconds):
        clock[0] += seconds
        if clock[0] == 20:
            settings.firewall_heartbeat_interval = 30
        if odoo.post.await_count == 2:
            raise asyncio.CancelledError

    with patch.object(ipset_manager, "list_entries_all_families", return_value=[]), \
            patch.object(service.time, "monotonic", side_effect=lambda: clock[0]), \
            patch.object(service.asyncio, "sleep", side_effect=sleep):
        loop = service.heartbeat_loop(
            settings, odoo, Mock(is_connected=True), Mock(last_sync_at=None), 0)
        # Driven by hand: the event loop itself uses the patched clock.
        with pytest.raises(asyncio.CancelledError):
            loop.send(None)
    assert clock[0] == 35


def test_log_level_alias_does_not_stop_the_service(settings):
    settings.log_level = "WARN"
    real_config = service.uvicorn.Config
    created = []

    def config(*args, **kwargs):
        created.append(real_config(*args, **kwargs))
        raise RuntimeError("stop here")

    with patch.object(iptables_manager, "teardown"), \
            patch.object(service.uvicorn, "Config", side_effect=config):
        with pytest.raises(RuntimeError, match="stop here"):
            asyncio.run(service.run(settings))
    assert created
