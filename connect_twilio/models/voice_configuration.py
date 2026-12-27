"""Reviewed Voice configurations and local routing policy (ADR-118)."""

import json

from odoo import api, fields, models, release
from odoo.exceptions import AccessError, UserError, ValidationError

from .catalog import check_review, review_values
from .recording_access import TRACKS
from .twilio_api import account_sid, callback_url, paid_request, region, rejection, reload_form, require_admin, revision
from .voice_configuration_api import (
    ADMIN, KINDS, MODEL, Resource, catalog, change_client_default, client_default, fingerprint, voice_client,
)
from .voice_configuration_values import AGENTS, LANGUAGES, MODELS, compatible_payload, import_values, publication

UNIQUE = 'UNIQUE(account_sid, region, kind, remote_id)'
DUPLICATE = 'This Voice configuration is already linked to the account.'
INPUTS = {'name', 'kind', 'description', 'track', 'mix', 'trim', 'batch_id', 'redaction_id',
          'speech_model', 'language', 'agent_type', 'customer_second', 'conversation_configuration',
          'notification_url', 'redaction_fields', 'redaction_categories'}
OPERATIONS = [('save', 'Publish changes'), ('patch', 'Update redaction fields and categories'),
              ('delete', 'Remove from Twilio'), ('assign', 'Make Client default'),
              ('clear', 'Clear Client default')]


