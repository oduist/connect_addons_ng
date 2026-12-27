"""Administrator-selected live call processing. No operator-provided endpoints."""

import json
import re
from urllib.parse import urlsplit

from odoo import api, fields, models, release
from odoo.exceptions import AccessError, ValidationError

from .catalog import ADMIN
from .twilio_api import account_sid, require_admin, require_us1, validate_origin, valid_sid

PROFILE = 'connect.twilio.voice.profile'
SESSION = 'connect.twilio.voice.session'
KINDS = [('caption', 'Live captions'), ('stream', 'One-way Media Stream'), ('siprec', 'SIPREC')]
TRACKS = [('both_tracks', 'Both directions'), ('inbound_track', 'Into Twilio'), ('outbound_track', 'From Twilio')]
UNIQUE = 'UNIQUE(selection_key)'
DUPLICATE = 'Disable the current live profile for this account and company first.'


def media_url(value):
    """Treat the configured receiver as a media destination, never as an HTTP URL."""
    if not value or not value.startswith('wss://') or len(value) > 1024:
        raise ValidationError('Use a public wss:// address for your existing media receiver.')
    validate_origin('https://' + value[6:])
    if urlsplit(value).port not in (443, None):
        raise ValidationError('Use port 443 for the media receiver.')
    return value


def unique_object(items):
    result = dict(items)
    if len(result) != len(items):
        raise ValueError()
    return result


def parameters(raw):
    try:
        if not raw:
            return {}
        if len(raw) > 64000:
            raise ValueError()
        data = json.loads(raw, object_pairs_hook=unique_object)
        if not isinstance(data, dict) or len(data) > 99:
            raise ValueError()
        for key, value in data.items():
            if (not re.fullmatch(r'[A-Za-z][A-Za-z0-9_.-]{0,98}', key) or not isinstance(value, str)
                    or not value or not value.isprintable() or len(key) + len(value) >= 500):
                raise ValueError()
        return data
    except (TypeError, ValueError, RecursionError):
        raise ValidationError('Use a JSON object with up to 99 unique names and non-empty text values. '
                              'Each name and value combined must be shorter than 500 characters.') from None


