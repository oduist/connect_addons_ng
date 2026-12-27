"""Managed Oduist PBX. Only a published snapshot is visible to the agent."""
from datetime import datetime
import hashlib
import io
import json
import logging
import re
import time
import wave

from odoo import api, fields, models, release
from odoo.exceptions import AccessError, ValidationError
from odoo.addons.connect.compat import binary_base64, binary_content, invalidate_read_access
if release.version_info[0] >= 19:
    from odoo.models import Constraint


_logger = logging.getLogger(__name__)
ADMIN = 'connect.group_admin'
EXT = 'connect.asterisk.exten'
SOUND = 'connect.asterisk.sound'
TRUNK = 'connect.asterisk.trunk'
VERSION = 'connect.asterisk.revision'
LOGIN = r'[a-zA-Z0-9][a-zA-Z0-9_.-]{0,62}'
SECRET = r'[A-Za-z0-9._!@%+=/-]{4,128}'
RECORDING = [('inherit', 'Use default'), ('always', 'Record'), ('never', 'Never record')]


def require_admin(env):
    if not env.su and not env.user.has_group(ADMIN):
        raise AccessError('Only Connect administrators can publish PBX settings.')


class Sound(models.Model):
    _name = SOUND
    _description = 'Asterisk Audio'

    name = fields.Char(required=True)
    audio = fields.Binary(attachment=True, required=True, help='MP3, OGG, M4A, AAC or 8 kHz mono PCM16 WAV.')

    @api.constrains('audio')
    def _check_audio(self):
        # Odoo 16 caches the file and its attachment per bin_size context. A write
        # refreshes only one, so an earlier read could validate the replaced file.
        self.env['ir.attachment'].invalidate_model(['datas', 'raw'])
        self.invalidate_recordset(['audio'])
        for rec in self:
            try:
                data = binary_content(rec.with_context(bin_size=False).audio, validate=True)
                if not 44 < len(data) <= 10 * 1024 * 1024:
                    raise ValueError()
                # Compressed media is fully decoded only in the PBX staging worker.
                if (data.startswith((b'OggS', b'ID3')) or data[4:8] == b'ftyp' or
                        (data[0] == 255 and (data[1] & 0xF6 == 0xF0 or data[1] & 0xE6 == 0xE2))):
                    continue
                with wave.open(io.BytesIO(data)) as stream:
                    frames = stream.getnframes()
                    if (0 < frames <= len(data) // 2 and stream.getparams()[:3] == (1, 2, 8000)
                            and len(stream.readframes(frames)) == frames * 2):
                        continue
            except (ValueError, TypeError, wave.Error, EOFError):
                pass
            raise ValidationError('Upload MP3, OGG, M4A, AAC or mono 8 kHz PCM16 WAV, up to 10 MiB.')


class Trunk(models.Model):
    _name = TRUNK
    _description = 'Asterisk SIP Provider'

    name = fields.Char(required=True)
    host = fields.Char(required=True)
    port = fields.Integer(default=5060, required=True)
    register = fields.Boolean(string='Register with provider')
    login_from = fields.Boolean(string='Use login in SIP From', default=True,
                                help='Send the caller ID in P-Asserted-Identity instead.')
    login = fields.Char()
    password = fields.Char(groups=ADMIN, copy=False)
    recording_policy = fields.Selection(RECORDING, default='inherit', required=True, groups=ADMIN)

    @api.constrains('host', 'port', 'register', 'login', 'password')
    def _validate_trunk(self):
        for t in self:
            if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9.-]{0,251}', t.host) or not 1 <= t.port <= 65535:
                raise ValidationError('Enter a provider hostname or IPv4 address and a valid port.')
            if t.register or t.login or t.password:
                if not re.fullmatch(LOGIN, t.login or '') or not re.fullmatch(SECRET, t.password or ''):
                    raise ValidationError('Invalid provider login or password.')

    def _export(self):
        self.ensure_one()
        return dict(id=self.id, host=self.host, port=self.port, login=self.login or None,
                    password=self.password or None, register=self.register,
                    login_from=bool(self.login and self.login_from), recording=self.recording_policy)


