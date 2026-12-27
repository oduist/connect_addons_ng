# -*- coding: utf-8 -*-
"""Tests for CDR call-direction resolution in connect_freeswitch.

Covers issue #43: a call originated via ``fs_cli -x "originate ..."`` (or any
path that doesn't seed ``caller_pbx_user``) was labelled ``incoming`` even
though it left the system outbound. The dialplan stamps the business-logic
direction on the channel via ``odoo_call_direction``; the CDR handler must
honour it instead of FreeSWITCH's transport-level ``<channel_data><direction>``.
"""
from unittest.mock import patch

from odoo.tests import new_test_user, tagged
from odoo.tests.common import TransactionCase

from odoo.addons.connect_freeswitch.controllers.freeswitch_cdr import (
    FreeSwitchCDRController,
)


def _cdr_xml(channel_direction, odoo_call_direction=None, with_variables=True):
    """Build a minimal mod_xml_cdr document for parser tests."""
    variables = ""
    if with_variables:
        extra = ""
        if odoo_call_direction is not None:
            extra = (
                "<odoo_call_direction>%s</odoo_call_direction>"
                % odoo_call_direction
            )
        variables = (
            "<variables>"
            "<uuid>11111111-1111-1111-1111-111111111111</uuid>"
            "%s"
            "</variables>" % extra
        )
    return (
        '<?xml version="1.0"?>'
        "<cdr>"
        "<channel_data><direction>%s</direction></channel_data>"
        "%s"
        "</cdr>" % (channel_direction, variables)
    )


@tagged("post_install", "-at_install", "connect_freeswitch", "cdr_direction")
class TestCdrParseDirection(TransactionCase):
    """`_parse_cdr_xml` must surface odoo_call_direction from <variables>."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.ctrl = FreeSwitchCDRController()

    def test_rejected_bridge_only_overrides_unanswered_normal_clearing(self):
        for disposition, epoch, expected in [
                ("CALL_REJECTED", "0", "CALL_REJECTED"),
                ("NO_ANSWER", "0", "NO_ANSWER"),
                ("SUCCESS", "0", "NORMAL_CLEARING"),
                ("CALL_REJECTED", "123", "NORMAL_CLEARING")]:
            xml = _cdr_xml("inbound").replace(
                '</variables>',
                '<hangup_cause>NORMAL_CLEARING</hangup_cause>'
                '<originate_disposition>%s</originate_disposition>'
                '<answer_epoch>%s</answer_epoch><billsec>0</billsec></variables>' % (disposition, epoch))
            self.assertEqual(self.ctrl._parse_cdr_xml(xml)['hangup_cause'], expected)

    def test_unanswered_leg_is_never_completed(self):
        for direction, cause, disposition, epoch, expected in [
                ("outbound", "NORMAL_CLEARING", "", "0", "NO_ANSWER"),
                ("outbound", "NORMAL_UNSPECIFIED", "", "0", "NO_ANSWER"),
                ("outbound", "USER_BUSY", "", "0", "USER_BUSY"),
                ("outbound", "NORMAL_CLEARING", "", "123", "NORMAL_CLEARING"),
                ("inbound", "NORMAL_CLEARING", "NORMAL_UNSPECIFIED", "0", "NO_ANSWER")]:
            xml = _cdr_xml(direction).replace(
                '</variables>',
                '<hangup_cause>%s</hangup_cause>'
                '<originate_disposition>%s</originate_disposition>'
                '<answer_epoch>%s</answer_epoch><billsec>0</billsec></variables>'
                % (cause, disposition, epoch))
            self.assertEqual(self.ctrl._parse_cdr_xml(xml)['hangup_cause'], expected)

    def test_parses_outgoing_variable(self):
        data = self.ctrl._parse_cdr_xml(
            _cdr_xml("inbound", odoo_call_direction="outgoing"))
        self.assertEqual(data["odoo_call_direction"], "outgoing")
        # Native FS direction is still parsed alongside it.
        self.assertEqual(data["direction"], "inbound")

    def test_parses_inbound_variable(self):
        data = self.ctrl._parse_cdr_xml(
            _cdr_xml("inbound", odoo_call_direction="inbound"))
        self.assertEqual(data["odoo_call_direction"], "inbound")

    def test_absent_variable_is_none(self):
        data = self.ctrl._parse_cdr_xml(
            _cdr_xml("inbound", odoo_call_direction=None))
        self.assertIsNone(data["odoo_call_direction"])

    def test_no_variables_block_is_none(self):
        data = self.ctrl._parse_cdr_xml(
            _cdr_xml("outbound", with_variables=False))
        self.assertIsNone(data["odoo_call_direction"])
        self.assertEqual(data["direction"], "outbound")


@tagged("post_install", "-at_install", "connect_freeswitch", "cdr_direction")
class TestCdrTechnicalDirection(TransactionCase):
    """`_cdr_technical_direction` prefers odoo_call_direction, else native."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.Call = cls.env["connect.call"]

    def test_variable_outgoing_wins_over_native_inbound(self):
        # The exact #43 regression: originate leg is native 'inbound'.
        self.assertEqual(
            self.Call._cdr_technical_direction(
                {"odoo_call_direction": "outgoing", "direction": "inbound"}),
            "outbound-api",
        )

    def test_variable_inbound_maps_to_inbound(self):
        self.assertEqual(
            self.Call._cdr_technical_direction(
                {"odoo_call_direction": "inbound", "direction": "inbound"}),
            "inbound",
        )

    def test_variable_wins_over_conflicting_native(self):
        # Variable is authoritative even when native direction disagrees.
        self.assertEqual(
            self.Call._cdr_technical_direction(
                {"odoo_call_direction": "inbound", "direction": "outbound"}),
            "inbound",
        )

    def test_fallback_native_outbound(self):
        self.assertEqual(
            self.Call._cdr_technical_direction({"direction": "outbound"}),
            "outbound-api",
        )

    def test_fallback_native_inbound(self):
        self.assertEqual(
            self.Call._cdr_technical_direction({"direction": "inbound"}),
            "inbound",
        )

    def test_fallback_empty_defaults_inbound(self):
        self.assertEqual(self.Call._cdr_technical_direction({}), "inbound")