class VoiceProfile(models.Model):
    _name = PROFILE
    _description = 'Twilio live voice profile'
    _order = 'enabled desc, name, id'

    name = fields.Char(required=True)
    enabled = fields.Boolean('Enable for this company', copy=False)
    company_id = fields.Many2one('res.company', required=True, default=lambda self: self.env.company,
                                 ondelete='restrict', index=True)
    account_sid = fields.Char('Account SID', required=True, readonly=True, copy=False)
    selection_key = fields.Char(compute='_compute_key', store=True, copy=False)
    operator_ids = fields.Many2many('res.users', 'connect_twilio_live_profile_operators', 'profile_id', 'user_id',
                                    string='Authorized agents', domain=[('share', '=', False)], copy=False)
    approval = fields.Char('Audio and cost approval reference', copy=False)
    kind = fields.Selection(KINDS, required=True, default='caption')
    track = fields.Selection(TRACKS, required=True, default='both_tracks')
    language = fields.Char('Recognition language', default='en-US')
    engine = fields.Selection([('auto', 'Twilio automatic'), ('google', 'Google'), ('deepgram', 'Deepgram')],
                              default='auto')
    speech_model = fields.Char('Speech model')
    hints = fields.Char('Phrase hints')
    partial = fields.Boolean('Show interim results', default=True)
    punctuation = fields.Boolean('Automatic punctuation', default=True)
    profanity_filter = fields.Boolean('Filter profanity', default=True)
    receiver = fields.Char('Secure media receiver', copy=False)
    connector = fields.Char('Installed connector name', copy=False)
    parameters_json = fields.Text('Custom parameters', copy=False)

    if release.version_info[0] >= 19:
        _selection = models.Constraint(UNIQUE, DUPLICATE)
    else:
        _sql_constraints = [('selection', UNIQUE, DUPLICATE)]

    @api.depends('account_sid', 'company_id', 'enabled')
    def _compute_key(self):
        for profile in self:
            profile.selection_key = '%s.%s' % (profile.account_sid, profile.company_id.id) if profile.enabled else False

    @api.model_create_multi
    def create(self, vals_list):
        require_admin(self, 'create')
        require_us1(self.env, 'Live Voice')
        account = account_sid(self.env)
        if any('selection_key' in values for values in vals_list):
            raise AccessError('The active profile is selected by account and company.')
        if not valid_sid(account, 'AC'):
            raise ValidationError('Set a valid account SID in Twilio settings.')
        return super().create([dict(vals, account_sid=account) for vals in vals_list])

    def write(self, vals):
        require_admin(self)
        if set(vals).intersection({'account_sid', 'selection_key'}):
            raise AccessError('Create a separate profile for another account.')
        if any(self.mapped('enabled')) and (set(vals) != {'enabled'} or vals['enabled']):
            raise ValidationError('Disable the live profile before changing its destination or access.')
        return super().write(vals)

    @api.constrains('enabled', 'account_sid', 'company_id', 'approval', 'operator_ids', 'kind', 'track',
                    'language', 'engine', 'speech_model', 'hints', 'connector', 'receiver', 'parameters_json')
    def _check_profile(self):
        for profile in self:
            if profile.company_id not in self.env.companies:
                raise AccessError('Switch to the company that owns the live profile.')
            if profile.enabled:
                require_us1(self.env, 'Live Voice')
                if profile.account_sid != account_sid(self.env) or not (profile.approval or '').strip():
                    raise ValidationError('Check the account and document the audio and cost review before enabling.')
                if any(user.share or profile.company_id not in user.company_ids for user in profile.operator_ids):
                    raise ValidationError('Select internal users of the company that owns the profile.')
            if profile.kind == 'caption':
                if (not re.fullmatch(r'(?:[a-z]{2,3}(?:-[a-zA-Z0-9]{2,8})*|multi)', profile.language or '')
                        or not profile.engine or profile.language == 'multi' and profile.engine == 'google'
                        or profile.speech_model and not re.fullmatch(r'[\w.:-]{1,100}', profile.speech_model)
                        or profile.hints and (len(profile.hints) > 1000 or not profile.hints.isprintable())):
                    raise ValidationError('Check the recognition language, provider, model and phrase hints.')
            elif profile.kind == 'stream':
                media_url(profile.receiver)
            elif not re.fullmatch(r'[a-zA-Z0-9_.-]{1,128}', profile.connector or ''):
                raise ValidationError('Enter the installed SIPREC connector name.')
            if profile.kind != 'caption':
                parameters(profile.parameters_json)

    def _options(self):
        self.ensure_one()
        opts = {'track': self.track}
        if self.kind == 'caption':
            opts.update(language_code=self.language, transcription_engine=self.engine, partial_results=self.partial,
                        enable_automatic_punctuation=self.punctuation, profanity_filter=self.profanity_filter,
                        enable_provider_data=False, inbound_track_label='inbound', outbound_track_label='outbound')
            if self.hints:
                opts['hints'] = self.hints
            if self.speech_model:
                opts['speech_model'] = self.speech_model
        else:
            if self.kind == 'stream':
                opts['url'] = media_url(self.receiver)
            else:
                opts['connector_name'] = self.connector
            for index, (name, value) in enumerate(parameters(self.parameters_json).items(), 1):
                opts['parameter%d_name' % index] = name
                opts['parameter%d_value' % index] = value
        return opts


class Settings(models.Model):
    _inherit = 'connect.settings'

    twilio_live_enabled = fields.Boolean('Allow live voice processing', groups=ADMIN, copy=False)

    def write(self, vals):
        if any(key in vals and any(row[key] != vals[key] for row in self) for key in ('account_sid', 'twilio_region')):
            vals = dict(vals, twilio_live_enabled=False)
        return super().write(vals)