class Extension(models.Model):
    _name = EXT
    _description = 'Asterisk Extension'
    _order = 'number'

    name = fields.Char(required=True)
    number = fields.Char(required=True, copy=False)
    listed = fields.Boolean(default=True, groups=ADMIN)
    kind = fields.Selection([
        ('user', 'Employee'), ('ivr', 'Voice menu'), ('queue', 'Call queue'),
        ('mailbox', 'Voicemail'), ('conference', 'Conference'),
        ('application', 'Call application'),
    ], required=True, default='user', groups=ADMIN)
    user_id = fields.Many2one('connect.user', ondelete='restrict', groups=ADMIN)
    member_ids = fields.Many2many(EXT, 'asterisk_queue_member_rel', 'queue_id', 'member_id',
                                  domain=[('kind', '=', 'user')], groups=ADMIN)
    ivr_extensions = fields.Boolean(string='Allow listed employee extensions', groups=ADMIN)
    ivr_attempts = fields.Integer(string='Menu attempts', groups=ADMIN, default=2, required=True)
    choice_ids = fields.One2many('connect.asterisk.choice', 'menu_id', groups=ADMIN)
    app_step_ids = fields.One2many('connect.asterisk.app.step', 'extension_id', string='Steps',
                                  groups=ADMIN, copy=True)
    timeout = fields.Integer(default=25, required=True, groups=ADMIN)
    ring = fields.Integer(default=15, required=True, groups=ADMIN, string='Agent ring time')
    wrap_time = fields.Integer(string='Wrap-up (s)', default=0, groups=ADMIN)
    ring_in_use = fields.Boolean(string='Ring busy phones', groups=ADMIN)
    estimate_wait = fields.Boolean(string='Announce estimated wait', groups=ADMIN)
    periodic_id = fields.Many2one(SOUND, string='Periodic prompt', ondelete='restrict', groups=ADMIN)
    prompt_interval = fields.Integer(string='Prompt interval (s)', default=0, groups=ADMIN)
    escalate_after = fields.Integer(string='Escalate after rounds', default=0, groups=ADMIN)
    escalation_id = fields.Many2one(EXT, string='Escalate to', ondelete='restrict', groups=ADMIN)
    callback_member_id = fields.Many2one(EXT, string='Missed call owner', ondelete='restrict', groups=ADMIN,
                                          help='Leave blank to disable callback tasks for this queue.')
    announce = fields.Integer(string='Announce position every (s)', default=0, groups=ADMIN,
                              help='Use zero to disable queue position announcements.')
    strategy = fields.Selection([(x, y) for x, y in (
        ('ringall', 'Ring all'), ('linear', 'In number order'), ('rrmemory', 'Round robin'),
        ('leastrecent', 'Least recent'), ('fewestcalls', 'Fewest calls'))],
        default='ringall', required=True, groups=ADMIN)
    sound_id = fields.Many2one(SOUND, ondelete='restrict', groups=ADMIN, string='Greeting')
    music_id = fields.Many2one(SOUND, ondelete='restrict', groups=ADMIN, string='Music on hold')
    fallback_id = fields.Many2one(EXT, ondelete='restrict', groups=ADMIN, string='No answer')
    busy_id = fields.Many2one(EXT, ondelete='restrict', groups=ADMIN, string='Busy')
    unavailable_id = fields.Many2one(EXT, ondelete='restrict', groups=ADMIN, string='Unavailable')
    mobile_number = fields.Char(groups=ADMIN, copy=False, string='Approved mobile number')
    mobile_route_id = fields.Many2one('connect.asterisk.route', groups=ADMIN, copy=False,
                                      domain=[('direction', '=', 'out')], ondelete='restrict',
                                      string='Approved outgoing route')
    mobile_timeout = fields.Integer(groups=ADMIN, default=20, required=True, string='Mobile ring time (s)')
    pickup_group = fields.Integer(groups=ADMIN, default=1, required=True,
                                  help='Phones in the same group (0–63) can pick up one another’s calls.')
    supervisor = fields.Boolean(groups=ADMIN, string='Supervisor phone', copy=False)
    coachable = fields.Boolean(groups=ADMIN, string='Allow coaching', copy=False)
    recording_policy = fields.Selection(RECORDING, default='inherit', required=True, groups=ADMIN)
    pin = fields.Char(groups=ADMIN, copy=False)

    if release.version_info[0] >= 19:
        _unique_number = Constraint('UNIQUE(number)', 'Extension already in use.')
    else:
        _sql_constraints = [('unique_number', 'UNIQUE(number)', 'Extension already in use.')]

    def name_get(self):
        return [(row.id, row.display_name) for row in self]

    @api.depends('name', 'number')
    def _compute_display_name(self):
        for rec in self:
            rec.display_name = f'{rec.number} · {rec.name}'

    def _mobile_policy(self, routes):
        self.ensure_one()
        route = self.mobile_route_id
        if not self.mobile_number and not route:
            return None
        if (self.kind != 'user' or not re.fullmatch(r'\+[1-9][0-9]{6,14}', self.mobile_number or '')
                or not route or route not in routes or route.direction != 'out' or not route.caller_id
                or not 1 <= self.mobile_timeout <= 3600):
            raise ValidationError(f'Check the E.164 mobile number, active outbound route with caller ID '
                                  f'and mobile ring time for {self.number}.')
        # Match the same input format as the selected outbound rule.
        digits = self.mobile_number[1:]
        value = self.mobile_number if (route.prefix or '').startswith('+') else digits
        rewritten = (route.prepend or '') + value[route.strip:]
        if (not value.startswith(route.prefix or '') or (route.length and len(digits) != route.length)
                or not 0 <= route.strip < len(value) or not re.fullmatch(r'\+?[0-9]{1,20}', rewritten)):
            raise ValidationError(f'The approved mobile number for {self.number} does not match {route.name}.')
        return dict(number=self.mobile_number, route=routes.ids.index(route.id), timeout=self.mobile_timeout)

    def _reset_personal_settings(self, keep=()):
        """A new owner cannot inherit another employee's choices or approvals.

        Values in ``keep`` were entered for the new owner in the same change.
        """
        if not self:
            return
        self.env['connect.asterisk.forwarding'].sudo().search([
            ('extension_id', 'in', self.ids),
        ]).write(dict(no_answer_id=False, busy_id=False, unavailable_id=False, ring_mobile=False))
        super(Extension, self.sudo()).write({
            key: False for key in ('mobile_number', 'mobile_route_id', 'supervisor', 'coachable')
            if key not in keep})

    def _mirrored_users(self):
        if not self.env['connect.settings'].sudo().get_param('asterisk_managed'):
            return self.env['connect.user']
        return self.sudo().filtered(
            lambda d: d.kind == 'user' and d.user_id.asterisk_exten_number == d.number
        ).user_id

    def write(self, vals):
        changed = self.browse()
        if {'user_id', 'kind'} & vals.keys():
            changed = self.filtered(lambda d: (
                ('user_id' in vals and d.user_id.id != vals['user_id'])
                or ('kind' in vals and d.kind != vals['kind'])))
        mirrored = changed._mirrored_users() if changed else None
        result = super().write(vals)
        if 'listed' in vals:
            invalidate_read_access(self.env, self._name)
        if changed:
            invalidate_read_access(self.env, 'connect.asterisk.forwarding')
        if mirrored:
            mirrored.write({'asterisk_exten_number': False})
        changed._reset_personal_settings(keep=vals)
        if {'mobile_number', 'mobile_route_id'} & vals.keys():
            # A change in the approved destination requires fresh consent.
            self.env['connect.asterisk.forwarding'].sudo().search([
                ('extension_id', 'in', self.ids), ('ring_mobile', '=', True)
            ]).write({'ring_mobile': False})
        return result

    def unlink(self):
        mirrored = self._mirrored_users()
        result = super().unlink()
        if mirrored:
            mirrored.write({'asterisk_exten_number': False})
        return result

    @api.constrains('number', 'timeout', 'ring', 'announce', 'kind', 'pin', 'user_id', 'ivr_attempts', 'pickup_group')
    def _validate_extension(self):
        settings = self.env['connect.settings'].sudo()
        park = settings.get_param('asterisk_park_number', 7000)
        end = park + settings.get_param('asterisk_park_slots', 20)
        for d in self:
            if not re.fullmatch(r'[0-9]{1,15}', d.number) or park <= int(d.number) <= end:
                raise ValidationError(f'Use 1–15 digits. Numbers {park}–{end} are reserved for parking.')
            if not 0 <= d.pickup_group <= 63:
                raise ValidationError('Select a pickup group from 0 to 63.')
            if not 1 <= d.timeout <= 3600 or not 1 <= d.ring <= 3600:
                raise ValidationError('Timeout must be between 1 and 3600 seconds.')
            if not 1 <= d.ivr_attempts <= 10:
                raise ValidationError('Use 1–10 menu attempts.')
            if not 0 <= d.announce <= 3600:
                raise ValidationError('Use an announcement interval between 0 and 3600 seconds.')
            if d.kind in ('user', 'mailbox') and not d.user_id:
                raise ValidationError('Select a Connect user.')
            if d.pin and not re.fullmatch(r'[0-9]{1,15}', d.pin):
                raise ValidationError('Use digits for the conference PIN.')

    def action_create_device(self):
        self.ensure_one()
        require_admin(self.env)
        if self.kind != 'user':
            raise ValidationError('Select an employee.')
        return {
            'type': 'ir.actions.act_window', 'name': 'New phone',
            'res_model': 'connect.asterisk.endpoint', 'view_mode': 'form', 'target': 'new',
            'context': {'default_name': self.name, 'default_connect_user_id': self.user_id.id,
                        'default_asterisk_channel': 'PJSIP/' + self.number,
                        'default_exten_number': self.number},
        }

    @api.constrains('kind', 'app_step_ids')
    def _check_application_kind(self):
        for rec in self.sudo():
            if rec.kind != 'application' and rec.app_step_ids:
                raise ValidationError('Remove the application steps before changing the extension type.')

    def _export(self):
        self.ensure_one()
        d = self
        data = dict(number=d.number, kind=d.kind, timeout=d.timeout)
        if d.kind == 'user':
            devices = d.user_id.asterisk_endpoint_ids
            if not d.user_id.active or (d.user_id.user and not d.user_id.user.active) or not devices:
                raise ValidationError(f'{d.number} needs an active user and a PJSIP device.')
            peers = []
            for p in devices:
                if (not re.fullmatch('PJSIP/' + LOGIN, p.asterisk_channel or '')
                        or p.asterisk_sip_user.startswith(('provider-', 'transport-'))
                        or p.asterisk_sip_user == 'global'
                        or not re.fullmatch(SECRET, p.asterisk_sip_password or '')
                        or not p.asterisk_sip_transport):
                    raise ValidationError(f'Check PJSIP device {p.name}.')
                peers.append(dict(login=p.asterisk_sip_user, password=p.asterisk_sip_password,
                                  transport=p.asterisk_sip_transport, options=p._sip_options()))
            if (d.supervisor or d.coachable) and not d.user_id.user:
                raise ValidationError('Select an employee with an Odoo login.')
            if d.supervisor and not d.user_id.user.has_group(ADMIN):
                raise ValidationError('A supervisor phone requires a Connect administrator.')
            data.update(peers=peers, busy=d.busy_id.number or None, pickup_group=d.pickup_group,
                        supervisor=d.supervisor, coachable=d.coachable,
                        recording=d.recording_policy,
                        owner=d.user_id.user.id or None)
        if d.kind == 'queue':
            if not d.member_ids or any(m.kind != 'user' for m in d.member_ids):
                raise ValidationError(f'Add employees to queue {d.number}.')
            if d.announce and not d.music_id:
                raise ValidationError(f'Select music on hold for announcements in queue {d.number}.')
            if (not 0 <= d.wrap_time <= 3600 or not 0 <= d.prompt_interval <= 3600
                    or not 0 <= d.escalate_after <= 50 or bool(d.periodic_id) != bool(d.prompt_interval)
                    or bool(d.escalation_id) != bool(d.escalate_after) or (d.estimate_wait and not d.announce)):
                raise ValidationError(f'Check wrap-up, prompt interval, wait announcements and escalation on {d.number}.')
            if d.callback_member_id and (d.callback_member_id not in d.member_ids
                                         or not d.callback_member_id.user_id.user):
                raise ValidationError(f'Assign callbacks to a member of queue {d.number} with an Odoo login.')
            data.update(members=sorted(d.member_ids.mapped('number')), ring=d.ring, announce=d.announce,
                        wrap=d.wrap_time, ring_in_use=d.ring_in_use, estimate=d.estimate_wait,
                        periodic=d.periodic_id.id or None, frequency=d.prompt_interval, rounds=d.escalate_after,
                        escalation=d.escalation_id.number or None, callback=d.callback_member_id.number or None,
                        strategy=d.strategy, music=d.music_id.id or None)
        if d.kind in ('user', 'queue'):
            data['unavailable'] = d.unavailable_id.number or None
        if d.kind in ('ivr', 'mailbox'):
            data['sound'] = d.sound_id.id or None
        if d.kind == 'ivr':
            choices = {c.digit: c.target_id.number for c in d.choice_ids}
            if len(choices) != len(d.choice_ids) or not d.sound_id:
                raise ValidationError(f'Check greeting and unique keys for menu {d.number}.')
            if d.ivr_extensions:
                for user in self.search([('kind', '=', 'user'), ('listed', '=', True)]):
                    if choices.setdefault(user.number, user.number) != user.number:
                        raise ValidationError(f'Menu {d.number} already uses extension {user.number}.')
            if not choices:
                raise ValidationError(f'Add menu choices or listed extensions to {d.number}.')
            data.update(choices=choices, attempts=d.ivr_attempts)
        if d.kind in ('user', 'ivr', 'queue'):
            data['fallback'] = d.fallback_id.number or None
        if d.kind == 'mailbox':
            if not d.user_id.user or not d.user_id.user.active:
                raise ValidationError(f'Choose an active Odoo user for mailbox {d.number}.')
            data['owner'] = d.user_id.user.id
        if d.kind == 'conference':
            data['pin'] = d.pin or None
        if d.kind == 'application':
            data['steps'] = d.app_step_ids._export_steps()
        return data


