# -*- coding: utf-8 -*-
"""Credentials used to fetch recording media through the Odoo proxy.

An unauthenticated fetch answers 403, the proxy turns that into an error
status, and the browser's audio element reports a 0-second recording — so
the credentials have to reach Twilio, and only Twilio.
"""
from lxml import etree

from odoo.tests import TransactionCase, tagged

from .common import TwilioTestCommon

ACCOUNT_SID = 'ACmediatest'
AUTH_TOKEN = 'media_test_auth_token'


@tagged('at_install', '-post_install')
class TestRecordingMedia(TwilioTestCommon):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.settings = cls.env['connect.settings'].sudo()
        cls.settings.set_param('account_sid', ACCOUNT_SID)
        cls.settings.set_param('auth_token', AUTH_TOKEN)

    def test_twilio_media_is_fetched_with_the_account_credentials(self):
        auth = self.settings.get_media_auth(
            'https://api.twilio.com/2010-04-01/Accounts/{}/Recordings/RE1'
            .format(ACCOUNT_SID))

        self.assertEqual(auth, (ACCOUNT_SID, AUTH_TOKEN))

    def test_external_storage_media_gets_no_twilio_credentials(self):
        """External Storage serves from a bucket: never send the auth token."""
        auth = self.settings.get_media_auth(
            'https://recordings.s3.eu-central-1.amazonaws.com/RE1')

        self.assertIsNone(auth)

    def test_a_lookalike_host_gets_no_credentials(self):
        auth = self.settings.get_media_auth(
            'https://api.twilio.com.evil.example/RE1')

        self.assertIsNone(auth)

    def test_no_credentials_configured_means_anonymous(self):
        for key in ('auth_token', 'twilio_api_key', 'twilio_api_secret'):
            self.settings.set_param(key, False)

        auth = self.settings.get_media_auth(
            'https://api.twilio.com/2010-04-01/Recordings/RE1')

        self.assertIsNone(auth)

    def test_api_key_pair_opens_twilio_media_without_a_token(self):
        self.settings.set_param('auth_token', False)
        self.settings.set_param('twilio_api_key', 'SKmediatest')
        self.settings.set_param('twilio_api_secret', 'media_test_secret')

        self.assertEqual(self.settings.get_media_auth('https://api.twilio.com/2010-04-01/Recordings/RE1'),
                         ('SKmediatest', 'media_test_secret'))
        self.assertIsNone(self.settings.get_media_auth('https://recordings.s3.eu-central-1.amazonaws.com/RE1'))

    def test_credentials_require_internal_access_and_tls(self):
        url = 'https://api.twilio.com/recording'
        self.assertIsNone(self.settings.with_user(self.env.ref('connect.user_connect_webhook')).get_media_auth(url))
        self.assertIsNone(self.settings.get_media_auth('http://api.twilio.com/recording'))


# While modules load, Odoo leaves out views that have no external identifier.
@tagged('post_install', '-at_install')
class TestSharedButtons(TransactionCase):

    def test_shared_buttons_keep_the_conditions_of_another_provider(self):
        for xmlid, button, conditions in (
                ('connect.view_connect_recording_form', 'get_transcript', ('twilio_audio_state', 'twilio_batch_state')),
                ('connect.view_connect_message_form', 'action_retry', ('twilio_exclusion_notice',))):
            view = self.env.ref(xmlid)
            # Applied before the Twilio extension, as an earlier provider would be.
            self.env['ir.ui.view'].create({
                'name': 'other.provider', 'model': view.model, 'inherit_id': view.id, 'priority': 1,
                'arch': '<button name="%s" position="attributes"><attribute name="attrs">'
                        "{'invisible': [('status', '=', 'other_provider')]}</attribute></button>" % button})
            node = etree.fromstring(view.get_combined_arch()).xpath("//button[@name='%s']" % button)[0]
            # attrs cannot be extended on Odoo 16. Containers hold the Twilio
            # conditions, and all of them apply.
            self.assertIn('other_provider', node.get('attrs'))
            containers = ' '.join(parent.get('attrs') or '' for parent in node.iterancestors('div'))
            for condition in conditions:
                self.assertIn(condition, containers)