class VoiceProfile(models.Model):
    _name = MODEL
    _description = 'Twilio Voice configuration'
    _order = 'kind, name, id'

    name = fields.Char('Name', required=True)
    kind = fields.Selection(KINDS, 'Type', required=True, default='Recording')
    account_sid = fields.Char('Account SID', required=True, readonly=True, copy=False,
                              default=lambda self: account_sid(self.env))
    region = fields.Char('Region', required=True, readonly=True, copy=False, default=lambda self: region(self.env))
    description = fields.Char()
    state = fields.Selection([('draft', 'Draft'), ('ready', 'Verified'), ('edited', 'Edited'),
                              ('external', 'External settings'), ('uncertain', 'Check Twilio'),
                              ('removed', 'Removed')], default='draft', required=True, readonly=True, copy=False)
    lookup = fields.Char('ID or unique name', copy=False)
    remote_id = fields.Char('Remote identifier', readonly=True, copy=False)
    remote_revision = fields.Char('Remote fingerprint', readonly=True, copy=False)
    remote_version = fields.Integer('Remote version', readonly=True, copy=False)
    remote_checked = fields.Datetime('Last checked', readonly=True, copy=False)
    current_default = fields.Char('Current Client default', readonly=True, copy=False)
    catalog = fields.Text('Remote configurations', readonly=True, copy=False)
    track = fields.Selection(TRACKS, default='both')
    mix = fields.Boolean('Mix both sides into mono')
    trim = fields.Boolean('Trim leading and trailing silence')
    batch_id = fields.Many2one(MODEL, 'Automatic transcription', ondelete='restrict')
    redaction_id = fields.Many2one(MODEL, 'Redaction', ondelete='restrict')
    speech_model = fields.Selection(MODELS, default='twilio_managed')
    language = fields.Selection([(code, code) for code in LANGUAGES], default='en-US')
    agent_type = fields.Selection(AGENTS, 'Agent', default='HUMAN_AGENT')
    customer_second = fields.Boolean('Customer on channel 2')
    conversation_configuration = fields.Char('Conversation configuration ID')
    notification_url = fields.Char('Client notification URL')
    redaction_fields = fields.Text('Field codes')
    redaction_categories = fields.Text('Category codes')
    operation = fields.Selection(OPERATIONS, required=True, default='save', copy=False)
    change_note = fields.Char('Impact and fee review', copy=False)
    review_preview = fields.Text('Change preview', readonly=True, copy=False)
    review_revision = fields.Char(readonly=True, copy=False)
    review_checked = fields.Datetime(readonly=True, copy=False)
    review_reviewer = fields.Many2one('res.users', readonly=True, copy=False)
    if release.version_info[0] >= 19:
        _remote_scope = models.Constraint(UNIQUE, DUPLICATE)
    else:
        _sql_constraints = [('remote_scope', UNIQUE, DUPLICATE)]

    @api.model_create_multi
    def create(self, vals_list):
        require_admin(self, 'create')
        records = super().create(vals_list)
        for rec in records:
            rec._account()
            if rec.state != 'draft' or rec.remote_id or rec.remote_revision or rec.review_revision:
                raise AccessError('Use Refresh to load an existing configuration.')
        return records

    def write(self, vals):
        require_admin(self)
        if set(vals) - INPUTS - {'operation', 'change_note', 'lookup'}:
            raise AccessError('Use the Voice configuration actions to change the remote state.')
        for rec in self:
            rec._account()
            if rec.state == 'uncertain' and set(vals) != {'lookup'}:
                raise UserError('Reconcile this configuration with Twilio first.')
            if rec.state == 'removed' or ('kind' in vals and rec.remote_id):
                raise UserError('Create a separate draft for a different configuration.')
            updates = dict(vals, **review_values(rec, 'review', False, False))
            if vals.keys() & INPUTS and rec.state == 'ready':
                rec._dependencies(None, 'edit')
                updates['state'] = 'edited'
            if 'kind' in vals:
                updates.update(catalog=False, current_default=False)
            rec._save(updates)
        return True

    def _save(self, vals):
        return super(VoiceProfile, self).write(vals)

    def _account(self):
        self.ensure_one()
        if self.account_sid != account_sid(self.env) or self.region != region(self.env) or self.region != 'us1':
            raise ValidationError('Select the same Twilio US1 account as the configuration.')

    def _client(self):
        self.ensure_one()
        require_admin(self)
        self._account()
        if self.kind == 'Client' and not self.env['connect.settings'].get_param('twilio_client_configurations'):
            raise AccessError('Enable Client Configurations only for an account with Private Beta access.')
        return voice_client(self.env)

    local_revision = fields.Char('Local fingerprint', readonly=True, copy=False)

    def _compatible(self, kind):
        self.ensure_one()
        self._account()
        if (self.kind != kind or self.state != 'ready' or not self.remote_id or not self.remote_revision
                or fingerprint(publication(self)) != self.local_revision):
            raise ValidationError('Select a verified %s configuration in this account.' % dict(KINDS)[kind])

    def _assert_policy(self):
        settings = self.env['connect.settings'].sudo()
        if self.kind in ('Recording', 'Account'):
            if self.redaction_id and not settings.get_param('twilio_require_redaction'):
                raise ValidationError('Enable the local redaction hold before using this profile.')
            if self.batch_id and (settings.get_param('twilio_batch_mode') != 'expect'
                                  or settings.get_param('s3_recordings_enabled')):
                raise ValidationError('Select automatic Twilio processing and use Twilio storage first.')

    def _unique(self, key):
        if key and self.search_count([('id', '!=', self.id), ('kind', '=', self.kind),
                                      ('account_sid', '=', self.account_sid), ('region', '=', self.region),
                                      ('remote_id', '=', key)]):
            raise ValidationError('Open the existing configuration for this remote identifier.')

    def action_list(self):
        client = self._client()
        results = catalog(client, self.account_sid, self.kind)
        self._save({'catalog': '\n'.join('%s · %s' % (name, key) for name, key in results) or 'No configurations.'})
        return reload_form()

    def _remember(self, row, *, loaded=False):
        key = 'Recording' if self.kind == 'Account' else row['id']
        self._unique(key)
        try:
            if loaded:
                self._save(import_values(self, row))
            intent = publication(self)
            accepted = compatible_payload(row, intent)
        except (ValidationError, TypeError, KeyError, AttributeError):
            accepted = False
        local = fingerprint(intent) if accepted else False
        self._save(dict(review_values(self, 'review', False, False), remote_id=key, lookup=False,
                        remote_revision=fingerprint(row), local_revision=local,
                        remote_version=row.get('version') or 0, remote_checked=fields.Datetime.now(),
                        state='ready' if accepted else 'external', change_note=False, operation='save'))

    can_publish = fields.Boolean(compute='_compute_can_publish')

    def _compute_can_publish(self):
        enabled = self.env['connect.settings'].get_param('twilio_publish_voice_profiles')
        for rec in self:
            rec.can_publish = bool(enabled)

    def _removed(self):
        self._save(dict(review_values(self, 'review', False, False), state='removed', remote_id=False,
                        remote_checked=fields.Datetime.now(), change_note=False, operation='save'))

    def action_refresh(self):
        client = self._client()
        key = self.remote_id or self.lookup or (self.kind not in ('Redaction', 'Account') and self.name)
        if self.kind == 'Account':
            key = None
        # Reconcile a lost DELETE response only on Twilio's explicit 20404
        # for the same, previously verified ID or account-level singleton.
        deleting = self.state == 'uncertain' and self.operation == 'delete' and bool(self.remote_id)
        row = Resource(client, self.account_sid, self.kind, key).fetch(missing=deleting)
        if deleting and row is None:
            self._removed()
            return reload_form()
        self._remember(row, loaded=True)
        if self.kind == 'Client':
            self.action_check_default()
        return reload_form()

    def action_check_default(self):
        client = self._client()
        if self.kind != 'Client':
            raise ValidationError('Select a Client configuration.')
        row = client_default(client, self.account_sid)
        self._save({'current_default': (row or {}).get('id') or False})
        return reload_form()

    def _dependencies(self, client, operation):
        if operation in ('delete', 'update', 'patch', 'edit'):
            settings = self.env['connect.settings'].search([], limit=1)
            linked = self.search_count([('state', '!=', 'removed'), '|',
                                        ('redaction_id', '=', self.id), ('batch_id', '=', self.id)])
            if linked or settings.twilio_capture_profile_id == self:
                raise UserError('Unlink the dependent profiles or active recording selection first.')
        if self.kind in ('Recording', 'Account') and operation in ('create', 'update'):
            self._assert_policy()
            for item in self.redaction_id | self.batch_id:
                actual = Resource(client, self.account_sid, item.kind, item.remote_id).fetch()
                if fingerprint(actual) != item.remote_revision:
                    raise UserError('A linked processor has changed in Twilio. Refresh it first.')

    def _plan(self):
        client = self._client()
        if self.state in ('external', 'uncertain', 'removed'):
            raise UserError('Load a supported configuration before making changes.')
        if not (self.change_note or '').strip():
            raise ValidationError('Record the review of costs and affected workflows.')
        op = self.operation
        if op == 'save':
            op = 'update' if self.remote_id else 'create'
        if op != 'create' and not self.remote_id:
            raise ValidationError('Load the existing profile first.')
        if op in ('assign', 'clear') and (self.kind != 'Client' or self.state != 'ready'):
            raise ValidationError('Select a verified Client profile for the default.')
        if op == 'patch' and self.kind != 'Redaction':
            raise ValidationError('Only redaction fields support a partial update.')
        self._dependencies(client, op)
        key = None if self.kind == 'Account' else self.remote_id or None
        resource = Resource(client, self.account_sid, self.kind, key)
        current = None
        if op != 'create':
            current = resource.fetch()
            if fingerprint(current) != self.remote_revision:
                raise UserError('The remote configuration changed. Refresh and review it again.')
        elif self.kind != 'Redaction':
            self._unique('Recording' if self.kind == 'Account' else None)
            lookup = None if self.kind == 'Account' else self.name
            if Resource(client, self.account_sid, self.kind, lookup).fetch(missing=True):
                raise UserError('This profile already exists. Load it before changing it.')
        default = None
        if self.kind == 'Client' and op in ('assign', 'clear', 'delete'):
            default = (client_default(client, self.account_sid) or {}).get('id')
            if op == 'clear' and default != self.remote_id:
                raise UserError('Select the current Client default to clear it.')
            if op == 'delete' and default == self.remote_id:
                raise UserError('Clear the Client default before removing this configuration.')
        body = {}
        if op in ('create', 'update', 'patch'):
            body = publication(self)
            if op == 'patch':
                if ((body.get('description') or '') != (current.get('description') or '')
                        or body['displayName'] != current.get('displayName')):
                    raise ValidationError('Use Publish changes to update the redaction name or description.')
                body = {k: body[k] for k in ('fields', 'categories')}
        elif op == 'assign':
            body = {'configuration_id': self.remote_id}
        digest = revision(self.id, self.account_sid, self.region, self.kind, self.remote_id, self.change_note,
                          op, current, default, body)
        summary = ['%s · %s · %s' % (op.upper(), self.kind, self.remote_id or self.name), self.account_sid,
                   'Impact review: ' + self.change_note]
        if self.kind == 'Account':
            summary.append('Changes the account default, including applications outside Odoo.')
        if self.kind == 'Client':
            summary.append('Current Client default: %s' % (default or 'not selected for this action'))
        if current:
            summary.append('Before\n' + json.dumps(current, indent=2, sort_keys=True))
        if body:
            summary.append('Request\n' + json.dumps(body, indent=2, sort_keys=True))
        return client, resource, op, body, current, digest, '\n'.join(summary)

    def action_review(self):
        *_, digest, preview = self._plan()
        self._save(review_values(self, 'review', digest, preview))
        return reload_form()

    def action_publish(self):
        check_review(self, 'review')
        if not self.env['connect.settings'].get_param('twilio_publish_voice_profiles'):
            raise AccessError('Publishing Voice configurations is disabled.')
        client, resource, op, body, current, digest, _ = self._plan()
        if digest != self.review_revision:
            raise UserError('The configuration or its dependencies changed. Review it again.')

        def submit():
            if op in ('assign', 'clear'):
                key = self.remote_id if op == 'assign' else None
                change_client_default(client, self.account_sid, key)
                return {'default': key}
            result = resource.submit(op, body, current)
            return {'result': json.dumps(result, sort_keys=True)}

        try:
            receipt = paid_request(self.env, 'VoiceConfiguration', (self.id, digest), body, submit)
        except UserError as exc:
            if rejection(exc):
                raise UserError('Twilio rejected the change (%s). Nothing was changed. Correct it and review it again.'
                                % rejection(exc)) from None
            self._save(dict(review_values(self, 'review', False, False), state='uncertain'))
            return reload_form()
        if op in ('assign', 'clear'):
            self._save(dict(review_values(self, 'review', False, False), current_default=receipt['default'],
                            operation='save', change_note=False))
        elif op == 'delete':
            self._removed()
        else:
            self._remember(json.loads(receipt['result']))
        return reload_form()