class Choice(models.Model):
    _name = 'connect.asterisk.choice'
    _description = 'Asterisk Voice Menu Key'

    menu_id = fields.Many2one(EXT, required=True, ondelete='cascade')
    digit = fields.Char(string='Digits', required=True)

    @api.constrains('digit')
    def _check_digit(self):
        for rec in self:
            if not re.fullmatch(r'[0-9]{1,15}', rec.digit or ''):
                raise ValidationError('A menu choice must be 1–15 digits.')

    target_id = fields.Many2one(EXT, required=True, ondelete='restrict')


class Route(models.Model):
    _name = 'connect.asterisk.route'
    _description = 'Asterisk Call Route'
    _order = 'sequence, id'

    name = fields.Char(required=True)
    sequence = fields.Integer(default=10)
    active = fields.Boolean(default=True)
    direction = fields.Selection([('in', 'Incoming'), ('out', 'Outgoing')], required=True, default='in')
    trunk_id = fields.Many2one(TRUNK, ondelete='restrict', required=True, string='Provider')
    number_id = fields.Many2one('connect.asterisk.number', ondelete='restrict', string='DID')
    prefix = fields.Char()
    length = fields.Integer(string='Number of digits')
    strip = fields.Integer(string='Strip characters')
    prepend = fields.Char()
    caller_id = fields.Char(string='Outgoing caller ID')
    backup_id = fields.Many2one(TRUNK, ondelete='restrict', string='Backup provider')
    target_id = fields.Many2one(EXT, ondelete='restrict', string='Destination')
    greeting_id = fields.Many2one(SOUND, ondelete='restrict', string='Greeting')
    notice_id = fields.Many2one(SOUND, ondelete='restrict', string='Supervision notice',
                                 help='Enables coaching on this route. Choose the announcement for the caller.')
    survey_id = fields.Many2one(SOUND, ondelete='restrict', string='Satisfaction question',
                                 help='Ask the caller to rate the conversation from 1 to 5 after the employee hangs up.')
    ring_timeout = fields.Integer(string='Ring timeout (s)', default=0,
                                  help='Zero uses the employee or queue timeout.')
    cascade = fields.Boolean(string='Try next matching rule if unanswered')
    schedule_id = fields.Many2one('connect.schedule', ondelete='restrict')
    closed_id = fields.Many2one(EXT, ondelete='restrict', string='Closed destination')

    def _export(self):
        self.ensure_one()
        data = dict(direction=self.direction, trunk=self.trunk_id.id, notice=self.notice_id.id or None)
        if self.direction == 'in':
            if not self.target_id or (self.number_id and not self.number_id.active):
                raise ValidationError(f'Check destination and DID on {self.name}.')
            if not 0 <= self.ring_timeout <= 3600 or (
                    (self.cascade or self.ring_timeout) and self.target_id.kind not in ('user', 'queue')):
                raise ValidationError(f'Use 0–3600 seconds. A timeout or cascade needs an employee or queue on {self.name}.')
            data.update(match=self.number_id.phone_number or '', target=self.target_id.number,
                        greeting=self.greeting_id.id or None, timeout=self.ring_timeout or None,
                        cascade=self.cascade, survey=self.survey_id.id or None)
            if self.schedule_id:
                if not self.closed_id:
                    raise ValidationError('Choose a destination outside working hours.')
                data.update(closed=self.closed_id.number, windows=_windows(self.schedule_id))
        else:
            if (not 0 <= self.strip <= 20 or not 0 <= self.length <= 20
                    or self.length and len((self.prefix or '').lstrip('+')) > self.length
                    or self.backup_id == self.trunk_id):
                raise ValidationError(f'Check number length and provider on {self.name}.')
            data.update(match=self.prefix or '', length=self.length, strip=self.strip,
                        prepend=self.prepend or '', caller=self.caller_id or None,
                        backup=self.backup_id.id or None)
        if any(v and not re.fullmatch(r'[+]?[0-9]{1,20}', v)
               for v in (data['match'], data.get('caller'), data.get('prepend'))):
            raise ValidationError(f'Invalid number on {self.name}. Use digits and an optional leading +.')
        return data


