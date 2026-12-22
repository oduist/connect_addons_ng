# -*- coding: utf-8 -*-
"""Minimal 8x8 callflow builder.

8x8 CPaaS voice has no markup language: a call is driven by a JSON
*callflow*, an ordered list of ``{"action": ..., "params": {...}}`` objects
returned from the Voice Call Action (VCA) webhook or posted to the
``callflows`` REST endpoint. This module is the counterpart of
connect_telnyx's ``texml_response``: a tiny builder covering the five
actions the platform knows (``makeCall``, ``say``, ``sayAndCapture``,
``playFile``, ``hangup``), with an API close enough to the TwiML builders
that render code reads the same.

A callflow carries a ``clientActionId``; 8x8 echoes it in the next VCA
request (DTMF captured, bridged call ended) so the handler can route the
event back to the record that produced it.
"""
import json


class Callflow:
    """An ordered list of 8x8 voice actions plus the client action id."""

    def __init__(self, client_action_id=None):
        self.actions = []
        self.client_action_id = client_action_id

    # -- generic -----------------------------------------------------------

    def add(self, action, **params):
        clean = {k: v for k, v in params.items() if v is not None}
        item = {'action': action}
        if clean:
            item['params'] = clean
        self.actions.append(item)
        return item

    def append(self, other):
        """Append the actions of another Callflow (or a raw action list)."""
        if isinstance(other, Callflow):
            self.actions.extend(other.actions)
            if other.client_action_id and not self.client_action_id:
                self.client_action_id = other.client_action_id
        elif isinstance(other, dict):
            self.actions.append(other)
        else:
            self.actions.extend(list(other))
        return self

    # -- actions -----------------------------------------------------------

    def say(self, text, voice=None, repetition=1, speed=None):
        """Text-to-speech. The language comes from the voice profile (for
        example ``en-GB-Emma``); a missing profile is filled in from the
        system voice by apply_say_voice() before the callflow leaves Odoo.
        """
        return self.add(
            'say', text=str(text)[:3000], voiceProfile=voice,
            repetition=max(1, min(int(repetition or 1), 3)), speed=speed)

    def play(self, url, repetition=1):
        return self.add('playFile', fileUrl=url,
                        repetition=max(1, min(int(repetition or 1), 3)))

    def make_call(self, source, destination, call_recording=None):
        """Dial ``destination`` showing ``source``. Inside a session that
        already has a live call the new leg is bridged to it. 8x8 has no
        ring-timeout parameter."""
        params = {'source': source, 'destination': destination}
        if call_recording:
            params['callRecording'] = True
        return self.add('makeCall', **params)

    def say_and_capture(self, text, voice=None, max_digits=1, min_digits=1,
                        digit_timeout=5000, overall_timeout=30000,
                        complete_on_hash=False, tries=1,
                        success_message=None, failure_message=None,
                        speed=None):
        """Speak a prompt and collect DTMF digits; the digits arrive in the
        next VCA request as ``payload.eventData.dtmf``.

        8x8 validation rules: ``overallTimeout`` is mandatory with
        ``digitTimeout`` and must be larger; ``maxDigits`` is mandatory
        when ``completeOnHash`` is false or ``minDigits`` is given.
        """
        max_digits = max(1, min(int(max_digits or 1), 25))
        min_digits = max(1, min(int(min_digits or 1), max_digits))
        digit_timeout = int(digit_timeout or 5000)
        overall_timeout = max(int(overall_timeout or 30000), digit_timeout + 1)
        return self.add(
            'sayAndCapture', promptMessage=str(text)[:3000],
            voiceProfile=voice, speed=speed,
            minDigits=min_digits, maxDigits=max_digits,
            digitTimeout=digit_timeout, overallTimeout=overall_timeout,
            completeOnHash=bool(complete_on_hash),
            noOfTries=max(1, int(tries or 1)),
            successMessage=success_message, failureMessage=failure_message)

    def hangup(self):
        """Disconnect every leg and end the session (triggers the VSS).
        Nothing may follow a hangup; appending more actions is refused by
        8x8 with status -1012."""
        return self.add('hangup')

    # -- output ------------------------------------------------------------

    def to_dict(self):
        body = {'callflow': list(self.actions)}
        if self.client_action_id:
            body['clientActionId'] = str(self.client_action_id)
        return body

    def to_json(self):
        return json.dumps(self.to_dict())

    def __str__(self):
        return self.to_json()

    def __iter__(self):
        return iter(self.actions)

    def __len__(self):
        return len(self.actions)

    def __bool__(self):
        return True


def apply_say_voice(content, voice):
    """Add a fallback voice profile to every say/sayAndCapture lacking one.

    ``voiceProfile`` is mandatory for both actions, so a callflow rendered
    without one would be rejected (-1002). ``content`` may be a Callflow, a
    dict/list or a JSON string; the same type comes back.
    """
    if content is None or not voice:
        return content
    if isinstance(content, Callflow):
        for item in content.actions:
            _set_voice(item, voice)
        return content
    if isinstance(content, str):
        try:
            data = json.loads(content)
        except ValueError:
            return content
        return json.dumps(apply_say_voice(data, voice))
    if isinstance(content, dict):
        for item in content.get('callflow') or []:
            _set_voice(item, voice)
        return content
    if isinstance(content, list):
        for item in content:
            _set_voice(item, voice)
        return content
    return content


def _set_voice(item, voice):
    if not isinstance(item, dict):
        return
    if item.get('action') in ('say', 'sayAndCapture'):
        params = item.setdefault('params', {})
        if not params.get('voiceProfile'):
            params['voiceProfile'] = voice


def pretty_json(content):
    try:
        if isinstance(content, Callflow):
            content = content.to_dict()
        elif isinstance(content, str):
            content = json.loads(content)
        return json.dumps(content, indent=2, ensure_ascii=False)
    except Exception as e:
        return 'Pretty JSON parse error: {}\n{}'.format(e, str(content))


def as_callflow(content, client_action_id=None):
    """Coerce a render result (Callflow, dict, list or JSON text) to a
    Callflow instance."""
    if isinstance(content, Callflow):
        return content
    flow = Callflow(client_action_id)
    if content is None or content == '':
        return flow
    if isinstance(content, str):
        content = json.loads(content)
    if isinstance(content, dict):
        flow.client_action_id = content.get('clientActionId') or flow.client_action_id
        flow.actions = list(content.get('callflow') or [])
    else:
        flow.actions = list(content)
    return flow
