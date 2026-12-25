"""Per-call synthetic voice advisories for authorized outgoing WebRTC calls."""
from odoo.addons.connect import compat
from datetime import timedelta
import re
import secrets
import time
from urllib.parse import urlsplit

from psycopg2.errors import UniqueViolation

from odoo import api, fields, models, release, tools
from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.addons.connect.models.call import CALL_END_STATUSES
if release.version_info[0] >= 19:
    from odoo.models import Constraint

from .recording_control import UUID


ADMIN = 'connect.group_admin'
PRIVATE = 'base.group_no_one'
CHANGING = object()
PROTECTED = {'telnyx_voice_receipt', 'telnyx_voice_until', 'telnyx_voice_session'}
PHONE = re.compile(r'\+[1-9][0-9]{6,14}')
LANGUAGE = re.compile(r'[a-z]{2,3}(?:-[A-Z]{2})?')
USED = 'This request for a voice check has already been used.'
DENIED = 'Voice check unavailable. Confirm the test number, company and web phone configuration.'


def voice_result(payload):
    """Keep only the provider's categorical result. Never retain error text or scores."""
    if 'DeepfakeError' in payload:
        return 'error'
    result = payload.get('DeepfakeResult')
    if result == 'silence_timeout':
        return result
    if result not in ('real', 'fake'):
        return 'error'
    for name, maximum in [('DeepfakeScore', 1), ('DeepfakeConsistency', 100)]:
        raw = payload.get(name)
        if (not isinstance(raw, str) or not re.fullmatch(r'[0-9]{1,3}(?:\.[0-9]{1,16})?', raw)
                or not 0 <= float(raw) <= maximum):
            return 'error'
    return result


def pilot_report(rows):
    """Separate abstentions from mistakes and never infer accuracy without labels."""
    lines = []
    for language, sample in sorted(rows.items()):
        for source, wrong, label in [('human', 'fake', 'false alerts'), ('synthetic', 'real', 'missed alerts')]:
            counts = sample.get(source) or {}
            total = sum(counts.values())
            if not total:
                continue
            classified = counts.get('fake', 0) + counts.get('real', 0)
            errors = counts.get(wrong, 0)
            rate = f'{errors}/{classified} ({errors / classified:.1%})' if classified else 'no classified speech'
            lines.append(f'{language} · {source} · {classified}/{total} classified · {label}: {rate} · '
                         f'silence {counts.get("silence_timeout", 0)}, errors {counts.get("error", 0)}, '
                         f'no result {counts.get("missing", 0)}')
    return '\n'.join(lines) or 'No labeled calls yet.'


class VoiceSettings(models.Model):
    _inherit = 'connect.settings'

    telnyx_voice_counts = compat.Json(groups=PRIVATE, copy=False, readonly=True)

    def write(self, vals):
        if 'telnyx_voice_counts' in vals and self.env.context.get('voice_write') is not CHANGING:
            raise AccessError('Voice trial counts are read-only.')
        return super().write(vals)

    @api.model
    def _voice_callback_url(self):
        base = self.sudo().get_param('api_url') or ''
        parts = urlsplit(base)
        if (parts.scheme != 'https' or not parts.hostname or parts.path not in ('', '/')
                or parts.username or parts.password or parts.query or parts.fragment):
            return False
        return base.rstrip('/') + '/telnyx/webhook/voice-check'

    @api.model
    def _reset_voice_checks(self):
        self.sudo().search([], limit=1).with_context(
            voice_write=CHANGING, skip_protected_fields=True).write({'telnyx_voice_counts': False})
        agents = self.env['connect.user'].sudo().with_context(active_test=False).search(
            ['|', ('telnyx_voice_mode', '!=', 'off'), ('telnyx_voice_number', '!=', False)])
        if agents:
            agents.write({'telnyx_voice_mode': 'off', 'telnyx_voice_number': False,
                          'telnyx_voice_expected': False, 'telnyx_voice_language': False})
        sessions = self.env['connect.channel'].sudo().search([('telnyx_voice_session', '!=', False)])
        if sessions:
            sessions.with_context(voice_write=CHANGING).write({'telnyx_voice_session': False})

    @api.model
    def _count_voice_sample(self, item, result):
        if not item.get('expected'):
            return
        settings = self.sudo().search([], limit=1)
        settings.flush(['telnyx_voice_counts'])
        self.env.cr.execute('SELECT id FROM connect_settings WHERE id = %s FOR UPDATE', [settings.id])
        compat.invalidate_recordset(settings, ['telnyx_voice_counts'])
        book = dict(settings.telnyx_voice_counts or {})
        key = '%s.%s.%s' % (item['company'], item['employee'], item['uid'])
        rows = dict(book.get(key, {}))
        row = dict(rows.get(item['language'], {}))
        counts = dict(row.get(item['expected'], {}))
        counts[result] = counts.get(result, 0) + 1
        row[item['expected']] = counts
        rows[item['language']] = row
        book[key] = rows
        settings.with_context(voice_write=CHANGING, skip_protected_fields=True).write({'telnyx_voice_counts': book})