def _windows(schedule):
    today = datetime.now(schedule._get_tz()).date()
    return [[int(start.timestamp()), int(stop.timestamp())]
            for day in schedule.get_day_data(today, 62) for start, stop in day['windows']]


class Voicemail(models.Model):
    _name = 'connect.asterisk.voicemail'
    _description = 'Asterisk Voicemail'
    _order = 'id desc'
    _rec_name = 'filename'

    owner_id = fields.Many2one('res.users', required=True, ondelete='cascade')
    filename = fields.Char(required=True)
    call_id = fields.Many2one('connect.call', ondelete='set null')
    audio = fields.Binary(required=True, attachment=True)

    if release.version_info[0] >= 19:
        _unique_file = Constraint('UNIQUE(filename)', 'Message already stored.')
    else:
        _sql_constraints = [('unique_file', 'UNIQUE(filename)', 'Message already stored.')]

    def write(self, vals):
        result = super().write(vals)
        if 'owner_id' in vals:
            invalidate_read_access(self.env, self._name)
        return result


class Forwarding(models.Model):
    _name = 'connect.asterisk.forwarding'
    _description = 'Personal Asterisk Forwarding'
    _rec_name = 'extension_id'

    extension_id = fields.Many2one(EXT, required=True, ondelete='cascade')
    no_answer_id = fields.Many2one(EXT, ondelete='set null', string='No answer')
    busy_id = fields.Many2one(EXT, ondelete='set null', string='Busy')
    unavailable_id = fields.Many2one(EXT, ondelete='set null', string='Unavailable')
    mobile_allowed = fields.Boolean(compute='_compute_mobile_allowed', compute_sudo=True)
    ring_mobile = fields.Boolean(string='Try my approved mobile after my phones', copy=False)

    @api.depends('extension_id.kind', 'extension_id.mobile_number', 'extension_id.mobile_route_id.active',
                 'extension_id.mobile_route_id.direction', 'extension_id.mobile_route_id.caller_id')
    def _compute_mobile_allowed(self):
        for rec in self:
            d = rec.extension_id
            route = d.mobile_route_id
            rec.mobile_allowed = bool(d.kind == 'user' and d.mobile_number and route.active
                                      and route.direction == 'out' and route.caller_id)

    @api.constrains('ring_mobile', 'extension_id')
    def _check_mobile(self):
        for rec in self:
            if rec.ring_mobile and not rec.mobile_allowed:
                raise ValidationError('Ask a Connect administrator to authorize mobile forwarding first.')

    def write(self, vals):
        if not self.env.su and not self.env.user.has_group(ADMIN):
            targets = {'no_answer_id', 'busy_id', 'unavailable_id'}
            if set(vals) - targets - {'ring_mobile'}:
                raise AccessError('You can only change your own destinations.')
            for key in targets & vals.keys():
                dest = vals[key]
                if dest and not self.env[EXT].search_count([('id', '=', dest)]):
                    raise AccessError('Select a listed extension.')
        result = super().write(vals)
        if 'extension_id' in vals:
            invalidate_read_access(self.env, self._name)
        return result


