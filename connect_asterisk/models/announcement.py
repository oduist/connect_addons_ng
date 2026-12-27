"""Attended service announcements with a separate, permanent suppression register."""
from odoo.addons.connect.compat import check_access
from datetime import timedelta
import json
import re
import secrets
import time

from odoo import api, fields, models, release
from odoo.exceptions import ValidationError
from odoo.addons.connect.compat import binary_base64

from .pbx import ADMIN, VERSION, require_admin
from .routing_map import matches

if release.version_info[0] >= 19:
    from odoo.models import Constraint


CONTACT = 'connect.asterisk.announcement.contact'
BATCH = 'connect.asterisk.announcement'
ATTEMPT = 'connect.asterisk.announcement.attempt'
ROUTE = 'connect.asterisk.route'
E164 = r'\+[1-9][0-9]{6,14}'
TOKEN = r'[0-9a-f]{32}'
IN_FLIGHT = ('calling', 'answered')
RESULTS = [('queued', 'Queued'), ('calling', 'Calling'), ('answered', 'Answered'),
           ('played', 'Prompt ended'), ('confirmed', 'Acknowledged'), ('refused', 'Opted out'),
           ('interrupted', 'Interrupted'), ('failed', 'Failed'), ('no_answer', 'No answer'),
           ('unknown', 'Unconfirmed'), ('skipped', 'Skipped')]


def _check_input(records, values, names):
    require_admin(records.env)
    if any(set(data) - names for data in values) or any(row.state != 'draft' for row in records):
        raise ValidationError('Only editable fields on a draft can be changed.')


def _without_defaults(records):
    return records.with_context({k: v for k, v in records.env.context.items() if not k.startswith('default_')})


class Route(models.Model):
    _inherit = ROUTE

    announcement_sound_id = fields.Many2one('connect.asterisk.sound', string='Announcement prompt',
                                             groups=ADMIN, ondelete='restrict', copy=False)

    def _export(self):
        item = super()._export()
        if self.announcement_sound_id:
            if (self.direction != 'out' or not re.fullmatch(E164, self.caller_id or '')
                    or not re.fullmatch(r'[+]?[1-9][0-9]{0,14}', self.prefix or '')
                    or not 7 <= self.length <= 15 or self.prepend or self.backup_id
                    or self.strip not in (0, int(self.prefix.startswith('+')))):
                raise ValidationError('Announcements require an outbound prefix, a fixed length of 7–15 digits '
                                      'and an E.164 caller ID. Only a leading + may be stripped. '
                                      'Leave the prepend and backup provider empty.')
            item['announcement'] = dict(route=self.id, sound=self.announcement_sound_id.id)
        return item


class Contact(models.Model):
    _name = CONTACT
    _description = 'Voice Announcement Consent'
    _order = 'name, id'
    _rec_names_search = ['name', 'number']

    name = fields.Char(required=True)
    number = fields.Char(required=True, copy=False, index=True)
    evidence = fields.Text(string='Consent evidence', copy=False)
    state = fields.Selection([('draft', 'Draft'), ('approved', 'Opted in'), ('blocked', 'Do not call')],
                             required=True, readonly=True, copy=False, default='draft')
    approved_by = fields.Many2one('res.users', readonly=True, copy=False)
    approved_at = fields.Datetime(readonly=True, copy=False)
    blocked_by = fields.Many2one('res.users', readonly=True, copy=False)
    blocked_at = fields.Datetime(readonly=True, copy=False)
    recipient_refusal = fields.Boolean(string='Opted out by phone', readonly=True, copy=False)

    if release.version_info[0] >= 19:
        _one_number = Constraint('UNIQUE(number)', 'Check the existing consent record for this number.')
    else:
        _sql_constraints = [('one_number', 'UNIQUE(number)', 'Check the existing consent record for this number.')]

    def name_get(self):
        return [(row.id, row.display_name) for row in self]

    @api.depends('name', 'number')
    def _compute_display_name(self):
        for rec in self:
            rec.display_name = f'{rec.name} · {rec.number}'

    @api.model_create_multi
    def create(self, vals_list):
        _check_input(self, vals_list, {'name', 'number', 'evidence'})
        return super(Contact, _without_defaults(self)).create(vals_list)

    def write(self, vals):
        _check_input(self, [vals], {'name', 'number', 'evidence'})
        return super().write(vals)

    @api.constrains('number')
    def _check_number(self):
        for rec in self:
            if not re.fullmatch(E164, rec.number or ''):
                raise ValidationError('Use an E.164 number with a leading plus and 7–15 digits.')

    def action_confirm(self):
        self.ensure_one()
        require_admin(self.env)
        if self.state != 'draft' or not (self.evidence or '').strip():
            raise ValidationError('Record the source and date of consent on a draft first.')
        super().write(dict(state='approved', approved_by=self.env.uid, approved_at=fields.Datetime.now()))
        return {'type': 'ir.actions.client', 'tag': 'connect_asterisk.soft_reload'}

    def action_block(self):
        self.ensure_one()
        require_admin(self.env)
        self._block(self.env.uid)
        return {'type': 'ir.actions.client', 'tag': 'connect_asterisk.soft_reload'}

    def _block(self, user_id=None):
        self.ensure_one()
        if self.state != 'blocked':
            super(Contact, self.sudo()).write(dict(state='blocked', blocked_by=user_id or False,
                                                    blocked_at=fields.Datetime.now(),
                                                    recipient_refusal=not user_id))
        waiting = self.env[ATTEMPT].sudo().search([('contact_id', '=', self.id), ('state', '=', 'queued')])
        waiting.write(dict(state='skipped', finished_at=fields.Datetime.now()))


