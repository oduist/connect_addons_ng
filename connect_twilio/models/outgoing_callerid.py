# -*- coding: utf-8 -*-
import logging
import re
from odoo import fields, models, api, release
if release.version_info[0] >= 19:
    from odoo.models import Constraint
from odoo.exceptions import ValidationError
from .twilio_api import account_sid, callback_url, region, request, require_admin, require_us1, valid_sid, verified_callbacks

logger = logging.getLogger(__name__)


class OutgoingCallerID(models.Model):
    _name = 'connect.twilio.outgoing_callerid'
    _description = 'Twilio Outgoing CallerId'
    _order = 'number'
    _rec_names_search = ['number', 'friendly_name']

    name = fields.Char(compute='_get_name')
    friendly_name = fields.Char(required=True)
    number = fields.Char(required=True)
    callerid_type = fields.Selection(
        [('outgoing_callerid', 'CallerID'), ('number', 'DID Number')],
        required=True, default='outgoing_callerid')
    is_default = fields.Boolean(string='Default')
    callerid_users = fields.One2many(
        comodel_name='connect.user',
        inverse_name='twilio_outgoing_callerid', string='callerId Users')
    sid = fields.Char(readonly=True)
    twilio_account_sid = fields.Char(readonly=True, copy=False)
    status = fields.Char(readonly=True)
    validation_code = fields.Char(readonly=True)

    if release.version_info[0] >= 19:
        _number_uniq = Constraint('UNIQUE(number)', 'This number is already used!')
    else:
        _sql_constraints = [('number_uniq', 'UNIQUE(number)', 'This number is already used!')]

    def _get_name(self):
        for rec in self:
            rec.name = '{} "{}"'.format(rec.number, rec.friendly_name)

    @api.constrains('number')
    def _check_number(self):
        # Iterate: a constraint receives a (possibly multi-record)
        # recordset, so self.number would raise "Expected singleton" on a
        # batch create. The single regex also covers the +-prefix check.
        for rec in self:
            if rec.number and not re.match(r'^\+[0-9]+$', rec.number):
                raise ValidationError(
                    'Number must be in E.164 form: a + followed by digits only.')

    @api.constrains('is_default')
    def _reset_default(self):
        if self.env.context.get('skip_reset_default'):
            return
        # Only clear the other records when this one is BECOMING the
        # default.
        for rec in self:
            if rec.is_default:
                self.with_context(skip_reset_default=True).search(
                    [('id', '!=', rec.id)]).write({'is_default': False})

    @api.constrains('is_default')
    def _check_default(self):
        for rec in self:
            if rec.is_default:
                if rec.callerid_type == 'outgoing_callerid' and rec.status != 'validated':
                    raise ValidationError('Validate the number first!')

    def sync_outgoing_callerid(self, callerid_type):
        if callerid_type not in ('outgoing_callerid', 'number'):
            raise ValidationError('Unknown caller ID type.')
        scope = 'numbers' if callerid_type == 'number' else 'callerids'
        return self.env['connect.settings']._twilio_open_catalog(scope)

    @api.model
    def sync(self):
        return self.env['connect.settings']._twilio_open_catalog('callerids')

    @api.model
    def update_status(self, params):
        if not self.env.su and self.env.user != self.env.ref('connect.user_connect_webhook'):
            raise ValidationError('Only a Twilio callback can update caller ID validation.')
        account = account_sid(self.env)
        if params.get('AccountSid') != account or not params.get('Called'):
            return False
        self = self.sudo()
        number = self.search([('number', '=', params['Called']), ('twilio_account_sid', 'in', [False, account]),
                              ('callerid_type', '=', 'outgoing_callerid')])
        if not number:
            logger.warning('No local caller ID matches this Twilio validation')
            return False
        if params.get('VerificationStatus') == 'success':
            sid = params.get('OutgoingCallerIdSid')
            if not valid_sid(sid, 'PN') or number.sid and number.sid != sid:
                return False
            number.write({'status': 'validated', 'sid': sid, 'twilio_account_sid': account,
                          'validation_code': False})
        elif not number.sid:
            number.write({'status': 'validation failed', 'validation_code': False})
        self.env['connect.settings'].connect_reload_view(self._name)
        return True

    def validate(self):
        self.ensure_one()
        if self.env['connect.settings'].sudo().get_param('twilio_region') != 'us1':
            raise ValidationError('Outgoing CallerIds are supported in US1 region only!')
        if (self.sid or self.callerid_type != 'outgoing_callerid'
                or self.twilio_account_sid and self.twilio_account_sid != account_sid(self.env)):
            raise ValidationError('Select an unverified external caller ID from the active account.')
        require_admin(self)
        verified_callbacks(self.env)
        status_url = callback_url(self.env, 'outgoing_callerid')
        client = self.env['connect.settings'].get_client()
        result = request('caller ID validation', client.validation_requests.create,
                         status_callback=status_url, friendly_name=self.friendly_name, phone_number=self.number)
        if result.account_sid != account_sid(self.env) or result.phone_number != self.number:
            raise ValidationError('Twilio did not confirm the requested caller ID.')
        self.write({'status': 'not validated', 'validation_code': result.validation_code,
                    'twilio_account_sid': result.account_sid})
        return True

    @api.model
    def _active(self, preferred=None):
        account = self.env['connect.settings'].get_param('account_sid')
        if preferred:
            if region(self.env) != 'us1' and preferred.callerid_type == 'outgoing_callerid':
                return self.browse()
            if preferred.twilio_account_sid and preferred.twilio_account_sid != account:
                return self.browse()
            return preferred
        domain = [('is_default', '=', True), ('twilio_account_sid', 'in', [False, account])]
        if region(self.env) != 'us1':
            domain.append(('callerid_type', '!=', 'outgoing_callerid'))
        return self.search(domain, limit=1)

    def _remote(self):
        self.ensure_one()
        require_admin(self)
        require_us1(self.env, 'Verified caller IDs')
        account = account_sid(self.env)
        if (self.callerid_type != 'outgoing_callerid' or not valid_sid(self.sid, 'PN')
                or self.twilio_account_sid and self.twilio_account_sid != account):
            raise ValidationError('Select a verified caller ID from this account.')
        endpoint = self.env['connect.settings'].get_client().outgoing_caller_ids(self.sid)
        row = request('caller ID verification', endpoint.fetch)
        if row.account_sid != account or row.sid != self.sid or row.phone_number != self.number:
            raise ValidationError('Twilio returned an unexpected caller ID.')
        return endpoint

    def action_twilio_remove_caller(self):
        self.ensure_one()
        require_admin(self)
        if (self.is_default or self.sudo().with_context(active_test=False).callerid_users
                or not self.env['connect.settings'].get_param('twilio_allow_routing')):
            raise ValidationError('Enable routing changes and select an unused external caller ID.')
        endpoint = self._remote()
        if not request('caller ID removal', endpoint.delete):
            raise ValidationError('Check the caller ID in Twilio before retrying.')
        self.write({'sid': False, 'twilio_account_sid': False, 'status': 'not validated', 'validation_code': False})
        return True

    @api.model_create_multi
    def create(self, vals_list):
        if self.env.context.get('skip_validation'):
            return super().create(vals_list)
        for vals in vals_list:
            callerid_type = (vals.get('callerid_type') or self.env.context.get('default_callerid_type')
                             or 'outgoing_callerid')
            if callerid_type == 'outgoing_callerid':
                vals['status'] = 'not validated'
        return super().create(vals_list)

    def write(self, vals):
        # Twilio verified the SID for this exact number. Another number would
        # keep the validated status and have every outgoing call rejected.
        if any(key in vals and rec.sid and rec[key] != vals[key]
               for rec in self for key in ('number', 'callerid_type')):
            raise ValidationError('Create a separate caller ID for another number or type.')
        return super().write(vals)

    @api.constrains('friendly_name')
    def _change_number_friendly_name(self):
        if self.env.context.get('skip_twilio_sync'):
            return
        for rec in self:
            if rec.sid and rec.callerid_type == 'outgoing_callerid':
                if self.env["connect.settings"].get_param("twilio_auto_sync"):
                    request('caller ID name', rec._remote().update, friendly_name=rec.friendly_name)
            elif rec.sid and rec.callerid_type == 'number':
                number = self.env['connect.twilio.number'].search([
                    ('phone_number', '=', rec.number), ('sid', '=', rec.sid),
                    ('twilio_account_sid', 'in', [False, rec.twilio_account_sid])])
                number.friendly_name = rec.friendly_name