class Revision(models.Model):
    _name = VERSION
    _description = 'Oduist PBX Publication'
    _order = 'id desc'

    name = fields.Char(required=True)
    snapshot = fields.Text(groups=ADMIN, copy=False)
    digest = fields.Char(copy=False)
    calendar_ids = fields.Json(groups=ADMIN, copy=False)
    feature_codes = fields.Json(groups=ADMIN, copy=False, readonly=True)

    def name_get(self):
        return [(row.id, row.display_name) for row in self]

    @api.depends('name')
    def _compute_display_name(self):
        for rec in self:
            rec.display_name = f'#{rec.id} · {rec.name}' if rec.id else rec.name

    @api.model
    def _publish(self, spec, calendars, name):
        require_admin(self.env)
        version = self.create({'name': name, 'calendar_ids': calendars, 'feature_codes': spec.get('features', {}),
                               'phone_plan': self._phone_plan(spec),
                               'queue_plan': self._queue_plan(spec)})
        spec['revision'] = version.id
        payload = json.dumps(spec, separators=(',', ':'), sort_keys=True)
        version.write({'snapshot': payload, 'digest': hashlib.sha256(payload.encode()).hexdigest()})
        settings = self.env['connect.settings'].search([], limit=1)
        settings.write({'asterisk_pbx_revision_id': version.id})
        return version

    def _acknowledge_phones(self, previous):
        """Advance the directory and replay cutoff only on PBX confirmation."""
        self.ensure_one()
        old = (previous.phone_plan or {}) if previous else {}
        now = time.time()
        plan = {}
        for login, item in (self.phone_plan or {}).items():
            before = old.get(login, {})
            same = all(before.get(k) == item.get(k) for k in ('owner', 'number'))
            since = before.get('since', 0) if same else now if previous else 0
            plan[login] = dict(item, since=since)
        if plan != self.phone_plan:
            self.phone_plan = plan
        numbers = {p['owner']: p['number'] for p in plan.values() if p.get('owner')}
        former = {p['owner']: p['number'] for p in old.values() if p.get('owner')}
        users = self.env['connect.user'].sudo().with_context(active_test=False).search([
            ('user', 'in', list(numbers.keys() | former.keys())),
        ])
        for user in users:
            desired = numbers.get(user.user.id)
            if not desired and user.asterisk_exten_number != former.get(user.user.id):
                continue
            if user.asterisk_exten_number != (desired or False):
                user.asterisk_exten_number = desired or False

    @api.model
    def _current_phones(self, spec):
        phones = {e.asterisk_sip_user: e for e in self.env['connect.asterisk.endpoint'].sudo().search([])}
        for dest in spec['destinations']:
            if dest['kind'] == 'mailbox' and not self.env[EXT].sudo().search_count([
                ('kind', '=', 'mailbox'), ('number', '=', dest['number']),
                ('user_id.user', '=', dest.get('owner')), ('user_id.user.active', '=', True),
            ]):
                return False
            for peer in dest.get('peers', []):
                phone = phones.get(peer['login'])
                if (not phone or not phone.connect_user_id.active
                        or (phone.connect_user_id.user and not phone.connect_user_id.user.active)
                        or (phone.connect_user_id.user.id or None) != dest.get('owner')
                        or phone.asterisk_sip_password != peer['password']):
                    return False
        return True

    def _refresh_windows(self, spec):
        for index, cal_id in (self.calendar_ids or {}).items():
            cal = self.env['connect.schedule'].browse(cal_id).exists()
            spec['routes'][int(index)]['windows'] = _windows(cal) if cal else []

    def action_restore(self):
        require_admin(self.env)
        self.ensure_one()
        settings = self.env['connect.settings'].search([], limit=1)
        settings._check_managed()
        spec = json.loads(self.snapshot)
        settings._check_capabilities(spec)
        if not self._current_phones(spec):
            raise ValidationError('This revision contains a retired phone, credential or mailbox owner. '
                                  'Publish the current employee and device settings instead.')
        # The stored windows cover only 62 days from the original publication.
        self._refresh_windows(spec)
        self._publish(spec, self.calendar_ids, f'Restore #{self.id}')

    @api.model
    def _cron_refresh(self):
        settings = self.env['connect.settings'].sudo().search([], limit=1)
        current = settings.asterisk_pbx_revision_id
        if not (settings.asterisk_enabled and settings.asterisk_managed and current.calendar_ids):
            return
        spec = json.loads(current.snapshot)
        if not self._current_phones(spec):
            _logger.warning('Calendar refresh skipped: PBX revision %s has a retired phone or owner. '
                            'Publish the current settings before its working hours run out.', current.id)
            return
        current._refresh_windows(spec)
        self._publish(spec, current.calendar_ids, 'Scheduled calendar refresh')


