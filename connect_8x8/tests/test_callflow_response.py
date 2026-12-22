# -*- coding: utf-8 -*-
import json

from odoo.tests import TransactionCase, tagged

from odoo.addons.connect_8x8.models.callflow_response import (
    Callflow, apply_say_voice, as_callflow)


@tagged('post_install', '-at_install')
class TestCallflowResponse(TransactionCase):

    def test_actions_are_rendered_in_order(self):
        flow = Callflow('user:1:dial')
        flow.say('Hello', voice='en-GB-Emma')
        flow.make_call('+15550001234', '+15550009999', call_recording=True)
        flow.hangup()
        body = flow.to_dict()
        self.assertEqual(body['clientActionId'], 'user:1:dial')
        self.assertEqual(
            [a['action'] for a in body['callflow']],
            ['say', 'makeCall', 'hangup'])
        self.assertEqual(body['callflow'][1]['params'], {
            'source': '+15550001234', 'destination': '+15550009999',
            'callRecording': True})
        self.assertNotIn('params', body['callflow'][2])

    def test_make_call_omits_recording_flag_when_off(self):
        flow = Callflow()
        flow.make_call('+1', '+2', call_recording=False)
        self.assertEqual(flow.actions[0]['params'], {
            'source': '+1', 'destination': '+2'})

    def test_say_and_capture_respects_8x8_validation_rules(self):
        flow = Callflow()
        flow.say_and_capture('Press one', max_digits=0, digit_timeout=5000,
                             overall_timeout=1000, tries=0)
        params = flow.actions[0]['params']
        self.assertEqual(params['maxDigits'], 1)
        self.assertEqual(params['minDigits'], 1)
        self.assertGreater(params['overallTimeout'], params['digitTimeout'])
        self.assertEqual(params['noOfTries'], 1)
        self.assertFalse(params['completeOnHash'])

    def test_say_repetition_is_clamped(self):
        flow = Callflow()
        flow.say('x', repetition=9)
        self.assertEqual(flow.actions[0]['params']['repetition'], 3)

    def test_apply_say_voice_fills_missing_profiles_only(self):
        flow = Callflow()
        flow.say('a')
        flow.say('b', voice='en-US-Zira')
        flow.say_and_capture('c')
        flow.hangup()
        apply_say_voice(flow, 'en-GB-Emma')
        voices = [a.get('params', {}).get('voiceProfile') for a in flow.actions]
        self.assertEqual(voices, ['en-GB-Emma', 'en-US-Zira', 'en-GB-Emma', None])
        # JSON text in, JSON text out.
        text = apply_say_voice(
            json.dumps({'callflow': [{'action': 'say', 'params': {'text': 'x'}}]}),
            'en-GB-Emma')
        self.assertEqual(
            json.loads(text)['callflow'][0]['params']['voiceProfile'],
            'en-GB-Emma')

    def test_as_callflow_accepts_dict_list_and_text(self):
        actions = [{'action': 'hangup'}]
        self.assertEqual(as_callflow(actions).actions, actions)
        self.assertEqual(as_callflow(json.dumps(actions)).actions, actions)
        flow = as_callflow({'clientActionId': 'x', 'callflow': actions})
        self.assertEqual(flow.client_action_id, 'x')
        self.assertEqual(len(flow), 1)
        self.assertEqual(as_callflow(None).actions, [])
