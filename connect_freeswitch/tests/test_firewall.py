# -*- coding: utf-8 -*-
"""Tests for the firewall-related additions in connect_freeswitch:
models, validation, postcommit triggers, XML-RPC methods, retention cron.

These tests exercise everything that lives inside Odoo. The standalone
firewall service is covered separately by its own unit tests under
connect_freeswitch/deploy/firewall/tests/.
"""
import json
import secrets
from datetime import timedelta
from unittest import mock

from odoo import fields
from odoo.exceptions import AccessError, ValidationError
from odoo.tests import new_test_user, tagged
from odoo.tests.common import HttpCase, TransactionCase


@tagged("post_install", "-at_install", "connect_freeswitch", "firewall")
class TestFirewallModels(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.Whitelist = cls.env["connect.firewall.whitelist"]
        cls.Blacklist = cls.env["connect.firewall.blacklist"]
        cls.Event = cls.env["connect.firewall.event"]
        cls.Agent = cls.env["connect.firewall.agent"]
        cls.Settings = cls.env["connect.settings"].sudo()

    # ------------------------------------------------------------------
    # IP / CIDR validation on whitelist / blacklist
    # ------------------------------------------------------------------

    def test_whitelist_accepts_ipv4(self):
        rec = self.Whitelist.create({"name": "office", "ip_or_cidr": "1.2.3.4"})
        self.assertTrue(rec.id)

    def test_whitelist_accepts_cidr(self):
        rec = self.Whitelist.create({"name": "lan", "ip_or_cidr": "10.0.0.0/8"})
        self.assertTrue(rec.id)

    def test_whitelist_rejects_garbage(self):
        with self.assertRaises(ValidationError):
            self.Whitelist.create({"name": "bad", "ip_or_cidr": "not-an-ip"})

    def test_whitelist_unique(self):
        self.Whitelist.create({"name": "first", "ip_or_cidr": "5.5.5.5"})
        with self.assertRaises(ValidationError):
            self.Whitelist.create({"name": "dup", "ip_or_cidr": "5.5.5.5"})

    def test_duplicates_within_one_batch_rejected(self):
        with self.assertRaises(ValidationError):
            self.Blacklist.create([
                {"name": "a", "ip_or_cidr": "5.5.5.8"},
                {"name": "b", "ip_or_cidr": "5.5.5.8/32"},
            ])

    def test_unarchive_duplicate_rejected(self):
        old = self.Whitelist.create(
            {"name": "old", "ip_or_cidr": "5.5.5.6", "active": False}
        )
        self.Whitelist.create({"name": "new", "ip_or_cidr": "5.5.5.6"})
        with self.assertRaises(ValidationError):
            old.active = True

    def test_archived_entry_never_blocks_a_new_one(self):
        self.Whitelist.create(
            {"name": "old", "ip_or_cidr": "5.5.5.7", "active": False}
        )
        rec = self.Whitelist.with_context(active_test=False).create(
            {"name": "new", "ip_or_cidr": "5.5.5.7"}
        )
        self.assertTrue(rec.id)

    def test_entries_ipset_cannot_store_rejected(self):
        for value in ("0.0.0.0/0", "::/0", "fe80::1%eth0"):
            with self.subTest(value=value), self.assertRaises(ValidationError):
                self.Whitelist.create({"name": "bad", "ip_or_cidr": value})

    def test_blacklist_validation_same_as_whitelist(self):
        with self.assertRaises(ValidationError):
            self.Blacklist.create({"name": "x", "ip_or_cidr": "999.0.0.1"})

    # ------------------------------------------------------------------
    # IPv6 acceptance + canonical normalization (ADR-151)
    # ------------------------------------------------------------------

    def test_whitelist_accepts_ipv6(self):
        rec = self.Whitelist.create(
            {"name": "v6 host", "ip_or_cidr": "2001:db8::10"}
        )
        self.assertTrue(rec.id)

    def test_whitelist_accepts_ipv6_cidr(self):
        rec = self.Whitelist.create(
            {"name": "v6 net", "ip_or_cidr": "2001:db8:1::/64"}
        )
        self.assertTrue(rec.id)

    def test_whitelist_rejects_ipv6_garbage(self):
        with self.assertRaises(ValidationError):
            self.Whitelist.create({"name": "bad", "ip_or_cidr": "2001:db8::zz"})

    def test_blacklist_accepts_ipv6(self):
        rec = self.Blacklist.create(
            {"name": "v6 attacker", "ip_or_cidr": "2001:db8::bad"}
        )
        self.assertTrue(rec.id)

    def test_create_normalizes_ipv6_spelling(self):
        rec = self.Whitelist.create(
            {"name": "v6", "ip_or_cidr": "2001:DB8:0:0:0:0:0:11"}
        )
        self.assertEqual(rec.ip_or_cidr, "2001:db8::11")

    def test_create_strips_host_prefixlen(self):
        rec = self.Whitelist.create({"name": "host", "ip_or_cidr": "6.6.6.6/32"})
        self.assertEqual(rec.ip_or_cidr, "6.6.6.6")

    def test_create_canonicalizes_cidr_host_bits(self):
        rec = self.Whitelist.create({"name": "net", "ip_or_cidr": "40.1.2.3/24"})
        self.assertEqual(rec.ip_or_cidr, "40.1.2.0/24")

    def test_create_unwraps_ipv4_mapped(self):
        rec = self.Whitelist.create(
            {"name": "mapped", "ip_or_cidr": "::ffff:198.51.100.7"}
        )
        self.assertEqual(rec.ip_or_cidr, "198.51.100.7")

    def test_create_unwraps_ipv4_mapped_cidr(self):
        rec = self.Whitelist.create(
            {"name": "mapped cidr", "ip_or_cidr": "::ffff:198.51.100.7/128"}
        )
        self.assertEqual(rec.ip_or_cidr, "198.51.100.7")

    def test_create_unwraps_ipv4_mapped_network(self):
        rec = self.Whitelist.create(
            {"name": "mapped net", "ip_or_cidr": "::ffff:198.51.100.7/120"}
        )
        self.assertEqual(rec.ip_or_cidr, "198.51.100.0/24")

    def test_write_normalizes_ipv6(self):
        rec = self.Whitelist.create({"name": "w", "ip_or_cidr": "41.0.0.1"})
        rec.write({"ip_or_cidr": "2001:DB8::AA/128"})
        self.assertEqual(rec.ip_or_cidr, "2001:db8::aa")

    def test_unique_across_ipv6_spellings(self):
        self.Whitelist.create({"name": "first", "ip_or_cidr": "2001:db8::5"})
        with self.assertRaises(ValidationError):
            self.Whitelist.create(
                {"name": "dup", "ip_or_cidr": "2001:DB8:0:0:0:0:0:5"}
            )


@tagged("post_install", "-at_install", "connect_freeswitch", "firewall")
class TestFirewallSettingsValidation(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.Settings = cls.env["connect.settings"].sudo()

    def test_token_too_short_rejected(self):
        with self.assertRaises(ValidationError):
            self.Settings.set_param("display_firewall_service_token", "1234")

    def test_token_with_forbidden_char_rejected(self):
        # 30 chars but contains '$'
        bad = "a" * 29 + "$"
        with self.assertRaises(ValidationError):
            self.Settings.set_param("display_firewall_service_token", bad)

    def test_ports_the_service_refuses_rejected(self):
        for ports in ("5060;5061", "sip", "0", "70000", "5080:5060",
                      "1:2:3", ",".join(str(5060 + i) for i in range(16))):
            for field in ("firewall_tcp_ports", "firewall_udp_ports"):
                with self.subTest(ports=ports, field=field), \
                        self.assertRaises(ValidationError):
                    self.Settings.set_param(field, ports)

    def test_ports_the_service_installs_accepted(self):
        for ports in (False, "5060", "5060, 5061,", "5060:5080,5090"):
            self.Settings.set_param("firewall_tcp_ports", ports)
            self.assertEqual(
                self.Settings.get_param("firewall_tcp_ports") or False, ports)

    def test_token_strong_accepted(self):
        good = secrets.token_urlsafe(32)
        self.Settings.set_param("display_firewall_service_token", good)
        # After write, the displayed field has been masked; the real one
        # holds our value.
        self.assertEqual(self.Settings.get_param("firewall_service_token"), good)


@tagged("post_install", "-at_install", "connect_freeswitch", "firewall")
class TestFirewallAgentAPI(TransactionCase):
    """XML-RPC entry points the service calls."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.Agent = cls.env["connect.firewall.agent"]
        cls.Whitelist = cls.env["connect.firewall.whitelist"]
        cls.Blacklist = cls.env["connect.firewall.blacklist"]
        cls.Event = cls.env["connect.firewall.event"]
        cls.Settings = cls.env["connect.settings"].sudo()

    def test_fetch_config_returns_required_keys(self):
        cfg = self.Agent.fetch_config()
        for k in (
            "firewall_enabled",
            "firewall_heartbeat_interval",
            "firewall_tcp_ports",
            "firewall_udp_ports",
            "firewall_banned_timeout",
            "firewall_authenticated_timeout",
            "firewall_expire_short_timeout",
            "firewall_expire_long_timeout",
        ):
            self.assertIn(k, cfg, "fetch_config missing key %s" % k)
        self.assertNotIn("firewall_service_token", cfg)

    def test_fetch_whitelist_returns_active_only(self):
        self.Whitelist.create({"name": "on", "ip_or_cidr": "11.0.0.0/24"})
        self.Whitelist.create(
            {"name": "off", "ip_or_cidr": "12.0.0.0/24", "active": False}
        )
        ips = [r["ip_or_cidr"] for r in self.Agent.fetch_whitelist()]
        self.assertIn("11.0.0.0/24", ips)
        self.assertNotIn("12.0.0.0/24", ips)

    def test_fetch_whitelist_carries_note(self):
        self.Whitelist.create(
            {"name": "office", "ip_or_cidr": "13.0.0.0/24", "note": "HQ"}
        )
        rec = next(
            r for r in self.Agent.fetch_whitelist() if r["ip_or_cidr"] == "13.0.0.0/24"
        )
        self.assertEqual(rec["name"], "office")
        self.assertEqual(rec["note"], "HQ")

    def test_fetch_blacklist_returns_active_only(self):
        self.Blacklist.create({"name": "on", "ip_or_cidr": "20.0.0.0/24"})
        self.Blacklist.create(
            {"name": "off", "ip_or_cidr": "21.0.0.0/24", "active": False}
        )
        ips = [r["ip_or_cidr"] for r in self.Agent.fetch_blacklist()]
        self.assertIn("20.0.0.0/24", ips)
        self.assertNotIn("21.0.0.0/24", ips)

    def test_report_event_creates_record(self):
        before = self.Event.search_count([])
        eid = self.Agent.report_event(
            {
                "event_type": "auto_ban",
                "ip": "192.0.2.1",
                "user_agent": "ua",
                "account_id": "1001",
                "details": "test",
            }
        )
        self.assertTrue(eid)
        self.assertEqual(self.Event.search_count([]), before + 1)
        rec = self.Event.browse(eid)
        self.assertEqual(rec.event_type, "auto_ban")
        self.assertEqual(rec.ip, "192.0.2.1")

    def test_report_event_rejects_wrapped_payload(self):
        """The controller passes a JSON object; wrapped RPC args are invalid."""
        before = self.Event.search_count([])
        eid = self.Agent.report_event(
            [{"event_type": "auth_fail", "ip": "192.0.2.2"}]
        )
        self.assertFalse(eid)
        self.assertEqual(self.Event.search_count([]), before)

    def test_report_event_rejects_unknown_type(self):
        self.assertFalse(self.Agent.report_event({"event_type": "nope"}))

    def test_service_methods_denied_to_ordinary_users(self):
        """RPC callers must not bypass the admin-only ACLs."""
        user = new_test_user(self.env, "fw_plain_user", groups="base.group_user")
        agent = self.Agent.with_user(user)
        for call in (
            agent.fetch_config,
            agent.fetch_whitelist,
            agent.fetch_blacklist,
            lambda: agent.report_event({"event_type": "auto_ban"}),
            lambda: agent.report_heartbeat({}),
            lambda: agent.report_applied("192.0.2.1", "unban"),
        ):
            with self.assertRaises(AccessError):
                call()

    def test_report_event_rejects_missing_type(self):
        eid = self.Agent.report_event({"ip": "192.0.2.3"})
        self.assertFalse(eid)

    def test_report_heartbeat_updates_singleton(self):
        self.Agent.report_heartbeat(
            {
                "version": "test-1",
                "esl_connected": True,
                "bans_count": 5,
                "authenticated_count": 2,
                "uptime_seconds": 42,
                "last_sync_at": "2026-01-02 03:04:05",
            }
        )
        rec = self.Agent._get_singleton()
        self.assertEqual(rec.version, "test-1")
        self.assertTrue(rec.esl_connected)
        self.assertEqual(rec.bans_count, 5)
        self.assertEqual(rec.authenticated_count, 2)
        self.assertEqual(rec.uptime_seconds, 42)
        self.assertTrue(rec.last_seen)
        self.assertEqual(
            fields.Datetime.to_string(rec.last_sync_at), "2026-01-02 03:04:05"
        )

    def test_report_applied_logs_event_and_returns_true(self):
        before = self.Event.search_count([])
        ok = self.Agent.report_applied("192.0.2.4", "unban", "ok")
        self.assertTrue(ok)
        # report_applied does not insert a connect.firewall.event itself
        # (it only writes to the agent singleton + sends a bus message);
        # so the count is unchanged.
        self.assertEqual(self.Event.search_count([]), before)


@tagged("post_install", "-at_install", "connect_freeswitch", "firewall")
class TestFirewallPostcommitSync(TransactionCase):
    """Whitelist/blacklist/settings writes must schedule a /firewall/sync."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.Whitelist = cls.env["connect.firewall.whitelist"]
        cls.Settings = cls.env["connect.settings"].sudo()
        # Enable firewall so _trigger_sync actually fires.
        cls.Settings.set_param("firewall_enabled", True)
        cls.Settings.set_param(
            "firewall_service_url", "http://localhost:0/firewall"
        )
        cls.Settings.set_param("firewall_service_token", "x" * 32)

    def _capture_postcommit(self):
        """Return a list that grows with each postcommit callback the
        code under test schedules."""
        calls = []
        # Pending notifications are deduplicated per transaction; drop the
        # ones scheduled by the test setup.
        self.env.cr.postcommit.clear()
        callbacks_cls = type(self.env.cr.postcommit)
        original_add = callbacks_cls.add

        def add(callbacks, callback):
            calls.append(callback)
            return original_add(callbacks, callback)

        return calls, callbacks_cls, add

    def test_whitelist_create_triggers_sync(self):
        calls, callbacks_cls, replacement = self._capture_postcommit()
        with mock.patch.object(callbacks_cls, "add", replacement):
            self.Whitelist.create({"name": "office", "ip_or_cidr": "30.0.0.0/24"})
        self.assertTrue(calls, "create() did not schedule a postcommit callback")

    def test_changes_in_one_transaction_send_one_request(self):
        calls, callbacks_cls, replacement = self._capture_postcommit()
        with mock.patch.object(callbacks_cls, "add", replacement):
            self.Whitelist.create({"name": "a", "ip_or_cidr": "33.0.0.0/24"})
            self.Whitelist.create({"name": "b", "ip_or_cidr": "34.0.0.0/24"})
            self.env["connect.firewall.agent"]._trigger_sync("settings")
        self.assertEqual(len(calls), 1)
        with mock.patch(
            "odoo.addons.connect_freeswitch.models.firewall.requests.post"
        ) as post:
            calls[0]()
        self.assertEqual(post.call_args.kwargs["json"], {"scope": "all"})

    def test_whitelist_write_triggers_sync(self):
        rec = self.Whitelist.create({"name": "office", "ip_or_cidr": "31.0.0.0/24"})
        calls, callbacks_cls, replacement = self._capture_postcommit()
        with mock.patch.object(callbacks_cls, "add", replacement):
            rec.write({"note": "updated"})
        self.assertTrue(calls)

    def test_whitelist_unlink_triggers_sync(self):
        rec = self.Whitelist.create({"name": "office", "ip_or_cidr": "32.0.0.0/24"})
        calls, callbacks_cls, replacement = self._capture_postcommit()
        with mock.patch.object(callbacks_cls, "add", replacement):
            rec.unlink()
        self.assertTrue(calls)


@tagged("post_install", "-at_install", "connect_freeswitch", "firewall")
class TestFirewallEventRetention(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.Event = cls.env["connect.firewall.event"]
        cls.Settings = cls.env["connect.settings"].sudo()

    def test_cron_cleanup_drops_old(self):
        self.Settings.set_param("firewall_event_retention_days", 7)
        old_ts = fields.Datetime.now() - timedelta(days=30)
        keep_ts = fields.Datetime.now() - timedelta(days=1)
        old = self.Event.create(
            {"event_type": "service_started", "ip": "1.1.1.1", "ts": old_ts}
        )
        keep = self.Event.create(
            {"event_type": "service_started", "ip": "2.2.2.2", "ts": keep_ts}
        )
        self.Event._cron_cleanup()
        self.assertFalse(old.exists())
        self.assertTrue(keep.exists())

    def test_cron_cleanup_keeps_events_without_retention(self):
        self.Settings.set_param("firewall_event_retention_days", 0)
        event = self.Event.create({
            "event_type": "service_started",
            "ts": fields.Datetime.now() - timedelta(days=30),
        })
        self.Event._cron_cleanup()
        self.assertTrue(event.exists())


@tagged("post_install", "-at_install", "connect_freeswitch", "firewall")
class TestFirewallEventUnbanAction(TransactionCase):
    """Unban button on auto_ban events: is_banned compute + action method."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.Event = cls.env["connect.firewall.event"]
        cls.Agent = cls.env["connect.firewall.agent"]
        cls.Settings = cls.env["connect.settings"].sudo()
        cls.Settings.set_param("firewall_enabled", True)
        cls.Settings.set_param(
            "firewall_service_url", "http://service.invalid/firewall"
        )
        cls.Settings.set_param("firewall_service_token", "y" * 32)

    def test_is_banned_false_for_non_autoban(self):
        rec = self.Event.create({"event_type": "auth_success", "ip": "1.2.3.4"})
        with mock.patch.object(
            type(self.env["connect.firewall.agent"]),
            "_fetch_live_banned_ips",
            return_value={"1.2.3.4"},
        ) as fetch:
            rec._compute_is_banned()
        fetch.assert_not_called()
        self.assertFalse(rec.is_banned)

    def test_is_banned_true_when_ip_in_live_set(self):
        rec = self.Event.create({"event_type": "auto_ban", "ip": "1.2.3.5"})
        with mock.patch.object(
            type(self.env["connect.firewall.agent"]),
            "_fetch_live_banned_ips",
            return_value={"1.2.3.5"},
        ):
            rec._compute_is_banned()
        self.assertTrue(rec.is_banned)

    def test_action_unban_calls_service(self):
        rec = self.Event.create({"event_type": "auto_ban", "ip": "1.2.3.6"})
        with mock.patch.object(
            type(self.env["connect.firewall.agent"]),
            "_call_service_unban",
            return_value=(True, ""),
        ) as patched:
            action = rec.action_unban_ip()
        patched.assert_called_once()
        # action.tag should be 'display_notification' on success.
        self.assertEqual(action.get("tag"), "display_notification")
        # Closing the action reloads the view and hides the Unban button.
        self.assertEqual(
            action["params"]["next"]["type"], "ir.actions.act_window_close")

    def test_unban_url_quotes_ipv6(self):
        """IPv6 colons must be percent-encoded in the DELETE URL path."""
        with mock.patch(
            "odoo.addons.connect_freeswitch.models.firewall.requests.delete",
            return_value=mock.Mock(status_code=200, json=lambda: {"removed": True}),
        ) as patched:
            ok, message = self.Agent._call_service_unban("2001:db8::66")
        self.assertTrue(ok, message)
        called_url = patched.call_args[0][0]
        self.assertIn("/firewall/api/bans/2001%3Adb8%3A%3A66", called_url)

    def test_unban_rejected_by_service(self):
        with mock.patch(
            "odoo.addons.connect_freeswitch.models.firewall.requests.delete",
            return_value=mock.Mock(status_code=200, json=lambda: {"removed": False}),
        ):
            ok, message = self.Agent._call_service_unban("192.0.2.42")
        self.assertFalse(ok)
        self.assertTrue(message)


@tagged("post_install", "-at_install", "connect_freeswitch", "firewall")
class TestFirewallHttpAPI(HttpCase):
    def _post(self, path, body, token):
        return self.url_open(
            "/freeswitch/firewall/api/" + path, data=body, headers={
                "Content-Type": "application/json", "Authorization": "Bearer " + token})

    def test_service_posts_plain_json(self):
        # Odoo 15 takes every JSON body for JSON-RPC unless post_load intervenes.
        token = secrets.token_hex(16)
        self.env["connect.settings"].sudo().set_param("firewall_service_token", token)
        self.assertEqual(self._post("heartbeat", "{}", "wrong").status_code, 401)
        self.assertEqual(self._post("heartbeat", "[]", token).status_code, 400)
        self.assertEqual(self._post("heartbeat", "{", token).status_code, 400)
        response = self._post("heartbeat", json.dumps({"service_version": "1.2.8"}), token)
        self.assertEqual((response.status_code, response.json()), (200, {"ok": True}))
        response = self._post("event", json.dumps({
            "event_type": "auth_fail", "ip": "192.0.2.44"}), token)
        self.assertTrue(response.json()["ok"])
