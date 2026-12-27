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