@tagged("post_install", "-at_install", "connect_freeswitch")
class TestCdrLegs(TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.Call = cls.env["connect.call"].sudo()
        cls.cdr = {"caller": "9801", "called": "+15552223344", "duration": 5,
                   "hangup_cause": "NORMAL_CLEARING",
                   "odoo_call_direction": "outgoing"}

    def test_replayed_cdr_does_not_register_the_call_again(self):
        data = dict(self.cdr, uuid="fs-replay")
        with patch.object(type(self.Call), "register_call", autospec=True) as register:
            call_id = self.Call._process_cdr_locked(data)
            self.assertEqual(self.Call._process_cdr_locked(data), call_id)
            register.assert_called_once()

    def test_click_to_call_from_an_extension_pattern(self):
        user = new_test_user(self.env, login="fs_cid_pattern")
        caller = self.env["connect.user"].with_context(no_clear_cache=True).create({
            "user": user.id, "webrtc_enabled": True})
        self.env["connect.freeswitch.exten"].create({
            "number": "98(02|03)", "model": "connect.user", "res_id": caller.id})
        self.env["connect.freeswitch.outgoing_callerid"].search([]).write(
            {"is_default": False})
        gateway = self.env["connect.freeswitch.gateway"].create(
            {"name": "fs_pattern_cid", "proxy": "sip.example"})
        self.env["connect.freeswitch.outgoing_route"].create({
            "name": "Pattern", "pattern": r"^\+997\d+$",
            "gateway": gateway.id, "priority": -1})
        settings = self.env["connect.settings"].sudo()
        settings.set_param("freeswitch_domain", "pbx.example")
        with patch.object(type(settings), "_freeswitch_api", return_value="+OK") as api:
            self.env["connect.call"].with_user(user).originate_call("+9971234")
        command = api.call_args[0][1]
        self.assertNotIn("98(02|03)", command)
        self.assertIn(":origination_caller_id_number=anonymous:", command)
