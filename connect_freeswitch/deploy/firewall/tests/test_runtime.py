"""Runtime changes and reporting without a live Odoo, ESL or host firewall."""
import asyncio
from unittest.mock import AsyncMock, Mock, call, patch

import httpx
import pytest

from connect_firewall_service import ipset_manager, iptables_manager
from connect_firewall_service.config import ServiceSettings, apply_cache_to_settings, load_runtime_cache
from connect_firewall_service.constants import IPSET_BANNED, IPTABLES_CHAIN
from connect_firewall_service.esl_handler import ESLHandler
from connect_firewall_service.event_bus import ATTEMPT_WINDOW_SEC, TOP_IP_WINDOW_SEC, EventBus
from connect_firewall_service.http_server import build_app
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
    run.assert_called_once_with(["ipset", "del", IPSET_BANNED, "192.0.2.1"])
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