class Announcement(models.Model):
    _name = BATCH
    _description = 'Voice Announcement'
    _order = 'id desc'

    name = fields.Char(required=True)
    route_id = fields.Many2one(ROUTE, required=True, ondelete='restrict', string='Outgoing route',
                               domain="[('direction', '=', 'out'), ('announcement_sound_id', '!=', False)]")
    sound_id = fields.Many2one(related='route_id.announcement_sound_id', string='Current prompt')
    contact_ids = fields.Many2many(CONTACT, 'connect_asterisk_announcement_contacts', 'campaign_id', 'contact_id',
                                   string='Recipients', domain="[('state', '=', 'approved')]", copy=False)
    verified = fields.Boolean(string='The prompt explains key 1 to confirm and key 9 to opt out', copy=False)
    attempt_ids = fields.One2many(ATTEMPT, 'campaign_id', string='Delivery log', readonly=True)
    revision_id = fields.Many2one(VERSION, readonly=True, copy=False, ondelete='restrict')
    caller = fields.Char(readonly=True, string='Published caller ID', copy=False)
    reviewed_by = fields.Many2one('res.users', readonly=True, copy=False)
    reviewed_at = fields.Datetime(readonly=True, copy=False)
    started_by = fields.Many2one('res.users', readonly=True, copy=False)
    started_at = fields.Datetime(readonly=True, copy=False)
    until = fields.Datetime(readonly=True, copy=False, string='Run until')
    session = fields.Char(readonly=True, copy=False, groups='base.group_no_one')
    slot = fields.Char(readonly=True, copy=False, groups='base.group_no_one')
    note = fields.Char(readonly=True, copy=False)
    state = fields.Selection([('draft', 'Draft'), ('ready', 'Ready'), ('running', 'Running'),
                              ('paused', 'Paused'), ('finished', 'Finished'), ('cancelled', 'Cancelled')],
                             required=True, default='draft', readonly=True, copy=False, index=True)

    if release.version_info[0] >= 19:
        _one_active = Constraint('UNIQUE(slot)', 'Another announcement is running.')
    else:
        _sql_constraints = [('one_active', 'UNIQUE(slot)', 'Another announcement is running.')]

    @api.model_create_multi
    def create(self, vals_list):
        _check_input(self, vals_list, {'name', 'route_id', 'contact_ids', 'verified'})
        return super(Announcement, _without_defaults(self)).create(vals_list)

    def write(self, vals):
        _check_input(self, [vals], {'name', 'route_id', 'contact_ids', 'verified'})
        return super().write(vals)

    def _transition(self, **vals):
        return super(Announcement, self.sudo()).write(vals)

    def _check(self, allowed):
        self.ensure_one()
        require_admin(self.env)
        check_access(self, 'write')
        if self.state not in allowed:
            raise ValidationError('Refresh the announcement and check its status.')

    def _published(self):
        s = self.env['connect.settings'].sudo().search([], limit=1)
        revision = s.asterisk_pbx_revision_id
        if not (s.asterisk_enabled and s.asterisk_managed and revision and self.route_id.active
                and s.asterisk_pbx_applied == revision.id and s.asterisk_announcement_session
                and 'announcements' in (s.asterisk_pbx_capabilities or []) and not s.asterisk_pbx_warning
                and s.asterisk_health_seen and s.asterisk_health_seen >= fields.Datetime.now() - timedelta(seconds=90)):
            raise ValidationError('Check that the upgraded PBX is online and the publication has been applied.')
        spec = json.loads(revision.snapshot)
        rule = next((r for r in spec['routes'] if r.get('announcement', {}).get('route') == self.route_id.id), None)
        sound = self.sound_id.with_context(bin_size=False)
        if not (rule and sound and rule == self.route_id._export()
                and spec['media'].get(str(sound.id)) == binary_base64(sound.audio)):
            raise ValidationError('Publish this outbound route and its current announcement prompt first.')
        return s, spec, rule

    def action_review(self):
        self._check(('draft',))
        if not self.verified or not self.contact_ids or any(c.state != 'approved' for c in self.contact_ids):
            raise ValidationError('Select opted-in recipients and verify the instructions in the prompt.')
        s, spec, rule = self._published()
        rows = []
        for recipient in self.contact_ids:
            value = recipient.number if rule['match'].startswith('+') else recipient.number[1:]
            target = value[rule['strip']:]
            first = next((r for r in spec['routes'] if r['direction'] == 'out' and matches(r, value)), None)
            features = spec.get('features', {})
            park = features.get('park', 7000)
            if (first != rule or target.lstrip('+') != recipient.number[1:]
                    or value in {d['number'] for d in spec['destinations']}
                    or value in {str(n) for n in range(park, park + features.get('slots', 20) + 1)}):
                raise ValidationError(f'{recipient.name} cannot be reached through this published rule.')
            rows.append(dict(campaign_id=self.id, contact_id=recipient.id, target=target))
        self._transition(state='ready', revision_id=s.asterisk_pbx_applied, caller=rule['caller'],
                         reviewed_by=self.env.uid, reviewed_at=fields.Datetime.now())
        _without_defaults(self.env[ATTEMPT].sudo()).create(rows)
        return {'type': 'ir.actions.client', 'tag': 'connect_asterisk.soft_reload'}

    def action_start(self):
        self._check(('ready', 'paused'))
        s, _, _ = self._published()
        if self.revision_id.id != s.asterisk_pbx_applied:
            raise ValidationError('The publication changed. Cancel and review a new announcement.')
        if not self.attempt_ids.filtered(lambda a: a.state == 'queued' and a.contact_id.state == 'approved'):
            raise ValidationError('No eligible recipients remain.')
        now = fields.Datetime.now()
        self._transition(state='running', slot='active', started_by=self.env.uid, started_at=now,
                         session=s.asterisk_announcement_session, until=now + timedelta(minutes=15), note=False)
        s._asterisk_agent_sync()
        return {'type': 'ir.actions.client', 'tag': 'connect_asterisk.soft_reload'}

    def action_pause(self):
        self._check(('running',))
        self._transition(state='paused', slot=False, note='Paused by an administrator.')
        return {'type': 'ir.actions.client', 'tag': 'connect_asterisk.soft_reload'}

    def action_refresh(self):
        require_admin(self.env)
        self._expire()
        return {'type': 'ir.actions.client', 'tag': 'connect_asterisk.soft_reload'}

    def action_cancel(self):
        self._check(('draft', 'ready', 'paused', 'running'))
        self._transition(state='cancelled', slot=False, note=False)
        self.attempt_ids.sudo().filtered(lambda a: a.state == 'queued').write(
            dict(state='skipped', finished_at=fields.Datetime.now()))
        return {'type': 'ir.actions.client', 'tag': 'connect_asterisk.soft_reload'}

    @api.model
    def _expire(self):
        now = fields.Datetime.now()
        self.sudo().search([('state', '=', 'running'), ('until', '<=', now)])._transition(
            state='paused', slot=False, note='The sending window ended.')
        timed_out = self.env[ATTEMPT].sudo().search([('state', 'in', IN_FLIGHT),
                                                    ('sent_at', '<', now - timedelta(minutes=5))])
        timed_out.write(dict(state='unknown', finished_at=now))
        timed_out.campaign_id.filtered(lambda b: b.state == 'running')._transition(
            state='paused', slot=False, note='Missing delivery result. Check the PBX before continuing.')

    @api.model
    def _offer(self, settings, revision, nonce):
        batch = self.sudo().search([('state', '=', 'running')], limit=1)
        if not batch:
            return None
        self.env.cr.execute('SELECT id FROM connect_asterisk_announcement WHERE id = %s FOR UPDATE SKIP LOCKED',
                            (batch.id,))
        if not self.env.cr.fetchone():
            return None
        now = fields.Datetime.now()
        if (batch.until <= now or batch.session != settings.asterisk_announcement_session
                or 'announcements' not in (settings.asterisk_pbx_capabilities or [])
                or batch.revision_id.id != revision or revision != settings.asterisk_pbx_revision_id.id
                or settings.asterisk_pbx_warning or not batch.route_id.active):
            batch._transition(state='paused', slot=False, note='Check the sending window, PBX and publication.')
            return None
        log = self.env[ATTEMPT].sudo()
        if log.search_count([('state', 'in', IN_FLIGHT)]):
            return None
        job = log.search([('campaign_id', '=', batch.id), ('state', '=', 'queued')], order='id', limit=1)
        if not job:
            batch._transition(state='finished', slot=False, note=False)
            return None
        # Odoo datetimes truncate fractions. Equal whole seconds can be less than 30 s apart.
        if (not isinstance(nonce, str) or not re.fullmatch(TOKEN, nonce)
                or log.search_count([('sent_at', '>=', now - timedelta(seconds=30))], limit=1)):
            return None
        self.env.cr.execute('SELECT id FROM connect_asterisk_announcement_contact WHERE id = %s FOR UPDATE SKIP LOCKED',
                            (job.contact_id.id,))
        if not self.env.cr.fetchone():
            return None
        if job.contact_id.state != 'approved':
            job.write(dict(state='skipped', finished_at=now))
            return None
        job.write(dict(state='calling', sent_at=now))
        return dict(ref=job.ref, nonce=nonce, revision=revision, route=batch.route_id.id,
                    number=job.contact_id.number, expires=int(time.time()) + 20)


