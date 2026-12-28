# -*- coding: utf-8 -*-
from odoo.addons.connect import compat
from odoo.tests import TransactionCase, tagged


@tagged('at_install', '-post_install')
class TestElevenlabsCall(TransactionCase):

    def test_inbound_post_call_uses_core_incoming_direction(self):
        call = self.env['connect.call'].sudo().create_from_elevenlabs_inbound({
            'conversation_id': 'conv_incoming_direction',
            'metadata': {
                'phone_call': {
                    'external_number': '+15550101010',
                    'agent_number': '+15559990000',
                    'call_sid': 'CAelevenlabsincoming',
                },
                'call_duration_secs': 12,
            },
            'analysis': {
                'call_successful': 'success',
                'transcript_summary': 'A short call.',
            },
        })

        self.assertEqual(call.direction, 'incoming')
        self.assertEqual(call.elevenlabs_call_sid, 'CAelevenlabsincoming')

    def _post_call_payload(self, conversation_id, dynamic_variables=None,
                           call_sid='CAelevenlabsincoming'):
        payload = {
            'conversation_id': conversation_id,
            'metadata': {
                'phone_call': {
                    # On the SIP-trunk path EL reports the DID as the external
                    # number and its own agent id as the agent number.
                    'external_number': '+15559990000',
                    'agent_number': 'agent_eltest',
                    'call_sid': call_sid,
                },
                'call_duration_secs': 12,
            },
            'analysis': {
                'call_successful': 'success',
                'transcript_summary': 'A short call.',
            },
            'transcript': [{'role': 'user', 'message': 'Hello there'}],
        }
        if dynamic_variables is not None:
            payload['conversation_initiation_client_data'] = {
                'dynamic_variables': dynamic_variables}
        return payload

    def _ledger_call(self):
        """The call the provider already logged for the leg that reached EL."""
        return self.env['connect.call'].create({
            'caller': '101',
            'called': '777',
            'direction': 'outgoing',
            'status': 'completed',
        })

    def test_post_call_attaches_to_the_call_the_provider_logged(self):
        """One phone call is one ledger record.

        render() hands the ledger call id over as X-Connect-Call-Ref and EL
        echoes it back; creating a second record here logged every agent call
        twice.
        """
        existing = self._ledger_call()
        before = self.env['connect.call'].search_count([])

        call = self.env['connect.call'].sudo().create_from_elevenlabs_inbound(
            self._post_call_payload('conv_attach', dynamic_variables={
                'sip_connect_call_ref': str(existing.id)}))

        self.assertEqual(call, existing)
        self.assertEqual(self.env['connect.call'].search_count([]), before)
        self.assertEqual(call.elevenlabs_conversation_id, 'conv_attach')
        # The provider's view of the call is authoritative: EL reports the DID
        # as the caller on this path.
        self.assertEqual(call.caller, '101')
        self.assertEqual(call.called, '777')

    def test_post_call_attaches_through_the_channel_sid(self):
        """Without the SIP header, the leg's own CallSid still identifies it."""
        existing = self._ledger_call()
        self.env['connect.channel'].create({
            'sid': 'CAsidattach', 'call': existing.id})
        before = self.env['connect.call'].search_count([])

        call = self.env['connect.call'].sudo().create_from_elevenlabs_inbound(
            self._post_call_payload('conv_sid_attach', call_sid='CAsidattach'))

        self.assertEqual(call, existing)
        self.assertEqual(self.env['connect.call'].search_count([]), before)

    def test_sip_did_is_not_the_contact(self):
        self.env['res.partner'].create({'name': 'DID owner', 'phone': '+15559990000'})
        caller = self.env['res.partner'].create({'name': 'Caller', 'phone': '+15551112222'})
        existing = self.env['connect.call'].create({
            'direction': 'incoming', 'caller': caller.phone, 'called': '+15559990000'})
        call = self.env['connect.call'].sudo().create_from_elevenlabs_inbound(
            self._post_call_payload('conv_did', {'sip_connect_call_ref': str(existing.id)}))
        self.assertEqual(call.partner, caller)
        self.assertEqual(call.recording.partner, caller)
        self.assertFalse(call.elevenlabs_recording_widget)

    def test_native_sip_attach_still_creates_a_call(self):
        """No provider leg, no ledger record -- EL is the only source."""
        before = self.env['connect.call'].search_count([])

        call = self.env['connect.call'].sudo().create_from_elevenlabs_inbound(
            self._post_call_payload('conv_native', call_sid='CAnoledgerleg'))

        self.assertEqual(self.env['connect.call'].search_count([]), before + 1)
        self.assertEqual(call.direction, 'incoming')
        self.assertEqual(call.elevenlabs_conversation_id, 'conv_native')

    def test_transcript_lands_on_the_attached_call(self):
        existing = self._ledger_call()

        call = self.env['connect.call'].sudo().create_from_elevenlabs_inbound(
            self._post_call_payload('conv_transcript', dynamic_variables={
                'sip_connect_call_ref': str(existing.id)}))

        recording = self.env['connect.recording'].search([('call', '=', call.id)])
        self.assertEqual(len(recording), 1)
        self.assertIn('Hello there', recording.elevenlabs_transcript)

    def test_caller_returns_to_the_agent_within_one_call(self):
        agent = self.env['connect.elevenlabs_agent'].sudo().create({'name': 'Return', 'agent_uid': 'agent_return'})
        call = self._ledger_call().sudo()
        call.write({'elevenlabs_agent': agent.id, 'status': 'in-progress'})
        leg = self.env['connect.channel'].sudo().create({
            'call': call.id, 'sid': 'CAreturn', 'status': 'in-progress'})
        dynamic = {'sip_connect_call_ref': str(call.id), 'sip_connect_channel_sid': leg.sid}
        tool = {'call_id': str(call.id), 'channel_sid': leg.sid}
        for uid, summary in (('conv_first', 'First visit'), ('conv_second', 'Second visit')):
            # The caller is still on the line, also when a colleague's leg has ended the call.
            call.status = 'completed'
            self.assertEqual(call._elevenlabs_tool_call(tool), call)
            data = dict(self._post_call_payload(uid, dynamic_variables=dynamic, call_sid='CA' + uid),
                        agent_id=agent.agent_uid, analysis={'transcript_summary': summary})
            self.assertEqual(call.create_from_elevenlabs_inbound(data), call)
        self.assertEqual(call.elevenlabs_conversation_id, 'conv_first')
        self.assertIn('First visit', call.elevenlabs_summary)
        recordings = self.env['connect.recording'].search([('call', '=', call.id)])
        self.assertEqual(set(recordings.mapped('sid')), {'conv_first', 'conv_second'})
        recordings.filtered(lambda rec: rec.sid == 'conv_first').elevenlabs_transcript = 'user: First words'
        self.assertEqual(call.elevenlabs_transcript, 'user: First words')
        # The leg alone also identifies the call of a later conversation.
        data = dict(self._post_call_payload('conv_third', call_sid=leg.sid), agent_id=agent.agent_uid)
        self.assertEqual(call.create_from_elevenlabs_inbound(data), call)
        # Events update the oldest row when a SID was logged twice.
        self.env['connect.channel'].sudo().create({'call': call.id, 'sid': leg.sid, 'status': 'in-progress'})
        leg.status = 'completed'
        call.status = 'in-progress'
        self.assertFalse(call._elevenlabs_tool_call(tool))

    def test_transcript_does_not_hide_the_carrier_recording(self):
        existing = self._ledger_call()
        audio = self.env['connect.recording'].with_context(skip_transcription=True).create({
            'call': existing.id, 'media_url': 'https://carrier.example/recording.mp3'})
        call = self.env['connect.call'].sudo().create_from_elevenlabs_inbound(
            self._post_call_payload('conv_audio', dynamic_variables={
                'sip_connect_call_ref': str(existing.id)}))
        compat.invalidate_recordset(call, ['recording', 'recording_widget'])
        self.assertEqual(call.recording, audio)
        self.assertTrue(call.recording_widget)
        self.assertIn('Hello there', call.elevenlabs_transcript)

    def test_redelivery_does_not_duplicate(self):
        existing = self._ledger_call()
        payload = self._post_call_payload('conv_redelivered', dynamic_variables={
            'sip_connect_call_ref': str(existing.id)})
        self.env['connect.call'].sudo().create_from_elevenlabs_inbound(payload)
        before = self.env['connect.call'].search_count([])

        again = self.env['connect.call'].sudo().create_from_elevenlabs_inbound(payload)

        self.assertEqual(again, existing)
        self.assertEqual(self.env['connect.call'].search_count([]), before)