class Settings(models.Model):
    _inherit = 'connect.settings'

    asterisk_managed = fields.Boolean(string='Oduist PBX', default=False, groups=ADMIN)
    asterisk_pbx_music_id = fields.Many2one(SOUND, string='Default hold music', groups=ADMIN,
                                             ondelete='restrict')
    asterisk_record_by_default = fields.Boolean(default=True, string='Record by default', groups=ADMIN,
        help='Turn off to record only calls explicitly selected by employee or provider. Never record wins.')
    asterisk_pbx_revision_id = fields.Many2one(VERSION, string='Published', groups=ADMIN,
                                                readonly=True, ondelete='restrict')
    asterisk_pbx_applied = fields.Integer(string='Active revision', readonly=True, groups=ADMIN)
    asterisk_pbx_capabilities = fields.Json(readonly=True, groups=ADMIN)
    asterisk_pbx_status = fields.Char(string='Publication status', readonly=True, groups=ADMIN)
    asterisk_pbx_warning = fields.Char(string='PBX warning', readonly=True, groups=ADMIN)
    asterisk_pbx_diagnostics = fields.Text(string='Live status', readonly=True, groups=ADMIN)
    asterisk_pbx_preview = fields.Text(string='Configuration preview', readonly=True, groups=ADMIN)

    def write(self, vals):
        revision = vals.get('asterisk_pbx_applied')
        previous = self.sudo().asterisk_pbx_applied if revision and len(self) == 1 else False
        result = super().write(vals)
        if revision and revision != previous and len(self) == 1 and self.sudo().asterisk_managed:
            revisions = self.env[VERSION].sudo()
            active = revisions.browse(revision).exists()
            if active:
                active._acknowledge_phones(revisions.browse(previous).exists())
        return result

    def _check_managed(self):
        require_admin(self.env)
        self.ensure_one()
        if not self.asterisk_enabled or not self.asterisk_managed:
            raise ValidationError('Enable Asterisk and Oduist PBX first.')

    def _pbx_snapshot(self, *, include_media=True):
        self._check_managed()
        extensions = self.env[EXT].search([])
        users = extensions.filtered(lambda d: d.kind == 'user')
        if len(users) != len(users.user_id):
            raise ValidationError('Assign each employee one extension with one or more devices.')
        if not users:
            raise ValidationError('Add an employee extension first.')
        routes = self.env['connect.asterisk.route'].search([])
        destinations = {d.number: d._export() for d in extensions}
        policies = {d.number: d._mobile_policy(routes) for d in users}
        for fwd in self.env['connect.asterisk.forwarding'].search([]):
            dest = destinations.get(fwd.extension_id.number)
            if dest and dest['kind'] == 'user':
                if fwd.ring_mobile and policies[fwd.extension_id.number]:
                    dest['mobile'] = policies[fwd.extension_id.number]
                for key, target in [('fallback', fwd.no_answer_id), ('busy', fwd.busy_id),
                                    ('unavailable', fwd.unavailable_id)]:
                    if target:
                        dest[key] = target.number
        checked = set()

        def validate(number, path):
            if not number or number in checked:
                return
            if number in path or number not in destinations:
                raise ValidationError('Invalid forwarding path: ' + ' → '.join(path + [number]))
            dest = destinations[number]
            for ref in [dest.get(key) for key in ('fallback', 'busy', 'unavailable', 'escalation')] + list(
                    dest.get('choices', {}).values()):
                validate(ref, path + [number])
            for step in dest.get('steps', []):
                validate(step.get('target'), path + [number])
            checked.add(number)

        for number in destinations:
            validate(number, [])
        trunks = self.env[TRUNK].search([])
        trunks._check_ingress(routes)
        for index, route in enumerate(routes):
            if route.direction != 'in' or not route.cascade:
                continue
            if not any(r.direction == 'in' and
                       (r.trunk_id.ingress_id or r.trunk_id) == (route.trunk_id.ingress_id or route.trunk_id)
                       and (not r.number_id or not route.number_id or r.number_id == route.number_id)
                       for r in routes[index + 1:]):
                raise ValidationError(f'Add a later matching inbound rule after {route.name}.')
        audio = (extensions.sound_id | extensions.music_id | extensions.periodic_id
                 | self.asterisk_pbx_music_id | routes.greeting_id | routes.notice_id | routes.survey_id
                 | routes.announcement_sound_id)
        audio |= extensions.filtered(lambda d: d.kind == 'application').app_step_ids.filtered(
            lambda step: step.operation in ('play', 'music')).sound_id
        spec = dict(protocol=1, record=bool(self.asterisk_recordings_enabled),
                    record_default=bool(self.asterisk_record_by_default),
                    features=self._pbx_features(extensions),
                    music=self.asterisk_pbx_music_id.id or None,
                    destinations=list(destinations.values()), trunks=[t._export() for t in trunks],
                    routes=[r._export() for r in routes],
                    media={str(a.id): binary_base64(a.with_context(bin_size=False).audio) for a in audio}
                    if include_media else {})
        calendars = {str(i): r.schedule_id.id for i, r in enumerate(routes)
                     if r.direction == 'in' and r.schedule_id}
        return spec, calendars, users

    def action_pbx_preview(self):
        spec, _, _ = self._pbx_snapshot(include_media=False)
        lines = [f"{d['number']}  {d['kind']}  " + ', '.join(
            p['login'] for p in d.get('peers', [])) for d in spec['destinations']]
        default = 'record' if spec['record_default'] else 'skip'
        lines.append('Recording default — ' + (default if spec['record'] else 'disabled'))
        for item in spec['destinations'] + spec['trunks']:
            if item.get('recording', 'inherit') != 'inherit':
                label = item.get('number') or f"Provider {item['id']}"
                lines.append(f"{label} — {dict(RECORDING)[item['recording']]}")
        for trunk in spec['trunks']:
            owner = trunk['ingress'] or trunk['id']
            lines.append(f"Provider {trunk['id']}  {trunk['transport'].upper()}  "
                         f"{','.join(trunk['options']['codecs'])}  incoming via {owner}")
        for r in spec['routes']:
            if r['direction'] == 'in':
                dest = r['target']
                if r.get('closed'):
                    dest += ' / closed → ' + r['closed']
                extra = f" ({r['timeout']} s)" if r.get('timeout') else ''
                if r.get('cascade'):
                    extra += ' → next on no answer'
                lines.append(f"In  provider {r['trunk']}  {r['match'] or '*'} → {dest}{extra}")
            else:
                lines.append(f"Out  {r['match'] or '*'}  strip {r['strip']}  "
                             f"prepend {r['prepend'] or '–'} → provider {r['trunk']}"
                             + (' · announcements enabled' if r.get('announcement') else ''))
        for d in spec['destinations']:
            if d.get('steps'):
                lines.append(d['number'] + ' — ' + ' → '.join(
                    step['op'] + (' ' + step['target'] if 'target' in step else '') for step in d['steps']))
            if d.get('mobile'):
                r = spec['routes'][d['mobile']['route']]
                lines.append(f"{d['number']} → mobile ending {d['mobile']['number'][-4:]} via provider {r['trunk']}")
        self.asterisk_pbx_preview = '\n'.join(lines)

    def _check_capabilities(self, spec):
        if not self.asterisk_tls_ready and any(p.get('transport') == 'tls' for p in spec['trunks'] +
                                              [p for d in spec['destinations'] for p in d.get('peers', [])]):
            raise ValidationError('Configure the SIP TLS listener and wait for a PBX report before publishing.')
        if ('applications' not in (self.asterisk_pbx_capabilities or [])
                and any(d['kind'] == 'application' for d in spec['destinations'])):
            raise ValidationError('Upgrade Oduist PBX and wait for application support before publishing.')
        if ('announcements' not in (self.asterisk_pbx_capabilities or [])
                and any(r.get('announcement') for r in spec['routes'])):
            raise ValidationError('Upgrade Oduist PBX and wait for announcement support before publishing.')

    def action_pbx_apply(self):
        spec, calendars, users = self._pbx_snapshot()
        self._check_capabilities(spec)
        for d in users:
            Forward = self.env['connect.asterisk.forwarding']
            if not Forward.search_count([('extension_id', '=', d.id)]):
                Forward.create({'extension_id': d.id})
        self.env[VERSION]._publish(spec, calendars, '{} extensions, {} routes'.format(
            len(spec['destinations']), len(spec['routes'])))
        return {'type': 'ir.actions.client', 'tag': 'connect_asterisk.soft_reload'}