class Settings(models.Model):
    _inherit = 'connect.settings'

    twilio_publish_voice_profiles = fields.Boolean('Allow Voice configuration changes', groups=ADMIN)
    twilio_client_configurations = fields.Boolean('Client Configurations beta access', groups=ADMIN)
    twilio_capture_profile_id = fields.Many2one(MODEL, 'Capture profile', groups=ADMIN, ondelete='restrict',
        help='Leave blank for explicit parameters. A named profile sends only its ID. '
             'The account default omits explicit recording options.')
    twilio_recording_trim = fields.Selection([('trim-silence', 'Trim silence'), ('do-not-trim', 'Keep silence')],
                                             'Trim surrounding silence', groups=ADMIN)
    twilio_batch_mode = fields.Selection([
        ('off', 'No Twilio processing'), ('manual', 'Allow manual Twilio jobs'),
        ('expect', 'Expect automatic Twilio processing')],
        'Batch transcription', default='off', groups=ADMIN)
    twilio_batch_s3 = fields.Boolean('Allow sending S3 audio to Twilio for transcription', groups=ADMIN)

    @api.constrains('twilio_capture_profile_id', 'twilio_require_redaction', 'twilio_batch_mode',
                    's3_recordings_enabled')
    def _check_capture_profile(self):
        for rec in self:
            profile = rec.twilio_capture_profile_id
            if profile:
                if profile.kind not in ('Recording', 'Account'):
                    raise ValidationError('Select a recording profile or a recording account default.')
                profile._compatible(profile.kind)
                profile._assert_policy()
            defaults = self.env[MODEL].sudo().search([
                ('account_sid', '=', rec.account_sid), ('kind', '=', 'Account'),
                ('region', '=', rec.twilio_region or 'us1'), ('state', 'in', ('ready', 'edited', 'uncertain'))])
            for item in defaults:
                item._assert_policy()

    def _twilio_capture_options(self):
        settings = self.sudo()
        profile = settings.get_param('twilio_capture_profile_id')
        if profile:
            if profile.kind not in ('Recording', 'Account'):
                raise ValidationError('Invalid capture profile.')
            profile._compatible(profile.kind)
            profile._assert_policy()
            return {'recording_configuration_id': profile.remote_id} if profile.kind == 'Recording' else {}
        options = settings._twilio_explicit_capture()
        if settings.get_param('twilio_recording_trim'):
            options['trim'] = settings.get_param('twilio_recording_trim')
        if settings.get_param('api_url'):
            options.update(recording_status_callback=callback_url(self.env, 'recordingstatus') + '&rp=ct,rt,5xx&rc=2',
                           recording_status_callback_method='POST')
        else:
            options.pop('recording_status_callback_event')
        return options
