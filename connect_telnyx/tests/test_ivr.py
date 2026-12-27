from xml.etree import ElementTree

from odoo.exceptions import ValidationError
from odoo.tests import tagged

from .common import TelnyxTestCommon


@tagged('post_install', '-at_install')
class TestTelnyxIVR(TelnyxTestCommon):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        prompt = cls.env['connect.telnyx.texml'].with_context(install_mode=True).create({
            'name': 'End test', 'code_type': 'texml', 'texml': '<Response><Say>Destination</Say></Response>',
        })
        cls.ext = cls.env['connect.telnyx.exten'].create({
            'number': '8300', 'dst': f'connect.telnyx.texml,{prompt.id}',
        })
        cls.flow = cls.env['connect.telnyx.callflow'].create({
            'name': 'Menu', 'gather_input': True, 'gather_attempts': 2, 'gather_input_type': 'dtmf speech',
            'choices': [(0, 0, {'choice_digits': '1', 'speech': 'sales', 'exten': cls.ext.id})],
            'silence_action': 'retry', 'exhausted_action': 'hangup', 'exhausted_message': 'Goodbye',
        })

    def gather(self, **params):
        return ElementTree.fromstring(str(self.flow._gather_action(self.flow.id, params)))

    def test_silence_and_retry_budget(self):
        first = ElementTree.fromstring(str(self.flow._render()))
        self.assertIn('attempt=1', first.find('Gather').get('action'))
        self.assertIn('attempt=1&silence=1', first.findtext('Redirect'))
        retry = self.gather(silence='1', attempt='1')
        self.assertEqual(retry.findtext('Say'), self.flow.silence_message)
        self.assertIn('attempt=2', retry.find('Gather').get('action'))
        self.assertEqual(ElementTree.tostring(self.gather()), ElementTree.tostring(retry))
        last = self.gather(attempt='2', Digits='9')
        self.assertEqual(last.findtext('Say'), 'Goodbye')
        self.assertEqual([x.tag for x in last], ['Say', 'Hangup'])

    def test_digits_speech_and_invalid(self):
        for params in [{'Digits': '1'}, {'SpeechResult': 'Call Sales please'}]:
            self.assertEqual(self.gather(attempt='2', **params).findtext('Say'), 'Destination')
        self.assertEqual(self.gather(Digits='5').findtext('Say'), self.flow.invalid_input_message)
        self.flow.invalid_exten = self.ext
        self.assertEqual(self.gather(Digits='5').findtext('Say'), 'Destination')

    def test_blank_spoken_choice_never_matches(self):
        self.flow.choices.speech = ' '
        self.assertEqual(self.gather(SpeechResult='billing, please.').findtext('Say'),
                         self.flow.invalid_input_message)

    def test_speech_matches_words_instead_of_inside_another_department(self):
        prompt = self.env['connect.telnyx.texml'].with_context(install_mode=True).create({
            'name': 'Credit test', 'code_type': 'texml', 'texml': '<Response><Say>Credit team</Say></Response>'})
        credit = self.env['connect.telnyx.exten'].create({
            'number': '8302', 'dst': f'connect.telnyx.texml,{prompt.id}'})
        options = [('IT', self.ext), ('Credit', credit)]
        for order in (options, options[::-1]):
            self.flow.choices = [(5, 0, 0)] + [
                (0, 0, {'choice_digits': str(i), 'speech': speech, 'exten': ext.id})
                for i, (speech, ext) in enumerate(order, 1)]
            for phrase in ('Credit', 'Credit please'):
                self.assertEqual(self.gather(SpeechResult=phrase).findtext('Say'), 'Credit team')
            self.assertEqual(self.gather(SpeechResult='IT').findtext('Say'), 'Destination')

    def test_distinct_silence_and_final_destinations(self):
        self.flow.write({'silence_action': 'extension', 'silence_exten': self.ext.id,
                         'exhausted_action': 'extension', 'exhausted_exten': self.ext.id})
        self.assertEqual(self.gather().findtext('Say'), 'Destination')
        last = self.gather(attempt='2', Digits='7')
        self.assertEqual([x.text for x in last.findall('Say')], ['Goodbye', 'Destination'])

    def test_invalid_budget_and_caller_hangup(self):
        for params in [{'attempt': '3'}, {'attempt': '-1'}, {'attempt': 'oops'},
                       {'CallStatus': 'canceled'}, {'CallStatus': 'completed'}]:
            self.assertEqual([x.tag for x in self.gather(**params)], ['Hangup'])
        for vals in [{'gather_attempts': 11}, {'gather_attempts': 0}, {'silence_action': 'extension'}]:
            with self.assertRaises(ValidationError), self.env.cr.savepoint():
                self.flow.write(vals)

    def test_stale_menu_and_dial_actions_after_hangup(self):
        self.flow.write({'voicemail_enabled': True, 'voicemail_prompt': 'Leave a message'})
        call = self.env['connect.call'].create({'status': 'completed'})
        parent = self.env['connect.channel'].create({
            'call': call.id, 'sid': 'ivr-ended', 'status': 'completed'})
        request = {'CallSid': parent.sid, 'CallStatus': 'in-progress'}
        self.assertEqual([x.tag for x in self.gather(Digits='1', **request)], ['Hangup'])
        xml = self.flow._on_call_action(self.flow.id, dict(request, DialCallStatus='no-answer'))
        self.assertEqual([x.tag for x in ElementTree.fromstring(str(xml))], ['Hangup'])

    def test_voicemail_ends_after_one_message(self):
        self.flow.write({'gather_input': False, 'voicemail_enabled': True,
                         'voicemail_prompt': 'Leave a message'})
        for xml in (self.flow._render(), self.flow._on_call_action(
                self.flow.id, {'CallStatus': 'in-progress', 'DialCallStatus': 'no-answer'})):
            record = ElementTree.fromstring(str(xml)).find('Record')
            self.assertTrue(record.get('action').endswith('/telnyx/webhook/callaction'))
            self.assertEqual(record.get('method'), 'POST')

    def test_missing_caller_uses_default_number(self):
        self.env['connect.telnyx.outgoing_callerid'].create({
            'number': '+12025550158', 'friendly_name': 'Office', 'is_default': True})
        employee = self._create_web_phone_user('ivr_missing_caller')
        self.flow.write({'gather_input': False, 'ring_users': [(4, employee.id)]})
        dial = ElementTree.fromstring(str(self.flow._render())).find('Dial')
        self.assertEqual(dial.get('callerId'), '+12025550158')

    def test_menu_plays_without_a_default_caller_id(self):
        self.env['connect.telnyx.outgoing_callerid'].search([]).write({'is_default': False})
        employee = self._create_web_phone_user('ivr_no_default')
        self.flow.write({'silence_action': 'continue', 'ring_users': [(4, employee.id)]})
        xml = ElementTree.fromstring(str(self.flow._render(request={'Caller': 'sip:office@sip.telnyx.com'})))
        self.assertIsNotNone(xml.find('Gather'))
        self.assertIn('default number', xml.findtext('Say'))
        self.assertIsNone(xml.find('Dial'))

    def test_pound_key_is_a_menu_choice(self):
        gather = ElementTree.fromstring(str(self.flow._render())).find('Gather')
        self.assertIsNone(gather.get('finishOnKey'))
        self.flow.choices.choice_digits = '#'
        gather = ElementTree.fromstring(str(self.flow._render())).find('Gather')
        self.assertEqual(gather.get('finishOnKey'), '')
        self.assertEqual(self.gather(Digits='#').findtext('Say'), 'Destination')

    def test_ring_users_report_the_offer(self):
        employee = self._create_web_phone_user('ivr_initiated')
        self.flow.write({'gather_input': False, 'ring_users': [(4, employee.id)]})
        phone = ElementTree.fromstring(str(self.flow._render({'From': '+12025550101'}))).find('Dial/Sip')
        self.assertEqual(phone.get('statusCallbackEvent'), 'initiated answered completed')

    def test_menu_without_a_prompt_still_collects_choices(self):
        self.flow.prompt_message = False
        for xml in (self.flow._render(), self.flow._gather_action(self.flow.id, {'Digits': '9'})):
            gather = ElementTree.fromstring(str(xml)).find('Gather')
            self.assertIsNotNone(gather)
            self.assertFalse(list(gather))
        self.assertEqual(self.gather(Digits='1').findtext('Say'), 'Destination')
        self.flow.choices.unlink()
        self.assertIsNone(ElementTree.fromstring(str(self.flow._render())).find('Gather'))

    def test_completed_parent_cannot_restart_group_voicemail(self):
        self.flow.write({'voicemail_enabled': True, 'voicemail_prompt': 'Leave a message'})
        for status in ('completed', 'canceled'):
            xml = self.flow._on_call_action(self.flow.id, {
                'CallStatus': status, 'DialCallStatus': 'no-answer'})
            self.assertNotIn('<Record', str(xml))
