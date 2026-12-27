from datetime import datetime, timedelta, timezone
import os
from unittest.mock import patch

from odoo import fields
from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tests import tagged

from .common import fixture_number
from .service_http import ACCOUNT, CERT, DOMAIN, DOMAIN_PATH, LinkHTTP, PHONE, SERVICE, WA
from .test_messaging_service import ServiceCommon


def ephemeral_pem(mismatch=False):
    """Build an in-memory matching pair for the HTTP transport, never a deployment credential."""
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import NameOID

    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, 'go.example.org')])
    now = datetime.now(timezone.utc)
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
            .serial_number(x509.random_serial_number()).not_valid_before(now - timedelta(minutes=5))
            .not_valid_after(now + timedelta(days=1)).sign(key, hashes.SHA256()))
    if mismatch:
        key = ec.generate_private_key(ec.SECP256R1())
    private = key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                serialization.NoEncryption())
    return (cert.public_bytes(serialization.Encoding.PEM) + private).decode('ascii')


@tagged('at_install', '-post_install')
class TestLinkDomain(ServiceCommon):
    http = LinkHTTP

    def setUp(self):
        super().setUp()
        self.startPatcher(patch.object(type(self.settings), '_get_message_provider', return_value='twilio'))
        self.link(pool=True)
        self.settings.write({'twilio_manage_links': True, 'twilio_sms_service_id': self.service.id})
        self.service.operation = 'links'
        self.service.action_read_links()
        self.customer = fixture_number(71)
        self.messages = self.env['connect.message'].with_user(self.operator)

    def send(self, **options):
        return self.messages.send(self.customer, 'Track https://shop.example.org/pickup',
                                  twilio_shorten_urls=True, **options)

    def test_domain_read_only_and_matching_account(self):
        self.assertEqual(self.service.link_domain_verified, DOMAIN)
        self.assertIn('go.example.org', self.service.link_report)
        self.assertNotIn('?secret', self.service.link_report)
        self.assertNotIn('private', self.service.link_report)
        self.assertFalse(self.service.link_enabled)
        with self.assertRaises(AccessError):
            self.service.with_user(self.operator).action_read_links()
        self.api.other_domain = True
        with self.assertRaises(UserError):
            self.service.action_read_links()
        self.api.other_domain = False
        self.api.cert.update(domain_sid='DN' + '1' * 32)
        with self.assertRaises(UserError):
            self.service.action_read_links()
        self.api.cert.update(domain_sid=DOMAIN)
        self.api.dns.update(domain_sid='DN' + '1' * 32)
        with self.assertRaises(UserError):
            self.service.action_read_links()
        self.api.dns.pop('domain_sid')
        self.api.cert.update(date_expires='2020-01-01T10:00:00Z')
        self.service.action_read_links()
        self.assertFalse(self.service.link_domain_verified)
        self.assertFalse(self.api.changes)

    def test_dns_and_account_binding_before_association(self):
        self.change('links', link_action='detach')
        self.assertFalse(self.api.associated or self.service.link_enabled)
        self.assertEqual(self.api.changes[-1][:2], ('DELETE', DOMAIN_PATH + '/MessagingServices/' + SERVICE))
        self.api.dns['is_valid'] = False
        self.service.link_action = 'associate'
        with self.assertRaises(ValidationError):
            self.service.action_review_service()
        self.api.dns['is_valid'] = True
        self.change('links', link_action='associate')
        self.assertTrue(self.api.associated)
        self.assertFalse(self.service.link_domain_verified)
        self.service.action_read_links()
        self.assertEqual(self.service.link_domain_verified, DOMAIN)
        self.assertEqual(len(self.api.changes), 2)
        with self.assertRaises(AccessError):
            self.service.write({'link_domain_verified': 'DN' + '2' * 32})
        with self.assertRaises(ValidationError), self.env.cr.savepoint():
            self.service.link_domain_sid = '../other'

    def test_only_confirmed_configuration_is_applied(self):
        self.service.write({'link_action': 'configure', 'link_report_clicks': True,
                            'link_fallback': 'https://shop.example.org/expired', 'link_continue': True})
        self.service.action_review_service()
        with self.assertRaises(UserError):
            self.apply()
        self.service.link_consent = True
        self.service.action_review_service()
        self.settings.twilio_manage_links = False
        with self.assertRaises(UserError):
            self.apply()
        self.settings.twilio_manage_links = True
        self.api.config['callback_url'] = 'https://changed.example.org/'
        with self.assertRaises(UserError):
            self.apply()
        self.assertFalse(self.api.changes)
        self.api.config['disable_https'] = True
        self.change('links')
        self.assertEqual(self.api.changes[-1], (
            'POST', DOMAIN_PATH + '/Config', {
                'CallbackUrl': 'https://site.example.org/twilio/webhook/link_event', 'ContinueOnFailure': 'true',
                'FallbackUrl': 'https://shop.example.org/expired', 'DisableHttps': 'false'}))
        self.assertFalse(self.service.link_enabled)
        self.service.action_read_links()
        self.assertEqual(self.service.link_domain_verified, DOMAIN)

    def test_managed_certificate_requested_only_once(self):
        self.api.cert = None
        self.change('links', link_action='managed', link_consent=True)
        self.assertTrue(self.api.managed)
        self.api.cert = {'domain_sid': DOMAIN, 'requesting': True, 'managed': True}
        with self.assertRaises(UserError):
            self.service.action_review_service()
        self.assertEqual(len(self.api.changes), 1)

    def test_secret_bound_to_review_and_not_stored(self):
        self.service.write({'link_action': 'upload', 'link_consent': True, 'link_confirm_cert': CERT})
        secret_name = 'CONNECT_TWILIO_TLS_%s_%s' % (ACCOUNT, DOMAIN)
        with patch.dict(os.environ, {secret_name: ephemeral_pem(mismatch=True)}):
            with self.assertRaises(ValidationError):
                self.service.action_review_service()
        with patch.dict(os.environ, {secret_name: ephemeral_pem()}):
            self.service.action_review_service()
            self.assertNotIn('BEGIN', self.service.review_preview)
            os.environ[secret_name] = ephemeral_pem()
            with self.assertRaises(UserError):
                self.apply()
            self.assertFalse(self.api.changes)
            self.change('links')
        self.assertTrue(self.api.uploaded)
        self.assertEqual(self.api.changes[-1], ('POST', DOMAIN_PATH + '/Certificate', {'TlsCert': '[present]'}))
        self.assertNotIn('BEGIN', str(self.service.read()[0]))

    def test_certificate_removal_verifies_both_versions_and_detachment(self):
        self.service.write({'link_action': 'remove', 'link_consent': True, 'link_confirm_cert': CERT})
        with self.assertRaises(UserError):
            self.service.action_review_service()
        self.api.associated = False
        self.api.legacy_sid = 'CW' + '9' * 32
        with self.assertRaises(UserError):
            self.service.action_review_service()
        self.api.legacy_sid = CERT
        self.api.cert['managed'] = True
        with self.assertRaises(UserError):
            self.service.action_review_service()
        self.api.cert['managed'] = False
        self.change('links')
        self.assertEqual(self.api.changes, [('DELETE', DOMAIN_PATH + '/Certificate', {})])

    def test_link_shortening_is_explicit_and_domain_pinned(self):
        with self.assertRaises(ValidationError):
            self.send()
        self.service.link_enabled = True
        with self.assertRaises(ValidationError):
            self.messages.send(self.customer, 'No link', twilio_shorten_urls=True)
        self.api.other_domain = True
        with self.assertRaises(UserError):
            self.send()
        self.assertFalse(self.api.changes)
        self.api.other_domain = False
        msg = self.send(twilio_send_at=fields.Datetime.now() + timedelta(hours=4))
        self.assertTrue(msg.twilio_shorten_urls)
        self.assertEqual(msg.sudo().twilio_link_domain_sid, DOMAIN)
        self.assertEqual(self.api.changes[-1][-1]['ShortenUrls'], 'true')
        msg.action_twilio_cancel()
        self.assertEqual(msg.status, 'canceled')
        self.messages.send(self.customer, 'https://shop.example.org/original')
        self.assertNotIn('ShortenUrls', self.api.changes[-1][-1])

    def test_domain_edits_disable_shortening_until_an_admin_enables_it_again(self):
        self.service.link_enabled = True
        self.api.config['callback_url'] = 'https://other.example.org/collect?token=private'
        with self.assertRaisesRegex(ValidationError, 'configuration changed'):
            self.send()
        self.service.action_read_links()
        self.assertFalse(self.service.link_enabled)
        self.assertNotIn('private', self.service.link_report)
        self.service.link_enabled = True
        self.api.config['disable_https'] = True
        with self.assertRaisesRegex(ValidationError, 'configuration changed'):
            self.send()
        self.service.action_read_links()
        self.assertFalse(self.service.link_enabled or self.service.link_domain_verified)
        self.assertFalse(self.api.changes)

    def test_scheduled_shortening_requires_valid_tls_on_the_send_date(self):
        self.api.cert['date_expires'] = (fields.Datetime.now() + timedelta(days=1)).isoformat() + 'Z'
        self.service.action_read_links()
        self.service.link_enabled = True
        with self.assertRaisesRegex(ValidationError, 'certificate expiry'):
            self.send(twilio_send_at=fields.Datetime.now() + timedelta(days=2))
        self.assertFalse(self.api.changes)

    def test_early_preview_and_click_stay_separate_from_delivery_and_feedback(self):
        self.service.link_enabled = True
        events = self.env['connect.twilio.message.event']
        event = {'event_type': 'preview', 'from': PHONE, 'to': self.customer, 'messaging_service_sid': SERVICE,
                 'account_sid': ACCOUNT, 'click_time': fields.Datetime.now().isoformat() + 'Z',
                 'link': 'https://site.example.org/?private', 'user_agent': 'do not persist'}

        def early(row):
            event['sms_sid'] = row['sid']
            events._ingest_link(event)
        self.api.on_send = early
        msg = self.send(twilio_feedback=True)
        self.assertFalse(msg.twilio_link_previewed)
        events._reconcile()
        self.assertTrue(msg.twilio_link_previewed)
        self.assertFalse(msg.twilio_link_clicked)
        events._ingest_link(dict(event, event_type='click', to=fixture_number(72)))
        self.assertFalse(msg.twilio_link_clicked)
        for _ in range(2):
            events._ingest_link(dict(event, event_type='click'))
        self.assertTrue(msg.twilio_link_clicked)
        self.assertEqual(msg.status, 'accepted')
        self.assertEqual(msg.twilio_feedback, 'pending')
        self.assertEqual(msg.twilio_actual_sender, PHONE)
        stored = events.search([('message_sid', '=', msg.message_sid)])
        self.assertEqual(len(stored), 2)
        self.assertNotIn('private', str(stored.read()))
        self.assertNotIn('do not persist', str(stored.read()))

    def test_whatsapp_link_requires_an_existing_window(self):
        self.settings.twilio_wa_service_id = self.service
        self.service.link_enabled = True
        sender = self.env['connect.whatsapp_sender'].create({
            'number': WA.split(':')[1], 'twilio_account_sid': ACCOUNT, 'status': 'ONLINE'})
        with self.assertRaises(ValidationError):
            sender.send_whatsapp(self.customer, 'https://shop.example.org', shorten=True)
        self.messages.sudo().create({'from_number': self.customer, 'to_number': sender.number, 'account_sid': ACCOUNT,
                                     'status': 'received', 'message_type': 'WhatsApp'})
        msg = sender.send_whatsapp(self.customer, 'https://shop.example.org', shorten=True)
        self.assertTrue(msg.twilio_shorten_urls)
        self.assertEqual(self.api.changes[0][2]['From'], WA)
        self.assertEqual(self.api.changes[0][2]['ShortenUrls'], 'true')
