"""Consented, short-lived captions on a single incoming browser leg (ADR-091)."""
from odoo.addons.connect import compat
from datetime import timedelta
import re
import secrets
from xml.etree import ElementTree as ET

from odoo import api, fields, models, tools
from odoo.exceptions import AccessError, ValidationError

from .utils import callback_url
from odoo.addons.connect.models.call import CALL_END_STATUSES
from .texml_response import Gather, VoiceResponse


ADMIN = 'connect.group_admin'
PRIVATE = 'base.group_no_one'
BUFFER = {'telnyx_caption_until', 'telnyx_caption_data'}
LANGUAGE = re.compile(r'[a-z]{2,3}(?:-[A-Z]{2})?')
SID = re.compile(r'[A-Za-z0-9_:.=-]{1,160}')


def _hangup():
    response = VoiceResponse()
    response.hangup()
    return response.to_xml()


def _direct_browser(xml, employee):
    """Match the first dial attempt, never a desk phone, fallback or group."""
    if not employee.telnyx_client_username:
        return None
    root = ET.fromstring(str(xml))
    dial = root.find('Dial')
    if (dial is None or dial != root[-1] or len(dial) != 1 or dial[0].tag != 'Sip'
            or any(item.tag not in ('Say', 'Play', 'Pause') for item in list(root)[:-1])
            or (dial[0].text or '').partition('?')[0] != employee._telnyx_credential_uri(
                employee.telnyx_client_username)
            or f'/connect.user/call_action/{employee.id}?' not in dial.get('action', '')):
        return None
    return root


class CaptionNumber(models.Model):
    _inherit = 'connect.telnyx.number'

    live_captions = fields.Boolean('Offer live captions', groups=ADMIN, copy=False)
    caption_language = fields.Char('Speech language', default='en', groups=ADMIN)
    caption_prompt = fields.Text(
        'Consent prompt', groups=ADMIN,
        default='To allow live transcription for the answering employee, press 1. '
                'Otherwise stay on the line to continue without transcription.')

    @api.constrains('live_captions', 'routing_company_id', 'destination', 'user',
                    'caption_language', 'caption_prompt')
    def _check_captions(self):
        for number in self.sudo().filtered('live_captions'):
            if not number.routing_company_id or number.destination != 'user' or not number.user:
                raise ValidationError('Live captions require an inbound company and a direct employee.')
            if not LANGUAGE.fullmatch(number.caption_language or ''):
                raise ValidationError('Enter a speech language such as en or en-US.')
            if '1' not in (number.caption_prompt or '') or len(number.caption_prompt) > 320:
                raise ValidationError('Use a consent prompt of up to 320 characters that explains key 1.')

    def _caption_route(self, parent):
        self.ensure_one()
        company = self.routing_company_id
        employee = self.user
        if (not self.live_captions or not self.active or self.inbound_paused or self.released_at
                or self.destination != 'user' or not employee or not company
                or not parent or parent.parent_channel or parent.status in CALL_END_STATUSES
                or parent.called != self.phone_number or not parent.call or not parent.call.telnyx_logged
                or parent.call.direction != 'incoming' or parent.call.status in CALL_END_STATUSES
                or parent.call._telnyx_route_company() != company or parent.call.telnyx_ai_conversation_id
                or not employee.telnyx_client_enabled or employee.telnyx_practice
                or not employee._telnyx_eligible_for_call(parent.call)
                or self._caption_conflict()):
            return False
        settings = self.env['connect.settings'].sudo().with_company(company)
        if (settings._redaction() or parent.call._redaction_scope()
                or not settings.get_param('telnyx_verify_requests') or settings.get_param('telnyx_private_analysis')
                or settings.get_param('telnyx_recording_policy') == 'off'
                or settings._telnyx_binding_state() != 'ready'):
            return False
        return tools.hmac(self.sudo().env, 'connect.telnyx.live.captions', (
            parent.id, parent.sid, self.id, employee.id, employee.user.id, company.id,
            employee.telnyx_client_username, self.caption_prompt, self.caption_language))

    def _caption_conflict(self):
        return compat.search_count(self.sudo().with_context(active_test=True), [
            ('phone_number', '=', self.phone_number), ('id', '!=', self.id)], limit=1)

    def _offer_captions(self, request, original):
        if not self.live_captions or not self.env['connect.call']._telnyx_signed_event():
            return original
        parent = self.env['connect.channel']._caption_parent(request)
        route = self._caption_route(parent)
        if not route or _direct_browser(original, self.user) is None:
            return original
        current = parent.telnyx_caption_data
        if current:
            if current.get('phase') != 'asking' or current['route'] != route:
                return _hangup()
        else:
            current = {'reference': secrets.token_urlsafe(24), 'route': route, 'number': self.id,
                       'operator': self.user.id, 'phase': 'asking'}
            parent.write({'telnyx_caption_data': current,
                          'telnyx_caption_until': fields.Datetime.now() + timedelta(seconds=90)})
        base = self.env['connect.settings'].sudo().get_param('api_url')
        url = callback_url(base, 'telnyx/webhook/captions/choice/' + current['reference'])
        response = VoiceResponse()
        gather = response.append(Gather(input='dtmf', numDigits=1, timeout=4, action=url, method='POST'))
        gather.say(self.caption_prompt)
        response.redirect(url, method='POST')
        return response.to_xml()


