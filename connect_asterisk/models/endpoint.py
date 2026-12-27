# -*- coding: utf-8 -*-
import re

from odoo import api, fields, models
from odoo.exceptions import AccessError, ValidationError
from odoo.addons.connect.compat import invalidate_read_access

from .passphrase import generate_passphrase

# When click-to-call originates a call, Asterisk first dials the user's own
# phone (the first leg) and only after answer dials the destination. The
# first leg can be auto-answered with a SIP header; different phone models
# expect different headers.
AUTO_ANSWER_HEADERS = [
    ('Alert-Info:answer-after=0', 'Alert-Info:answer-after=0'),
    ('Alert-Info: Info=Alert-Autoanswer', 'Alert-Info: Info=Alert-Autoanswer'),
    ('Alert-Info: Info=Auto Answer', 'Alert-Info: Info=Auto Answer'),
    ('Alert-Info: ;info=alert-autoanswer', 'Alert-Info: ;info=alert-autoanswer'),
    ('Alert-Info: <sip:>;info=alert-autoanswer', 'Alert-Info: <sip:>;info=alert-autoanswer'),
    ('Alert-Info: Ring Answer', 'Alert-Info: Ring Answer'),
    ('Answer-Mode: Auto', 'Answer-Mode: Auto'),
    # The stored key keeps its original spelling. The header is sent as Call-Info.
    ('Call Info: Answer-After=0', 'Call-Info: Answer-After=0'),
    ('Call-Info: Auto Answer', 'Call-Info: Auto Answer'),
    ('Call-Info: <sip:>;answer-after=0', 'Call-Info: <sip:>;answer-after=0'),
    ('P-Auto-Answer: normal', 'P-Auto-Answer: normal'),
]

SIP_TRANSPORT_SELECTION = [
    ('udp', 'UDP'),
    ('tcp', 'TCP'),
    ('tls', 'TLS'),
    ('webrtc', 'WebRTC'),
]


