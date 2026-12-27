# -*- coding: utf-8 -*-
"""connect.twilio.callflow tests (moved from the shared core callflow
suite after the provider model separation, ADR-031)."""
from ast import literal_eval

from lxml import etree

from odoo import Command
from odoo.tests import Form, tagged

from .common import TwilioTestCommon


@tagged('at_install', '-post_install')
class TestTwilioCallflow(TwilioTestCommon):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.callflow = cls.env['connect.twilio.callflow'].create({
            'name': 'Main IVR',
        })

    def test_create_callflow(self):
        self.assertTrue(self.callflow.id)

    def test_defaults(self):
        self.assertEqual(self.callflow.language, 'en-US')
        self.assertEqual(self.callflow.voice, 'Woman')
        self.assertEqual(self.callflow.gather_input_type, 'dtmf')
        self.assertEqual(self.callflow.gather_timeout, 5)
        self.assertEqual(self.callflow.gather_digits, 1)

    def test_gather_input_type_speech_available(self):
        """Twilio callflow natively offers the speech gather modes."""
        keys = [k for k, _ in self.callflow._fields['gather_input_type'].selection]
        self.assertIn('speech', keys)
        self.assertIn('dtmf speech', keys)

    def test_prompt_is_rendered_without_gather(self):
        """Prompt remains a standalone Say when input collection is disabled."""
        self.callflow.write({
            'gather_input': False,
            'prompt_message': 'Please wait while we connect your call.',
        })

        response = str(self.callflow.render(request={'Caller': 'client:test'}))

        self.assertIn('Please wait while we connect your call.', response)
        self.assertNotIn('<Gather', response)

    def test_prompt_field_is_visible_without_gather(self):
        """Callflow form must expose prompts that are played without Gather."""
        view = self.env.ref('connect_twilio.view_twilio_callflow_form')
        arch = etree.fromstring(view.arch_db.encode())
        prompt = arch.xpath("//field[@name='prompt_message']")[0]

        self.assertFalse(
            prompt.xpath("ancestor::group[@invisible='not gather_input']")
        )

    def test_invalid_message_is_aligned_with_gather_settings(self):
        """Gather settings and their validation message share one row."""
        view = self.env.ref('connect_twilio.view_twilio_callflow_form')
        arch = etree.fromstring(view.arch_db.encode())
        gather_settings = arch.xpath("//group[@string='Gather Settings']")[0]
        invalid_message = arch.xpath(
            "//group[@string='Invalid Input Message']"
        )[0]

        self.assertIs(gather_settings.getparent(), invalid_message.getparent())
        self.assertEqual(
            literal_eval(gather_settings.getparent().get('attrs')),
            {'invisible': [('gather_input', '=', False)]}
        )

    def test_callflow_with_choices(self):
        exten = self.env['connect.twilio.exten'].create({'number': '400'})
        self.callflow.write({
            'choices': [
                Command.create({
                    'choice_digits': '1',
                    'exten': exten.id,
                    'speech': 'sales',
                }),
            ],
        })
        self.assertEqual(len(self.callflow.choices), 1)
        self.assertEqual(self.callflow.choices[0].speech, 'sales')

    def test_callflow_with_ring_users(self):
        user1 = self._create_connect_user('tw_ringuser1')
        self.callflow.write({'ring_users': [Command.set([user1.id])]})
        self.assertEqual(len(self.callflow.ring_users), 1)

    def test_ring_group_voicemail_requires_enabled(self):
        self.callflow.write({
            'voicemail_enabled': False,
            'voicemail_prompt': 'Leave a message.',
        })

        response = self.callflow.on_call_action(
            self.callflow.id, {'DialCallStatus': 'no-answer'})

        self.assertNotIn('<Record', str(response))
        self.assertIn('Sorry, I could not connect your call', str(response))

    def test_voicemail_needs_a_prompt_in_the_form(self):
        """Without a prompt the caller hears an error instead of voicemail."""
        form = Form(self.callflow)
        form.voicemail_enabled = True
        with self.assertRaises(AssertionError):
            form.save()
        form.voicemail_prompt = 'Leave a message.'
        form.save()
        self.assertTrue(self.callflow.voicemail_enabled)

    def test_ring_group_voicemail_enabled_records(self):
        self.env['connect.settings'].set_param('api_url', 'https://odoo.test/')
        self.callflow.write({
            'voicemail_enabled': True,
            'voicemail_prompt': 'Leave a message.',
        })

        response = self.callflow.on_call_action(
            self.callflow.id, {'DialCallStatus': 'no-answer'})

        self.assertIn('<Record', str(response))
        self.assertIn('Leave a message.', str(response))

    def test_voicemail_recording_ends_the_call(self):
        """Without an action Twilio replays the voicemail document."""
        self.callflow.write({'voicemail_enabled': True, 'voicemail_prompt': 'Leave a message.'})
        for response in (self.callflow.render(request={'Caller': '+15550100'}),
                         self.callflow.on_call_action(self.callflow.id, {'DialCallStatus': 'busy'})):
            record = etree.fromstring(str(response).encode()).find('Record')
            self.assertIn('/twilio/webhook/callaction', record.get('action'))

    def test_ring_users_without_devices_reach_voicemail(self):
        user = self._create_connect_user('tw_nodevice')
        self.env['connect.twilio.user_callflow'].search([('user', '=', user.id)]).unlink()
        self.callflow.write({'ring_users': [Command.set([user.id])], 'voicemail_enabled': True,
                             'voicemail_prompt': 'Leave a message.'})
        response = str(self.callflow.render(request={'Caller': '+15550100'}))
        self.assertNotIn('<Dial', response)
        self.assertIn('<Record', response)

    def test_speech_choice_ignores_case_and_punctuation(self):
        self.env['connect.settings'].set_param('api_url', 'https://odoo.test/')
        app = self.env['connect.twilio.twiml'].create({
            'name': 'Sales', 'twiml': '<Response><Say>Sales team</Say></Response>'})
        exten = self.env['connect.twilio.exten'].create({
            'number': '8401', 'model': app._name, 'res_id': app.id})
        self.callflow.write({'gather_input': True, 'gather_input_type': 'speech', 'choices': [
            Command.create({'choice_digits': '1', 'exten': exten.id, 'speech': 'sales'})]})
        response = self.callflow.gather_action(self.callflow.id, {'SpeechResult': 'Sales.'})
        self.assertIn('Sales team', str(response))

    def test_speech_choice_prefers_the_longest_phrase(self):
        self.env['connect.settings'].set_param('api_url', 'https://odoo.test/')
        choices = []
        for digit, phrase in (('1', 'support'), ('2', 'technical support')):
            app = self.env['connect.twilio.twiml'].create({
                'name': phrase, 'twiml': '<Response><Say>Route %s</Say></Response>' % digit})
            exten = self.env['connect.twilio.exten'].create({
                'number': '840' + digit, 'model': app._name, 'res_id': app.id})
            choices.append(Command.create({'choice_digits': digit, 'exten': exten.id, 'speech': phrase}))
        self.callflow.write({'gather_input': True, 'gather_input_type': 'dtmf speech', 'choices': choices})
        for answer, route in (({'SpeechResult': 'Technical support, please.'}, 'Route 2'),
                              ({'SpeechResult': 'Support.'}, 'Route 1'), ({'Digits': '1'}, 'Route 1')):
            with self.subTest(answer=answer):
                self.assertIn(route, str(self.callflow.gather_action(self.callflow.id, answer)))

    def test_ring_group_ignores_a_caller_id_of_another_account(self):
        self.env['connect.settings'].sudo().set_param('account_sid', 'AC' + 'c' * 32)
        self.env['connect.twilio.outgoing_callerid'].with_context(skip_validation=True).create({
            'friendly_name': 'Former account', 'number': '+15550100', 'callerid_type': 'number',
            'is_default': True, 'twilio_account_sid': 'AC' + 'd' * 32})
        domain = self.env['connect.twilio.domain'].with_context(no_twilio_create=True).create({
            'friendly_name': 'Ring group', 'subdomain': 'ringgroupcid'})
        agent = self._create_connect_user(
            'tw_ringcid', username='twringcid', domain=domain.id, client_enabled=True)
        self.callflow.ring_users = agent
        response = str(self.callflow.render(request={'Caller': 'client:colleague@example.com'}))
        self.assertNotIn('+15550100', response)
        self.assertIn('default number for caller ID', response)

    def test_ring_group_shows_the_extension_of_a_colleague(self):
        domain = self.env['connect.twilio.domain'].with_context(no_twilio_create=True).create({
            'friendly_name': 'Ring extension', 'subdomain': 'ringgroupexten'})
        agent = self._create_connect_user(
            'tw_ringexten', username='twringexten', domain=domain.id, client_enabled=True)
        self.env['connect.twilio.exten'].create({'number': '8403'})
        self.callflow.ring_users = agent
        for caller in ('8403', '+8403'):
            with self.subTest(caller=caller):
                dial = etree.fromstring(str(self.callflow.render(request={'Caller': caller})).encode()).find('Dial')
                self.assertEqual(dial.get('callerId'), '8403')
                self.assertEqual(dial.xpath("Client/Parameter[@name='From']/@value"), ['8403'])
        response = str(self.callflow.render(request={'Caller': '+15550100'}))
        self.assertNotIn('name="From"', response)

    def test_blank_invalid_message_is_skipped(self):
        self.callflow.write({'gather_input': True, 'invalid_input_message': False})
        response = self.callflow.gather_action(self.callflow.id, {'Digits': '9', 'Caller': '+15550100'})
        root = etree.fromstring(str(response).encode())
        self.assertEqual(root[0].tag, 'Gather')

    def test_copy_does_not_claim_the_extension(self):
        exten = self.env['connect.twilio.exten'].create({
            'number': '8402', 'model': self.callflow._name, 'res_id': self.callflow.id})
        self.assertEqual(self.callflow.exten, exten)
        self.assertFalse(self.callflow.copy().exten)

    def test_create_extension_action(self):
        result = self.callflow.create_extension()
        self.assertEqual(result['res_model'], 'connect.twilio.exten')

    def test_callflow_name_required(self):
        with self.assertRaises(Exception):
            self.env['connect.twilio.callflow'].create({})
