from datetime import timedelta

from odoo import fields
from odoo.exceptions import AccessError, ValidationError
from odoo.tests import new_test_user, tagged
from odoo.addons.connect.system_parameters import set_system_param

from ..models.provisioning import HEADER, identify, normalize_mac, render_account
from .common import AsteriskTestCommon


MAC = '001565123456'
UA = 'Yealink SIP-T54W 96.86.0.45 00:15:65:12:34:56'
COMMON = 'y000000000096.cfg'


@tagged('post_install', '-at_install', 'connect_asterisk')
class TestProvisioning(AsteriskTestCommon):
    def setUp(self):
        super().setUp()
        self.admin = new_test_user(self.env, login='desk-admin', groups='base.group_user,connect.group_admin')
        self.staff = new_test_user(self.env, login='desk-staff', groups='base.group_user,connect.group_user')
        self.s = self.Settings.sudo().search([], limit=1)
        self.s.asterisk_managed = True
        self.env['connect.asterisk.exten'].create(dict(name='Alice', number='101', user_id=self.connect_user.id))
        set_system_param(self.env, 'web.base.url', 'https://qa.example.org')
        self.model = self.env['connect.asterisk.provisioning'].with_user(self.admin)
        self.values = dict(name='Lobby', endpoint_id=self.endpoint.id, server='sip.example.org',
                           physical_mac='00:15:65:12:34:56')
        self.rec = self.model.create(self.values)
        self._publish()

    def _publish(self):
        self.s.action_pbx_apply()
        self.s.write(dict(asterisk_pbx_applied=self.s.asterisk_pbx_revision_id.id,
                          asterisk_health_seen=fields.Datetime.now()))

    def _get(self, key, filename=MAC + '.cfg', ua=UA, head=False):
        return self.model.sudo()._serve(key['login'], key['password'], ua, filename, head)

    def _detect(self):
        key = self.rec.action_issue()['params']
        self.assertEqual(key['url'], 'https://qa.example.org/connect/asterisk/provision/')
        self.assertEqual(self._get(key, COMMON), (200, HEADER))
        self.assertEqual(self._get(key), (200, HEADER))
        self.assertEqual(self.rec.detected_mac, MAC)
        self.assertEqual(self.rec.phone_model, 'T54W')
        self.assertEqual(self.rec.state, 'detected')
        return key

    def test_only_admin_controls_enrollment(self):
        user = self.rec.with_user(self.staff)
        for func in [lambda: user.create(self.values), lambda: user.search([]), lambda: user.read(['name']),
                     lambda: user.write({'name': 'Lobby B'}), user.action_issue, user.action_approve,
                     user.action_refresh, user.action_revoke, user.unlink, self.rec.unlink]:
            with self.assertRaises(AccessError):
                func()
        with self.assertRaises(ValidationError):
            self.model.create(dict(self.values, state='approved'))
        with self.assertRaises(ValidationError):
            self.rec.write({'state': 'approved'})
        draft = self.model.with_context(default_state='approved').create(self.values)
        self.assertEqual(draft.state, 'draft')
        set_system_param(self.env, 'web.base.url', 'http://qa.example.org')
        with self.assertRaises(ValidationError):
            draft.action_issue()

    def test_discovery_approval_and_single_download(self):
        key = self._detect()
        self.assertNotEqual(self.rec.sudo().token_digest, key['password'])
        self.assertEqual(self._get(dict(key, password='a' * 32)), (401, ''))
        self.assertEqual(self._get(key, '001565111111.cfg'), (404, ''))
        self.assertEqual(self._get(key, ua=UA.replace('54W', '53W')), (404, ''))
        self.rec.physical_mac = '001565111111'
        with self.assertRaises(ValidationError):
            self.rec.action_approve()
        self.rec.physical_mac = MAC
        self.rec.action_approve()
        self.assertEqual(self.rec.approved_by, self.admin)
        with self.assertRaises(ValidationError):
            self.rec.write({'server': 'different.example.org'})
        self.assertEqual(self._get(key, COMMON), (200, HEADER))
        self.assertEqual(self._get(key, head=True), (200, ''))
        self.assertEqual(self.rec.state, 'approved')
        status, cfg = self._get(key)
        self.assertEqual(status, 200)
        self.assertIn('account.1.password = ' + self.endpoint.sudo().asterisk_sip_password + '\r\n', cfg)
        self.assertIn('account.1.sip_server.1.address = sip.example.org\r\n', cfg)
        self.assertIn('account.1.auth_name = 101\r\n', cfg)
        self.assertNotIn('account.2.', cfg)
        self.assertEqual(self.rec.state, 'delivered')
        self.assertFalse(self.rec.sudo().token_digest)
        self.assertFalse(self.rec.reserved_phone)
        self.assertEqual(self._get(key), (401, ''))

    def test_stale_account_never_delivered(self):
        key = self._detect()
        self.s.asterisk_pbx_applied = 0
        with self.assertRaises(ValidationError):
            self.rec.action_approve()
        self.s.asterisk_pbx_applied = self.s.asterisk_pbx_revision_id.id
        self.rec.action_approve()
        self.s.asterisk_health_seen = fields.Datetime.now() - timedelta(minutes=3)
        self.assertEqual(self._get(key), (409, ''))
        self.s.asterisk_health_seen = fields.Datetime.now()
        self.endpoint.pbx_dtmf = 'info'
        self.assertEqual(self._get(key), (409, ''))
        self.endpoint.pbx_dtmf = 'rfc4733'
        self.endpoint.asterisk_sip_password = 'new-password'
        self.assertEqual(self._get(key), (409, ''))
        self._publish()
        self.assertEqual(self._get(key), (409, ''))
        self.rec.action_revoke()
        self.assertEqual(self._get(key), (401, ''))
        self.assertFalse(self.rec.sudo().token_digest)

    def test_revoked_owner_or_expired(self):
        key = self._detect()
        self.rec.action_approve()
        self.endpoint.active = False
        self.assertEqual(self._get(key), (409, ''))
        self.endpoint.active = True
        self.connect_user.user = self.staff
        self.assertEqual(self._get(key), (409, ''))
        self.rec._transition(expires_at=fields.Datetime.now() - timedelta(seconds=1))
        self.assertEqual(self._get(key), (401, ''))
        self.model._expire()
        self.assertEqual(self.rec.state, 'expired')
        self.assertFalse(self.rec.sudo().token_digest)
        self.assertFalse(self.rec.reserved_mac)

    def test_templates_and_transport(self):
        for model, code in [('T46S', 66), ('T46U', 108), ('T53W', 95), ('T54W', 96)]:
            agent = f'Yealink SIP-{model} 96.86.0.45'
            self.assertEqual(identify(agent, f'y{code:012d}.cfg'), (model, False, True))
            self.assertEqual(identify(agent, MAC + '.cfg'), (model, MAC, False))
        for mac in ['ffffffffffff', '000000000000', 'ab12345', '00:15:65:12:34:5X']:
            self.assertFalse(normalize_mac(mac))
        for ua, filename in [(UA, 'y000000000066.cfg'), ('unknown', MAC + '.cfg'), (UA, '../' + MAC + '.cfg')]:
            self.assertIsNone(identify(ua, filename))
        peer = dict(login='101', password='qa-password', transport='tls',
                    options=dict(media='sdes', dtmf='info', proxy='proxy.example.org', proxy_port=5071))
        cfg = render_account('pbx.example.org', '101', peer)
        for part in ['srtp_encryption = 2', 'sip_server.1.transport_type = 2', 'dtmf.type = 2',
                     'outbound_proxy.1.port = 5071', 'sip_server.1.port = 5061']:
            self.assertIn('account.1.' + part + '\r\n', cfg)
        with self.assertRaises(ValidationError):
            render_account('pbx.example.org\naccount.2.enable = 1', '101', peer)
        for transport in ['webrtc', 'udp']:
            with self.assertRaises(ValidationError):
                render_account('pbx.example.org', '101', dict(peer, transport=transport))