class Attempt(models.Model):
    _name = ATTEMPT
    _description = 'Announcement Delivery'
    _order = 'id'
    _rec_name = 'target'

    campaign_id = fields.Many2one(BATCH, required=True, ondelete='restrict', index=True)
    contact_id = fields.Many2one(CONTACT, required=True, ondelete='restrict', index=True, string='Recipient')
    target = fields.Char(required=True, string='Dialed number')
    ref = fields.Char(default=lambda self: secrets.token_hex(16), required=True, groups='base.group_no_one')
    state = fields.Selection(RESULTS, required=True, default='queued', index=True)
    sent_at = fields.Datetime(index=True, string='Dispatched')
    answered_at = fields.Datetime()
    finished_at = fields.Datetime()

    if release.version_info[0] >= 19:
        _one_delivery = Constraint('UNIQUE(campaign_id,contact_id)', 'Duplicate recipient.')
        _one_reference = Constraint('UNIQUE(ref)', 'Duplicate delivery reference.')
    else:
        _sql_constraints = [('one_delivery', 'UNIQUE(campaign_id,contact_id)', 'Duplicate recipient.'),
                            ('one_reference', 'UNIQUE(ref)', 'Duplicate delivery reference.')]

    @api.model
    def _observe(self, event):
        ref, result = event.get('Ref'), event.get('State')
        if (not isinstance(ref, str) or not re.fullmatch(TOKEN, ref)
                or result not in ('answered', 'confirmed', 'played', 'refused', 'ended', 'no_answer', 'failed', 'unknown')):
            return
        job = self.sudo().search([('ref', '=', ref)], limit=1)
        if not job or not job.sent_at or job.state == 'refused':
            return
        now = fields.Datetime.now()
        if result == 'refused':
            job.contact_id._block()
        elif job.state not in IN_FLIGHT:
            return
        if result == 'answered':
            if not job.answered_at:
                job.write(dict(state=result, answered_at=now))
            return
        if result == 'ended':
            result = 'interrupted' if job.answered_at else 'no_answer'
        job.write(dict(state=result, finished_at=now))
        batch = job.campaign_id
        if result == 'unknown' and batch.state == 'running':
            batch._transition(state='paused', slot=False, note='Missing AMI confirmation. Check the PBX.')
        elif (batch.state in ('running', 'paused')
              and not batch.attempt_ids.filtered(lambda a: a.state in ('queued', *IN_FLIGHT))):
            batch._transition(state='finished', slot=False, note=False)


class Settings(models.Model):
    _inherit = 'connect.settings'

    asterisk_announcement_session = fields.Char(readonly=True, groups=ADMIN)
