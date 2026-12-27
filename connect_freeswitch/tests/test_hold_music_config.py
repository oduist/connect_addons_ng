# -*- coding: utf-8 -*-
from lxml import etree

from odoo.tests.common import TransactionCase, tagged
from odoo.tools import file_open


@tagged("post_install", "-at_install")
class TestHoldMusicConfig(TransactionCase):

    def test_default_hold_music_has_a_stream_for_every_call_rate(self):
        """mod_fifo drops a caller whose hold music stream cannot be opened."""
        conf = "connect_freeswitch/deploy/freeswitch/conf/"
        with file_open(conf + "vars.xml") as f:
            self.assertIn('data="hold_music=local_stream://moh"', f.read())
        with file_open(conf + "autoload_configs/local_stream.conf.xml", "rb") as f:
            streams = {
                node.get("name"): node.get("path")
                for node in etree.parse(f).iter("directory")
            }
        self.assertEqual(streams.get("moh"), "$${sounds_dir}/music/16000")
        with file_open("connect_freeswitch/deploy/docker-entrypoint.sh") as f:
            self.assertIn('mkdir -p "$SOUNDS_DIR/music/16000"', f.read())

    def test_cdr_delivery_is_time_limited(self):
        """mod_xml_cdr has no default limit and blocks the ended call's session."""
        with file_open("connect_freeswitch/deploy/freeswitch/conf/"
                       "autoload_configs/xml_cdr.conf.xml", "rb") as f:
            params = {
                node.get("name"): node.get("value")
                for node in etree.parse(f).iter("param")
            }
        self.assertGreater(int(params.get("timeout", 0)), 0)

    def test_startup_wait_accepts_any_odoo_certificate(self):
        """The probe must not be stricter than mod_xml_curl."""
        with file_open("connect_freeswitch/deploy/docker-entrypoint.sh") as f:
            self.assertRegex(f.read(), r"until wget [^\n]*--no-check-certificate")

    def test_inbound_fallback_never_reaches_internal_routing(self):
        """A transfer to "default" could dial the called number back out."""
        with file_open("connect_freeswitch/deploy/freeswitch/conf/"
                       "dialplan/default.xml", "rb") as f:
            public = etree.parse(f).find("context[@name='public']")
        self.assertEqual(
            [(node.get("application"), node.get("data")) for node in public.iter("action")],
            [("respond", "503")])