class CaptionChannel(models.Model):
    _inherit = 'connect.channel'

    telnyx_caption_data = compat.Json(groups=PRIVATE, readonly=True, copy=False)
    telnyx_caption_until = fields.Datetime(groups=PRIVATE, readonly=True, copy=False, index='btree_not_null')

    def write(self, vals):
        if not self.env.su and BUFFER.intersection(vals):
            raise AccessError('Only the live captions service can change the temporary buffer.')
        result = super().write(vals)
        if vals.get('status') in CALL_END_STATUSES:
            self.sudo().filtered('telnyx_caption_data')._clear_captions()
            for leg in self.sudo().filtered('parent_channel'):
                parent = leg.parent_channel
                data = parent.telnyx_caption_data or {}
                if data.get('phase') == 'live' and data['operator'] == leg.called_pbx_user.id:
                    parent._retire_captions()
        return result

    def _clear_captions(self):
        if self:
            self.sudo().write(dict.fromkeys(BUFFER, False))

    def _retire_captions(self):
        # A browser can hang up before the Dial action arrives. Destroy text
        # and tokens now but remember to stop the carrier before the next leg.
        data = self.telnyx_caption_data or {}
        if data.get('phase') == 'live' and self.status not in CALL_END_STATUSES:
            self.write({'telnyx_caption_data': {'phase': 'stopping', 'operator': data['operator']},
                        'telnyx_caption_until': False})
        else:
            self._clear_captions()

    @api.model
    def _expire_captions(self):
        for parent in self.sudo().search([('telnyx_caption_until', '<=', fields.Datetime.now())], limit=500):
            parent._consult_lock()
            if parent.telnyx_caption_until and parent.telnyx_caption_until <= fields.Datetime.now():
                parent._retire_captions()

    @api.model
    def _caption_parent(self, params):
        sid = params.get('CallSid')
        if not self.env['connect.call']._telnyx_signed_event() or not isinstance(sid, str) or not 1 <= len(sid) <= 512:
            return self.browse()
        records = self.sudo().search([('sid', '=', sid), ('parent_channel', '=', False)], limit=2)
        return records if len(records) == 1 else self.browse()

    def _caption_number(self, phase, reference=None):
        data = self.telnyx_caption_data or {}
        if (data.get('phase') != phase or (reference is not None and data['reference'] != reference)
                or not self.telnyx_caption_until or self.telnyx_caption_until <= fields.Datetime.now()):
            return False
        number = self.env['connect.telnyx.number'].browse(data['number']).exists()
        return number if number and number._caption_route(self) == data['route'] else False

    @api.model
    def _caption_choice(self, reference, params):
        parent = self._caption_parent(params)
        if not parent or params.get('CallStatus') in CALL_END_STATUSES:
            return _hangup()
        parent._consult_lock()
        data = parent.telnyx_caption_data or {}
        if (data.get('phase') != 'asking' or data['reference'] != reference
                or not parent.telnyx_caption_until or parent.telnyx_caption_until <= fields.Datetime.now()
                or parent.status in CALL_END_STATUSES or parent.call.status in CALL_END_STATUSES):
            return _hangup()
        number = parent.env['connect.telnyx.number'].browse(data['number']).exists()
        if (not number or not number.active or number.inbound_paused or number.released_at
                or number.phone_number != parent.called or number.destination != 'user'
                or number.user.id != data['operator'] or not number.routing_company_id
                or number.routing_company_id != parent.call._telnyx_route_company() or number._caption_conflict()):
            return _hangup()
        # Construct the request exclusively from the bound parent. A Gather
        # can neither select a user nor submit a Dial result.
        request = {'CallSid': parent.sid, 'Caller': parent.caller, 'From': parent.caller,
                   'Called': parent.called, 'To': parent.called}
        original = number.user._telnyx_render(request)
        root = _direct_browser(original, number.user)
        if params.get('Digits') != '1' or root is None or number._caption_route(parent) != data['route']:
            parent._clear_captions()
            return original
        base = self.env['connect.settings'].sudo().get_param('api_url')
        url = callback_url(base, 'telnyx/webhook/captions/text/' + reference)
        start = ET.Element('Start')
        ET.SubElement(start, 'Transcription', language=number.caption_language, transcriptionTracks='both',
                      interimResults='false', transcriptionEngine='Telnyx', model='openai/whisper-large-v3-turbo',
                      transcriptionCallback=url, transcriptionCallbackMethod='POST')
        root.insert(len(root) - 1, start)
        sip = root.find('Dial/Sip')
        sip.text += ('&' if '?' in sip.text else '?') + 'X-Connect-Captions=1'
        parent.write({'telnyx_caption_data': dict(parent.telnyx_caption_data, phase='live', lines=[]),
                      'telnyx_caption_until': fields.Datetime.now() + timedelta(hours=1)})
        return ET.tostring(root, encoding='unicode')

    def _caption_recipient(self, number):
        candidates = self.call.channels.filtered(lambda leg: (
            leg.parent_channel == self and leg.status == 'in-progress' and leg.telnyx_capture_verified
            and not leg.telnyx_forward_status and leg.called_pbx_user == number.user
            and leg.called_user == number.user.user
            and (leg.called or '').partition('?')[0].removeprefix('sip:') ==
            number.user._telnyx_credential_uri(number.user.telnyx_client_username).removeprefix('sip:')))
        return candidates if len(candidates) == 1 else self.browse()

    @api.model
    def _caption_fragment(self, reference, params, timestamp):
        if {'Transcript', 'IsFinal', 'TranscriptionTrack'}.intersection(params):
            # Start/Transcription has no fragment SID. The timestamp is
            # covered by the same signature as the form, unlike request IDs.
            track = params.get('TranscriptionTrack')
            if (params.get('IsFinal') != 'true' or params.get('CallStatus') != 'in-progress'
                    or track not in ('inbound', 'outbound') or not timestamp
                    or {'TranscriptionSid', 'TranscriptionStatus', 'TranscriptionText'}.intersection(params)):
                return False
            identity = ('live', timestamp, track)
            text = params.get('Transcript')
        else:
            sid = params.get('TranscriptionSid')
            if (params.get('TranscriptionStatus') != 'completed'
                    or params.get('CallStatus') not in (None, '', 'in-progress')
                    or not isinstance(sid, str) or not SID.fullmatch(sid)):
                return False
            identity = (sid,)
            text = params.get('TranscriptionText')
        if not isinstance(text, str) or not 0 < len(text) <= 4096:
            return False
        text = ' '.join(text.replace('\x00', '').split())[:480]
        parent = self._caption_parent(params)
        if not parent or not text:
            return False
        parent._consult_lock()
        number = parent._caption_number('live', reference)
        if not number or parent.status != 'in-progress' or not parent._caption_recipient(number):
            return False
        data = parent.telnyx_caption_data
        key = tools.hmac(parent.env, 'connect.telnyx.caption.fragment', (*identity, text))
        if any(line['key'] == key for line in data['lines']):
            return False
        lines = (data['lines'] + [{'key': key, 'text': text}])[-12:]
        parent.telnyx_caption_data = dict(data, lines=lines)
        return True

    @api.model
    def telnyx_live_captions(self, channel_sid):
        """Read only the caller's current line. Never return the parent or callback key."""
        if not isinstance(channel_sid, str) or not 1 <= len(channel_sid) <= 512:
            return False
        leg = self._telnyx_browser_leg({'channel_sid': channel_sid})
        if not leg or not leg.parent_channel:
            return False
        parent = leg.parent_channel
        number = parent._caption_number('live')
        if (not number or number.routing_company_id not in self.env.companies
                or parent._caption_recipient(number) != leg):
            return False
        return [line['text'] for line in parent.telnyx_caption_data['lines']]

    def _stop_captions(self, xml, *, replayable=False):
        if not self or (self.sudo().telnyx_caption_data or {}).get('phase') not in ('live', 'stopping'):
            return xml
        if replayable and self.status not in CALL_END_STATUSES:
            # A fallback response can be lost. Preserve only the operator
            # marker until hangup so a retried Dial still begins with Stop.
            if self.telnyx_caption_data['phase'] == 'live':
                self._retire_captions()
        else:
            self._clear_captions()
        root = ET.fromstring(str(xml))
        stop = ET.Element('Stop')
        ET.SubElement(stop, 'Transcription')
        root.insert(0, stop)
        return ET.tostring(root, encoding='unicode')