class VoiceOperator(models.Model):
    _inherit = 'connect.user'

    telnyx_voice_mode = fields.Selection([
        ('off', 'Off'), ('pilot', 'One test destination'), ('request', 'On request, outgoing only'),
    ], string='Synthetic voice check', groups=ADMIN, required=True, default='off', copy=False,
        help='Only the separate keypad action requests a check. Telnyx may charge for analyzing audio.')
    telnyx_voice_number = fields.Char('Test destination', groups=ADMIN, copy=False)
    telnyx_voice_language = fields.Char('Spoken language', groups=ADMIN, copy=False,
        help='Test label such as en, ro, pl, ru or en-US. No automatic language identification.')
    telnyx_voice_expected = fields.Selection(
        [('human', 'Human speech'), ('synthetic', 'Synthetic speech')],
        string='Known source', groups=ADMIN, copy=False)
    telnyx_voice_report = fields.Text('Labeled test calls', compute='_compute_voice_report', groups=ADMIN)

    @api.depends('user', 'telnyx_voice_mode')
    @api.depends_context('company')
    def _compute_voice_report(self):
        counts = self.env['connect.settings'].sudo().search([], limit=1).telnyx_voice_counts or {}
        for agent in self:
            key = '%s.%s.%s' % (self.env.company.id, agent.id, agent.user.id)
            agent.telnyx_voice_report = pilot_report(counts.get(key, {}))

    @api.constrains('telnyx_voice_mode', 'telnyx_voice_number', 'telnyx_voice_language', 'telnyx_voice_expected')
    def _check_voice_pilot(self):
        for agent in self.sudo():
            if agent.telnyx_voice_mode == 'pilot' and (
                    not PHONE.fullmatch(agent.telnyx_voice_number or '')
                    or not LANGUAGE.fullmatch(agent.telnyx_voice_language or '') or not agent.telnyx_voice_expected):
                raise ValidationError('Provide a test destination in E.164 format, a language such as en-US and '
                                      'the known voice source before starting a pilot.')

    def _voice_allowed(self, number):
        self.ensure_one()
        return (self.active and self.user.active and not self.user.share and self.telnyx_client_enabled
                and self.telnyx_client_username and not self.telnyx_practice
                and self.user.has_group('connect.group_user') and self.telnyx_domain
                and isinstance(number, str) and PHONE.fullmatch(number)
                and (self.telnyx_voice_mode == 'request'
                     or (self.telnyx_voice_mode == 'pilot' and self.telnyx_voice_number == number)))

    def _voice_signature(self, number, nonce):
        settings = self.env['connect.settings'].sudo()
        return tools.hmac(self.sudo().env, 'connect.telnyx.voice.approval', (
            settings._telnyx_installation_key(), self.id, self.user.id, self.user.company_id.id,
            self.telnyx_client_username, self.telnyx_domain.id, number, self.telnyx_voice_mode,
            self.telnyx_voice_expected, self.telnyx_voice_language, nonce))

    @api.model
    def telnyx_request_voice_check(self, number, agreed=False):
        """One short-lived ticket for a single authorized web phone destination."""
        actor = self.with_context({}, allowed_company_ids=[self.env.company.id])._telnyx_operator().sudo()
        settings = actor.env['connect.settings']
        if (agreed is not True or not actor._voice_allowed(number)
                or self.env.company != actor.user.company_id or not settings.get_param('telnyx_verify_requests')
                or not settings._voice_callback_url() or settings._telnyx_binding_state() != 'ready'):
            raise UserError(DENIED)
        nonce = '%d.%s' % (int(time.time()), secrets.token_hex(8))
        return '%s.%s' % (nonce, actor._voice_signature(number, nonce))


