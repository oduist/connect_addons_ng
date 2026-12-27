"""Managed SIP option boundaries, shared ingress and normalized call data."""
from odoo.exceptions import ValidationError
from odoo.tests import new_test_user, tagged

from .common import AsteriskTestCommon


@tagged('post_install', '-at_install', 'connect_asterisk')
class TestSIPProfiles(AsteriskTestCommon):
    def setUp(self):
        super().setUp()
        self.settings = self.Settings.sudo().search([], limit=1)
        self.settings.asterisk_managed = True
        self.ext = self.env['connect.asterisk.exten'].create({
            'name': 'Alice', 'number': '101', 'user_id': self.connect_user.id})
        self.trunk = self.env['connect.asterisk.trunk'].create({
            'name': 'Primary', 'host': 'sip.example', 'did_source': 'to', 'caller_source': 'pai',
            'did_strip': 2, 'did_prepend': '+', 'pbx_qualify': 15, 'pbx_codecs': 'alaw, g722,ulaw'})

    def test_export_and_tls_prerequisite(self):
        self.endpoint.write({'asterisk_sip_transport': 'tls', 'pbx_media': 'sdes', 'pbx_symmetric': False})
        self.trunk.write({'pbx_proxy': 'proxy.example', 'pbx_proxy_port': 5070, 'pbx_dtmf': 'info'})
        spec = self.settings._pbx_snapshot()[0]
        trunk = spec['trunks'][0]
        self.assertEqual(trunk['options']['codecs'], ['alaw', 'g722', 'ulaw'])
        self.assertEqual(trunk['source'], 'proxy.example')
        self.assertEqual(trunk['options']['qualify'], 15)
        self.assertEqual(trunk['did_source'], 'to')
        peer = spec['destinations'][0]['peers'][0]
        self.assertFalse(peer['options']['symmetric'])
        self.assertEqual(peer['options']['media'], 'sdes')
        self.settings.asterisk_tls_ready = False
        with self.assertRaises(ValidationError):
            self.settings.action_pbx_apply()
        self.settings.asterisk_tls_ready = True
        self.settings.action_pbx_apply()
        self.assertTrue(self.settings.asterisk_pbx_revision_id)
        self.settings.action_pbx_preview()
        self.assertNotIn(self.endpoint.sudo().asterisk_sip_password, self.settings.asterisk_pbx_preview)

    def test_bad_filtering_and_access(self):
        for bad in (dict(pbx_proxy='x;transport=tcp'), dict(pbx_qualify=-1), dict(pbx_media='sdes'),
                    dict(pbx_codecs='ulaw,g722,ulaw'), dict(pbx_codecs='unknown'), dict(pbx_proxy_port=65536)):
            for rec in (self.endpoint, self.trunk):
                with self.assertRaises(ValidationError), self.env.cr.savepoint():
                    rec.write(bad)
        for bad in (dict(source_host='example:5060'), dict(caller_strip=-1), dict(did_prepend='x,1'),
                    dict(ingress_id=self.trunk.id)):
            with self.assertRaises(ValidationError), self.env.cr.savepoint():
                self.trunk.write(bad)
        employee = new_test_user(self.env, login='sip-staff', groups='base.group_user,connect.group_user')
        self.assertNotIn('pbx_proxy', self.endpoint.with_user(employee).fields_get())

    def test_shared_ingress_must_be_explicit_and_unambiguous(self):
        second = self.trunk.copy({'name': 'Second'})
        with self.assertRaises(ValidationError):
            self.settings._pbx_snapshot()
        second.ingress_id = self.trunk
        self.assertEqual(second._export()['ingress'], self.trunk.id)
        route = self.env['connect.asterisk.route'].create({
            'name': 'Catch all', 'trunk_id': self.trunk.id, 'target_id': self.ext.id})
        other = route.copy({'trunk_id': second.id})
        with self.assertRaises(ValidationError):
            self.settings._pbx_snapshot()
        other.number_id = self.env['connect.asterisk.number'].create({'phone_number': '+15555550101'})
        self.assertEqual(len(self.settings._pbx_snapshot()[0]['routes']), 2)

    def test_incoming_identity_updates_only_the_carrier_leg(self):
        event = self._ami_event('Newchannel', 'header-test', channel='PJSIP/provider-3-00000001',
                                caller='+15551111111', exten='account')
        self.Channel._on_ami_new_channel(event)
        ch = self.Channel._asterisk_get('header-test')
        for variable, value in [('PBX_DID', '+15550000000'), ('PBX_CALLER', self.partner.phone)]:
            self.Channel._on_ami_var_set(dict(event, Event='VarSet', Variable=variable, Value=value))
        self.assertEqual(ch.called, '+15550000000')
        self.assertEqual(ch.call.called, ch.called_number)
        self.assertEqual(ch.call.caller, ch.caller_number)
        self.assertEqual(ch.call.partner, self.partner)
        self.Channel._on_ami_var_set(dict(event, Event='VarSet', Variable='PBX_DID', Value='malformed'))
        self.assertEqual(ch.called, '+15550000000')
        self.Channel._on_ami_new_channel(self._ami_event('Newchannel', 'other-leg', exten='204'))
        self.Channel._on_ami_var_set(dict(event, Event='VarSet', Uniqueid='other-leg',
                                           Variable='PBX_CALLER', Value='+15555550101'))
        self.assertEqual(self.Channel._asterisk_get('other-leg').caller, '101')

    def test_inbound_identity_precedes_matching_and_early_upload_is_finalized(self):
        matched = []
        self.patch(type(self.Call), '_match_call_records',
                   lambda call: matched.append((call.direction, call.caller, call.called)))
        event = self._ami_event('Newchannel', 'header-early', channel='PJSIP/provider-3-00000001',
                                caller='101', exten='101', event_time=1700010000)
        audio = self.env['connect.recording'].create(dict(source='asterisk', call_sid=event['Uniqueid']))
        self.Channel._on_ami_new_channel(event)
        ch = self.Channel._asterisk_get(event['Uniqueid'])
        self.assertFalse(ch.caller_user or ch.called_user)
        self.assertFalse(matched)
        self.assertEqual(audio.channel, ch)
        for variable, value in [('PBX_DID', '+15550000000'), ('PBX_CALLER', self.partner.phone)]:
            self.Channel._on_ami_var_set(dict(event, Event='VarSet', Variable=variable, Value=value))
        self.assertEqual(matched, [('incoming', self.partner.phone, '+15550000000')])
        self.Channel._on_ami_new_channel(event)
        self.Channel._on_ami_new_state(dict(event, ChannelStateDesc='Up'))
        self.Channel._on_ami_hangup(dict(event, Cause='16', EventTime=1700010017))
        self.assertEqual(audio.partner, self.partner)
        self.assertEqual(audio.caller_number, self.partner.phone)
        self.assertEqual(audio.called_number, '+15550000000')
        self.assertEqual(audio.duration, 17)
        self.assertEqual(ch.call.direction, 'incoming')
        self.assertFalse(ch.call.caller_user or ch.call.called_users)

    def test_unmatched_trunk_resolves_on_hangup(self):
        event = self._ami_event('Newchannel', 'unmatched-1', channel='PJSIP/provider-1-00001',
                                caller=self.partner.phone, exten='101')
        self.Channel._on_ami_new_channel(event)
        ch = self.Channel._asterisk_get(event['Uniqueid'])
        self.assertFalse(ch._ready_for_registration())
        self.Channel._on_ami_hangup(dict(event, Cause='21'))
        self.assertTrue(ch._ready_for_registration())
        self.assertEqual(ch.call.partner, self.partner)
        self.assertFalse(ch.called_user)
