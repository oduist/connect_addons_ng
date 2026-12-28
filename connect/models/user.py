from odoo.addons.connect import compat
import json
import logging
import re
from datetime import timedelta

from odoo import fields, models, api, release
from odoo.exceptions import ValidationError
if release.version_info[0] >= 19:
    from odoo.models import Constraint
from .settings import debug

logger = logging.getLogger(__name__)

# How long a click-to-call origin waits for its outgoing call to show up.
ORIGINATE_ORIGIN_TTL = timedelta(minutes=10)
# Numbers are compared on their trailing digits, so a missing country code or
# formatting on either side does not prevent the match.
ORIGINATE_MATCH_DIGITS = 9
# National numbers can be shorter than that (8 digits in Denmark or Norway).
# Anything below this length is an extension and must match exactly.
ORIGINATE_MIN_SUFFIX_DIGITS = 7


class User(models.Model):
    _name = 'connect.user'
    _rec_name = 'name'
    _description = 'Connect User'
    _order = 'name'

    name = fields.Char(compute='_get_name', store=True)
    user = fields.Many2one('res.users', string='Odoo User', required=True, domain=[('share', '=', False)])
    record_calls = fields.Boolean(default=True)
    originate_origin = fields.Char(
        readonly=True, copy=False,
        help='JSON of the record the last click-to-call was started from '
             '(model, id, number, time), until the outgoing call claims it.')
    voicemail_enabled = fields.Boolean()
    voicemail_prompt = fields.Text(
        default="Hello, this is {{user.name}}. I'm unable to take your call right now. Please leave a message after the tone.")
    missed_calls_notify = fields.Boolean(default=False, help='Notify user on missed calls.')
    greeting_message = fields.Char()
    language = fields.Selection(
        selection=lambda self: self._get_language_selection(),
        default='en-US', required=True, string='Language',
        help='TTS language the telephony provider uses to speak this '
             "user's greeting message and voicemail prompt.")
    voice = fields.Char(
        help='Provider-specific TTS voice name (e.g. "Woman" for Twilio, '
             '"Polly.Joanna" for Twilio/Telnyx). Leave empty to use the '
             'provider default voice.')
    summary_prompt = fields.Char()
    active = fields.Boolean(default=True)
    # Provider modules add their key via selection_add (e.g. 'twilio',
    # 'freeswitch', 'asterisk'). When several providers are installed the
    # user picks which one handles click-to-call; with a single provider
    # the dispatcher falls back to it automatically.
    originate_provider = fields.Selection(
        selection=[], string='Click-to-call Provider',
        help='Telephony module used to originate calls for this user. '
             'Leave empty when only one telephony module is installed.')
    # Messaging counterpart of originate_provider: provider modules that
    # implement connect.message.send() add their key via selection_add
    # (e.g. 'twilio', 'bird').
    message_provider = fields.Selection(
        selection=[], string='Messaging Provider',
        help='Messaging module used to send SMS/WhatsApp for this user. '
             'Leave empty when only one messaging module is installed.')

    if release.version_info[0] >= 19:
        _user_uniq = Constraint('UNIQUE("user")', 'This Odoo user account is already defined!')
    else:
        _sql_constraints = [
            ('user_uniq', 'UNIQUE("user")', 'This Odoo user account is already defined!'),
        ]

    @api.depends('user', 'user.name')
    def _get_name(self):
        for rec in self:
            rec.name = rec.user.name if rec.user else ''

    @api.model
    def _get_language_selection(self):
        """BCP-47 languages for the user's TTS prompts.

        Keep this list in sync with all provider callflows and core
        connect.user (ADR-031 and ADR-037).
        """
        return [
            ('ca-ES', 'Catalan (Spain)'),
            ('cs-CZ', 'Czech'),
            ('da-DK', 'Danish'),
            ('de-DE', 'German'),
            ('en-GB', 'English (UK)'),
            ('en-US', 'English (US)'),
            ('es-ES', 'Spanish (Spain)'),
            ('es-MX', 'Spanish (Mexico)'),
            ('fi-FI', 'Finnish'),
            ('fr-FR', 'French'),
            ('hu-HU', 'Hungarian'),
            ('is-IS', 'Icelandic'),
            ('it-IT', 'Italian'),
            ('nl-BE', 'Dutch (Belgium)'),
            ('nl-NL', 'Dutch (Netherlands)'),
            ('pl-PL', 'Polish'),
            ('pt-BR', 'Portuguese (Brazil)'),
            ('pt-PT', 'Portuguese (Portugal)'),
            ('ro-RO', 'Romanian'),
            ('ru-RU', 'Russian'),
            ('sk-SK', 'Slovak'),
            ('sv-SE', 'Swedish'),
            ('tr-TR', 'Turkish'),
            ('uk-UA', 'Ukrainian'),
            ('vi-VN', 'Vietnamese'),
            ('zh-CN', 'Chinese (Mandarin)'),
        ]

    @api.model
    def _pbx_number_fields(self):
        """Names of Char fields on connect.user holding a provider extension
        number. Provider modules append their field (e.g.
        'twilio_exten_number', 'freeswitch_exten_number',
        'asterisk_exten_number')."""
        return []

    def get_pbx_number(self):
        """First non-empty provider extension number of this user."""
        self.ensure_one()
        for field_name in self._pbx_number_fields():
            number = self[field_name]
            if number:
                return number
        return ''

    def manage_group(self, action='add'):
        attribute_name = 'user_ids' if release.version_info[0] >= 19 else 'users'
        # Adjusting res.groups membership is an internal side-effect of
        # connect.user CRUD (already gated by connect.group_admin on the
        # model ACL). Use sudo so a Connect admin who is not also an Odoo
        # system administrator can still create/remove connect.users.
        #
        # Iterate: write() calls this on whatever recordset it was given, so
        # editing two PBX users at once used to reach has_group() with a
        # multi-record self and raise "Expected singleton".
        for rec in self:
            if not rec.user:
                continue
            if (rec.user.has_group('base.group_system')
                    and rec.user.has_group('base.group_erp_manager')):
                group = self.env.ref('connect.group_admin').sudo()
            else:
                group = self.env.ref('connect.group_user').sudo()
            if action == 'add':
                group.write({attribute_name: [(4, rec.user.id)]})
            else:
                group.with_context(install_mode=True).write(
                    {attribute_name: [(3, rec.user.id)]})

    @api.model_create_multi
    def create(self, vals_list):
        recs = super().create(vals_list)
        for connect_user in recs:
            connect_user.manage_group()
        if recs and not self.env.context.get('no_clear_cache'):
            if release.version_info[0] >= 20:
                self.env.transaction.invalidate_ormcache()
            elif release.version_info[0] >= 17:
                self.env.registry.clear_cache()
            else:
                self.clear_caches()
        return recs

    def unlink(self):
        for rec in self:
            rec.manage_group('remove')
        res = super(User, self).unlink()
        if res and not self.env.context.get('no_clear_cache'):
            if release.version_info[0] >= 20:
                self.env.transaction.invalidate_ormcache()
            elif release.version_info[0] >= 17:
                self.env.registry.clear_cache()
            else:
                self.clear_caches()
        return res

    def write(self, vals):
        if 'user' in vals.keys():
            self.manage_group('remove')
        res = super().write(vals)
        self.manage_group()
        if res and not self.env.context.get('no_clear_cache'):
            if release.version_info[0] >= 20:
                self.env.transaction.invalidate_ormcache()
            elif release.version_info[0] >= 17:
                self.env.registry.clear_cache()
            else:
                self.clear_caches()
        return res

    @api.model
    def _directory_hidden_numbers(self):
        """Provider number field -> Connect user IDs withheld from the directory."""
        return {}

    @api.model
    def _directory_read(self, number_fields, query, *, limit, exact=False):
        hidden = self._directory_hidden_numbers()
        terms = [] if exact else [[('name', 'ilike', query)]]
        for field in number_fields:
            term = [(field, '=', query)] if exact else [(field, '=ilike', '%{}%'.format(query))]
            if hidden.get(field):
                # Filtering only the payload would still confirm a guessed number.
                term = ['&', ('id', 'not in', list(hidden[field]))] + term
            terms.append(term)
        domain = ['|'] * (len(terms) - 1) + [part for term in terms for part in term]
        # Withheld rows are dropped below, so they must not use up the limit.
        records = self.sudo().search_read(
            domain, ['id', 'name', 'user'] + number_fields, order='name asc',
            limit=None if hidden else limit)
        visible = []
        for row in records:
            restricted = False
            for field, ids in hidden.items():
                if row['id'] in ids:
                    row[field] = False
                    restricted = True
            if not restricted or any(row.get(field) for field in number_fields):
                visible.append(row)
        return visible[:limit]

    @api.model
    def get_user_by_exten_number(self, search_query):
        has_group = self.env.user.has_group
        if not any([has_group('connect.group_user'), has_group('connect.group_admin')]):
            raise ValidationError('Only Connect users can search other Connect users!')
        number_fields = self._pbx_number_fields()
        # An empty number would match every user without an extension.
        if not number_fields or not search_query:
            return False
        user = self._directory_read(number_fields, search_query, limit=1, exact=True)
        if not user:
            return False
        # Keep the historical key used by the transfer widget.
        user[0]['exten_number'] = next(
            (user[0][f] for f in number_fields if user[0].get(f)), '')
        # The colleague's contact. Every res.users has one, and it is the
        # record a caller actually wants when they ask to open the person on
        # the other end -- the user record is an account, the partner is the
        # person.
        record = self.sudo().browse(user[0]['id'])
        user[0]['partner_id'] = record.user.partner_id.id or False
        return user[0]

    @api.model
    def search_directory(self, search_query, limit=10):
        """Colleagues a Connect user may dial, by name or extension.

        The `rule_connect_user_own` record rule deliberately keeps a Connect
        user out of every other connect.user record, and rightly so: provider
        modules hang credentials off this model (connect_twilio adds
        `password`, `username` and `sid`). A softphone still has to let
        someone dial a colleague, so this runs sudo and hand-picks the only
        two things a directory needs -- who they are and what to dial.
        Nothing else leaves the model, and the record rule is untouched.

        Returns a list of {id, name, user_id, exten_number}; provider
        extension fields come from `_pbx_number_fields()`, so a database with
        several providers installed resolves whichever one the colleague has.
        """
        has_group = self.env.user.has_group
        if not any([has_group('connect.group_user'), has_group('connect.group_admin')]):
            raise ValidationError('Only Connect users can search other Connect users!')
        query = (search_query or '').strip()
        if not query:
            return []
        number_fields = self._pbx_number_fields()
        records = self._directory_read(number_fields, query, limit=limit)
        return [
            {
                'id': record['id'],
                'name': record['name'],
                'user_id': record['user'][0] if record['user'] else False,
                'exten_number': next(
                    (record[field_name] for field_name in number_fields
                     if record.get(field_name)), ''),
            }
            for record in records
        ]

    @api.model
    def get_user_by_uri(self, userinfo):
        """Lookup connect.user by SIP/client URI. No-op in core; overridden by provider modules."""
        return self.env['connect.user']

    def _set_originate_origin(self, payload):
        """Store (or clear) the pending click-to-call origin.

        Written with SQL on purpose: connect.user.write() clears the whole
        registry cache and runs provider sync hooks, which a click-to-call
        must not trigger.
        """
        self.ensure_one()
        self.env.cr.execute(
            "UPDATE connect_user SET originate_origin = %s WHERE id = %s",
            (json.dumps(payload) if payload else None, self.id),
        )
        compat.invalidate_recordset(self, ['originate_origin'])

    @api.model
    def _originate_digits(self, number):
        return re.sub(r'\D', '', number or '')[-ORIGINATE_MATCH_DIGITS:]

    @api.model
    def _same_originate_number(self, first, second):
        """Compare two _originate_digits() values, one of which may lack the
        country code."""
        if not first or not second:
            return False
        if first == second:
            return True
        short, long = sorted((first, second), key=len)
        return len(short) >= ORIGINATE_MIN_SUFFIX_DIGITS and long.endswith(short)

    def _pop_originate_origin(self, number):
        """Return {'model', 'res_id'} if the pending origin belongs to a call
        to ``number`` started recently, and clear it."""
        self.ensure_one()
        if not self.originate_origin:
            return None
        try:
            pending = json.loads(self.originate_origin)
            started = fields.Datetime.to_datetime(pending['at'])
        except (ValueError, KeyError, TypeError):
            self._set_originate_origin(None)
            return None
        if fields.Datetime.now() - started > ORIGINATE_ORIGIN_TTL:
            self._set_originate_origin(None)
            return None
        if not self._same_originate_number(
                self._originate_digits(number), pending.get('number')):
            return None
        self._set_originate_origin(None)
        return {'model': pending.get('model'), 'res_id': pending.get('res_id')}