class VoiceChannel(models.Model):
    _inherit = 'connect.channel'

    telnyx_voice_receipt = fields.Char(copy=False, groups=PRIVATE, readonly=True)
    telnyx_voice_until = fields.Datetime(copy=False, groups=PRIVATE, readonly=True, index=True)
    telnyx_voice_session = compat.Json(copy=False, groups=PRIVATE, readonly=True)

    if release.version_info[0] >= 19:
        _voice_ticket = Constraint('UNIQUE(telnyx_voice_receipt)', USED)
    else:
        _sql_constraints = [('voice_ticket', 'UNIQUE(telnyx_voice_receipt)', USED)]

    @api.model_create_multi
    def create(self, vals_list):
        if (any(PROTECTED.intersection(vals) for vals in vals_list)
                or any('default_' + key in self.env.context for key in PROTECTED)):
            raise AccessError(DENIED)
        return super().create(vals_list)

    def write(self, vals):
        if PROTECTED.intersection(vals) and self.env.context.get('voice_write') is not CHANGING:
            raise AccessError(DENIED)
        result = super().write(vals)
        if vals.get('status') in CALL_END_STATUSES:
            for leg in self.sudo().filtered('telnyx_voice_session'):
                leg._finish_voice_check()
        return result

    @api.model
    def _voice_check_attributes(self, actor, number, params):
        ticket = [v for k, v in params.items() if k.lower() == 'sipheader_x-connect-voice']
        if (len(ticket) != 1 or not self.env['connect.call']._telnyx_signed_event()
                or not isinstance(ticket[0], str) or not re.fullmatch(r'[0-9]{10}\.[a-f0-9]{16}\.[a-f0-9]{40,128}', ticket[0])):
            return {}
        nonce, digest = ticket[0].rsplit('.', 1)
        if not 0 <= time.time() - int(nonce[:10]) <= 45 or not actor:
            return {}
        actor = actor.sudo()
        settings = self.env['connect.settings'].sudo()
        url = settings._voice_callback_url()
        rtc = params.get('SipHeader_X-RTC-CALLID') or ''
        if (not url or not settings.get_param('telnyx_verify_requests') or settings._telnyx_binding_state() != 'ready'
                or not UUID.fullmatch(rtc) or not actor._voice_allowed(number)
                or not secrets.compare_digest(actor._voice_signature(number, nonce), digest)
                or params.get('ParentCallSid') or params.get('Direction') != 'inbound'
                or (params.get('To') or '').removeprefix('sip:') != number + '@' + actor.telnyx_domain.domain_name
                or actor._telnyx_caller(params).removeprefix('sip:').partition('@')[0] != actor.telnyx_client_username):
            return {}
        channels = self.sudo()
        root = channels.search([('sid', '=', params.get('CallSid'))], limit=2)
        if len(root) != 1:
            return {}
        root._consult_lock()
        call = root.call
        if (not call or not call.telnyx_logged or call.direction != 'outgoing' or call.status in CALL_END_STATUSES
                or root.status in CALL_END_STATUSES or root.parent_channel or root.parent_sid
                or root.caller_pbx_user != actor or root.caller_user != actor.user or call.caller_user != actor.user
                or root.technical_direction != 'inbound' or call.telnyx_consult_source
                or call._telnyx_route_company() and call._telnyx_route_company() != actor.user.company_id
                or root.telnyx_rtc_uuid and root.telnyx_rtc_uuid != rtc.lower()
                or root.telnyx_voice_receipt or compat.search_count(channels, [('telnyx_voice_receipt', '=', digest)], limit=1)):
            return {}
        item = {
            'employee': actor.id, 'uid': actor.user.id, 'company': actor.user.company_id.id,
            'call': call.id, 'rtc': rtc.lower(), 'state': 'pending',
            'destination': tools.hmac(channels.env, 'connect.telnyx.voice.party', number),
            'binding': settings._telnyx_installation_key(),
        }
        if actor.telnyx_voice_mode == 'pilot':
            item.update(language=actor.telnyx_voice_language, expected=actor.telnyx_voice_expected)
        try:
            with self.env.cr.savepoint():
                root.with_context(voice_write=CHANGING).write({
                    'telnyx_voice_receipt': digest, 'telnyx_voice_session': item,
                    'telnyx_voice_until': fields.Datetime.now() + timedelta(seconds=150)})
        except UniqueViolation:
            return {}
        return {'deepfakeDetection': 'Enable', 'deepfakeDetectionCallbackUrl': url}

    def _voice_live(self):
        item = self.telnyx_voice_session
        if not item or not self.telnyx_voice_until or self.telnyx_voice_until <= fields.Datetime.now():
            return False
        actor = self.caller_pbx_user
        call = self.call
        return (actor.id == item['employee'] and self.caller_user.id == actor.user.id == item['uid']
                and actor.user.company_id.id == item['company'] and actor.active and actor.user.active
                and actor.telnyx_voice_mode == ('pilot' if item.get('expected') else 'request')
                and actor.telnyx_client_enabled and not actor.telnyx_practice
                and call.id == item['call'] and call.direction == 'outgoing' and call.caller_user == actor.user
                and call.status not in CALL_END_STATUSES and not self.telnyx_forward_status
                and self.status == 'in-progress' and self.telnyx_capture_verified
                and self.telnyx_rtc_uuid == item['rtc'])

    def _voice_events_allowed(self):
        item = self.telnyx_voice_session
        settings = self.env['connect.settings']
        return (item and item['state'] == 'pending' and self._voice_live()
                and settings.get_param('telnyx_verify_requests') and settings._telnyx_binding_state() == 'ready'
                and item['binding'] == settings._telnyx_installation_key())

    def _voice_destination(self, number):
        return bool(number and self.telnyx_voice_session['destination'] == tools.hmac(
            self.env, 'connect.telnyx.voice.party', number))

    def _voice_answered(self, child, result=None):
        """Join separately signed answer and detection events in either order."""
        item = self.telnyx_voice_session
        if (not self._voice_events_allowed() or child.call != self.call or child.parent_channel != self
                or child.parent_sid != self.sid or not child.telnyx_capture_verified
                or child.status != 'in-progress' or child.called_pbx_user or child.caller_pbx_user
                or not self._voice_destination(child.called) or item.get('child', child.id) != child.id):
            return
        if item.get('early_sid') == child.sid:
            result = item['early_state']
        update = dict(item, child=child.id)
        update.pop('early_sid', None)
        update.pop('early_state', None)
        if result:
            update['state'] = result
        if update != item:
            self.with_context(voice_write=CHANGING).write({'telnyx_voice_session': update})
            if result:
                self.env['connect.settings']._count_voice_sample(item, result)

    @api.model
    def _receive_voice_check(self, form):
        if (not self.env['connect.call']._telnyx_signed_event()
                or not isinstance(form.get('CallSid'), str) or not 1 <= len(form['CallSid']) <= 512):
            return
        channels = self.sudo()
        child = channels.search([('sid', '=', form['CallSid'])], limit=2)
        if child:
            if len(child) != 1 or not child.parent_channel or child.status in CALL_END_STATUSES:
                return
            root = child.parent_channel
        elif form.get('ParentCallSid') and form.get('To'):
            root = channels.search([('sid', '=', form['ParentCallSid'])], limit=2)
        else:
            return
        if len(root) != 1 or not root.telnyx_voice_session or form.get('ParentCallSid', root.sid) != root.sid:
            return
        root._consult_lock()
        if not root._voice_events_allowed() or ('To' in form and not root._voice_destination(form['To'])):
            return
        if child and child.telnyx_capture_verified and child.status == 'in-progress':
            root._voice_answered(child, voice_result(form))
            return
        # A provider retry is not guaranteed. Hold only the categorical
        # result and remote SID until an exact, independently signed answer.
        item = root.telnyx_voice_session
        if (not item.get('early_sid') and not item.get('child') and form.get('ParentCallSid') == root.sid
                and root._voice_destination(form.get('To'))):
            root.with_context(voice_write=CHANGING).write({'telnyx_voice_session': dict(
                item, early_state=voice_result(form), early_sid=form['CallSid'])})

    def _telnyx_capture_snapshot(self):
        state = super()._telnyx_capture_snapshot()
        if self and self.telnyx_voice_session and self._voice_live():
            item = self.telnyx_voice_session
            if (self.env.uid == item['uid'] and self.env.company.id == item['company']
                    and (not item.get('child') or self.browse(item['child']).exists().status == 'in-progress')):
                state['voice'] = item['state']
        return state

    def _finish_voice_check(self):
        item = self.telnyx_voice_session
        if item and item['state'] == 'pending':
            self.env['connect.settings']._count_voice_sample(item, 'missing')
        self.with_context(voice_write=CHANGING).write({'telnyx_voice_session': False})

    @api.model
    def _expire_voice_checks(self):
        stale = self.sudo().search([('telnyx_voice_until', '<=', fields.Datetime.now())], limit=1000)
        for leg in stale.filtered('telnyx_voice_session'):
            leg._consult_lock()
            leg._finish_voice_check()
        if stale:
            stale.with_context(voice_write=CHANGING).write({
                'telnyx_voice_until': False, 'telnyx_voice_receipt': False})