class ConnectEndpoint(models.Model):
    _name = 'connect.asterisk.endpoint'
    _description = 'Asterisk Endpoint'

    name = fields.Char(string='Name', required=True)
    connect_user_id = fields.Many2one('connect.user', string='Connect User', ondelete='cascade')
    active = fields.Boolean(default=True)
    owner_changed_at = fields.Datetime(readonly=True, copy=False, groups='connect.group_admin')
    # Asterisk numbering lives in the customer's dialplan; Odoo only mirrors
    # a plain string per endpoint (used as caller-id fallback for originate).
    exten_number = fields.Char(string='Extension Number')
    asterisk_channel = fields.Char(
        string='Asterisk Channel',
        help='Asterisk dial string of this endpoint, e.g. PJSIP/101. '
             'Used to match AMI channel events to this endpoint and to '
             'originate click-to-call calls.')
    asterisk_sip_user = fields.Char(
        string='Asterisk SIP User',
        compute='_compute_asterisk_sip_user', store=True,
        help='SIP username derived from the Asterisk channel '
             '(PJSIP/101 → 101).')
    asterisk_sip_password = fields.Char(
        string='Asterisk SIP Password',
        readonly=True, copy=False,
        groups='connect.group_admin',
        help='SIP credential. Auto-generated as a typeable passphrase. '
             'Read-only and auto-managed — use the Regenerate button to '
             'issue a new one. Exposed to the owning user only through '
             'the web phone configuration.')
    asterisk_sip_transport = fields.Selection(
        selection=SIP_TRANSPORT_SELECTION,
        string='Asterisk SIP Transport',
        default='udp')
    asterisk_originate_enabled = fields.Boolean(
        string='Asterisk Originate', default=True,
        help='Dial this endpoint when click-to-call is used.')
    asterisk_originate_context = fields.Char(
        string='Asterisk Context',
        help='Dialplan context for click-to-call. Falls back to the '
             'Originate Context from Connect Settings → Asterisk.')
    asterisk_auto_answer_header = fields.Selection(
        selection=AUTO_ANSWER_HEADERS,
        string='Asterisk Auto-Answer Header',
        help='SIP header sent to auto-answer the phone during '
             'click-to-call originate.')

    @api.depends('asterisk_channel')
    def _compute_asterisk_sip_user(self):
        for rec in self:
            if rec.asterisk_channel and '/' in rec.asterisk_channel:
                rec.asterisk_sip_user = rec.asterisk_channel.split('/')[1]
            else:
                rec.asterisk_sip_user = rec.asterisk_channel or False

    @api.constrains('asterisk_channel')
    def _check_asterisk_channel(self):
        for rec in self:
            if not rec.asterisk_channel:
                continue
            if ' ' in rec.asterisk_channel:
                raise ValidationError('Spaces are not allowed in the channel!')
            if not re.fullmatch(r'[A-Za-z0-9]+/[^/\s\[\]]+', rec.asterisk_channel):
                raise ValidationError(
                    'Bad channel format. Example: PJSIP/101.')
            duplicate = self.sudo().with_context(active_test=False).search([
                ('asterisk_channel', '=', rec.asterisk_channel),
                ('id', '!=', rec.id),
            ], limit=1)
            if duplicate:
                raise ValidationError(
                    'Channel {} is already defined on endpoint {}!'.format(
                        rec.asterisk_channel, duplicate.name))

    @api.onchange('asterisk_sip_transport')
    def _onchange_asterisk_sip_transport(self):
        if (not self.asterisk_auto_answer_header
                and self.asterisk_sip_transport == 'webrtc'):
            self.asterisk_auto_answer_header = 'Answer-Mode: Auto'

    def action_regenerate_asterisk_sip_password(self):
        """Issue a fresh auto-generated passphrase for the SIP credential."""
        for record in self:
            record.asterisk_sip_password = generate_passphrase()
        return True

    def write(self, vals):
        if (not self.env.su and not self.env.user.has_group('connect.group_admin')
                and self.env['connect.settings'].sudo().get_param('asterisk_managed')
                and set(vals) - {'name', 'asterisk_originate_enabled'}):
            raise ValidationError('Only administrators can change managed device settings.')
        if ('connect_user_id' in vals and not self.env.su
                and not self.env.user.has_group('connect.group_admin')
                and any(e.connect_user_id.id != vals['connect_user_id'] for e in self)):
            # Another employee's calls would ring and be logged on this phone.
            raise AccessError('Only administrators can reassign a phone.')
        moved = self.browse()
        if ('connect_user_id' in vals
                and self.env['connect.settings'].sudo().get_param('asterisk_managed')):
            moved = self.filtered(lambda e: e.connect_user_id.id != vals['connect_user_id'])
        result = super().write(vals)
        if 'connect_user_id' in vals:
            invalidate_read_access(self.env, self._name)
        moved._change_owner()
        if vals.get('asterisk_channel'):
            # A phone created without a channel has no SIP credential yet.
            for endpoint in self.sudo().filtered(lambda e: not e.asterisk_sip_password):
                super(ConnectEndpoint, endpoint).write({'asterisk_sip_password': generate_passphrase()})
        return result

    def _change_owner(self):
        for endpoint in self.sudo():
            super(ConnectEndpoint, endpoint).write({
                'asterisk_sip_password': generate_passphrase(),
                'owner_changed_at': fields.Datetime.now(),
            })

    @api.model
    def _applied_phone_plan(self, *, event_time=None, revision=None):
        settings = self.env['connect.settings'].sudo()
        if not settings.get_param('asterisk_managed'):
            return None
        revisions = self.env['connect.asterisk.revision'].sudo()
        if revision is not None:
            # Events and status reports travel independently. Use the plan in
            # force at AMI intake even before its acknowledgement reaches Odoo.
            if type(revision) is not int or not 0 < revision <= 2147483647:
                return {}
            rev = revisions.browse(revision).exists()
            return (rev.phone_plan or {}) if rev else {}
        applied = settings.get_param('asterisk_pbx_applied')
        rev = revisions.browse(applied).exists() if applied else None
        plan = (rev.phone_plan or {}) if rev else {}
        target = settings.get_param('asterisk_pbx_revision_id')
        if plan and target and target.id > applied:
            # Older agents cannot identify an intermediate publication.
            # Only bindings shared by all possible plans are unambiguous.
            for pending in revisions.search([('id', '>', applied), ('id', '<=', target.id)]):
                proposed = pending.phone_plan or {}
                plan = {login: item for login, item in plan.items() if login in proposed
                        and all(proposed[login].get(k) == item.get(k) for k in ('owner', 'number'))}
        if type(event_time) in (float, int):
            # An outbox can drain after a new revision has already taken effect.
            return {login: item for login, item in plan.items() if item.get('since', 0) <= event_time}
        return plan

    def _owned_phones(self, plan, *, at=None):
        if plan is None:
            return self
        return self.filtered(lambda e: (
            e.active and e.connect_user_id.active and e.connect_user_id.user.active
            and plan.get(e.asterisk_sip_user, {}).get('owner') == e.connect_user_id.user.id
            and not (at and e.owner_changed_at and at <= e.owner_changed_at)))

    @api.model
    def _managed_destination(self, plan, number):
        # A dialed extension can equal an unrelated device's numeric SIP login.
        owners = {item['owner'] for item in plan.values()
                  if item.get('number') == number and item.get('owner')}
        if len(owners) != 1:
            return False
        return self.env['connect.user'].sudo().search([
            ('user', '=', owners.pop()), ('user.active', '=', True),
        ], limit=1).id

    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            if vals.get('asterisk_channel') and not vals.get(
                    'asterisk_sip_password'):
                vals['asterisk_sip_password'] = generate_passphrase()
        return super().create(vals_list)

    @api.model
    def get_endpoint_by_channel(self, channel_name):
        """Match an AMI channel (e.g. PJSIP/101-0000af) to an endpoint.

        Strips the Asterisk channel instance suffix and searches by the
        configured dial string.
        """
        if not channel_name:
            return self.browse()
        if '-' in channel_name:
            channel_name = '-'.join(channel_name.split('-')[:-1])
        return self.sudo().search(
            [('asterisk_channel', '=', channel_name)], limit=1)

    def _get_originate_variables(self):
        """Channel variables for the AMI Originate action of this endpoint."""
        self.ensure_one()
        variables = []
        exten = self.connect_user_id.asterisk_exten_number or self.exten_number
        if exten:
            variables.extend([
                '__REALCALLERIDNUM={}'.format(exten),
                '__CALLERIDNUMINTERNAL={}'.format(exten),
            ])
        if self.connect_user_id:
            variables.extend(
                self.connect_user_id._get_asterisk_originate_vars())
        header = self.asterisk_auto_answer_header
        if header:
            pos = header.find(':')
            param = header[:pos].strip().replace(' ', '-')
            value = header[pos + 1:].strip()
            if 'PJSIP' in (self.asterisk_channel or '').upper():
                variables.append(
                    'PJSIP_HEADER(add,{})={}'.format(param, value))
            else:
                variables.append('SIPADDHEADER={}: {}'.format(param, value))
        return variables
