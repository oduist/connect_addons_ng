import logging

from psycopg2.extensions import TransactionRollbackError

from odoo import _, api, fields, models
from odoo.exceptions import ValidationError

from odoo.addons.connect.compat import check_access
from odoo.addons.connect.models.res_partner import strip_number
from odoo.addons.connect.models.settings import debug, MAX_EXTEN_LEN

from .crm_lead import is_withheld_caller

logger = logging.getLogger(__name__)


class CrmCall(models.Model):
    _inherit = 'connect.call'

    lead = fields.Many2one('crm.lead', ondelete='set null', tracking=True)
    # Later call events must not restore a link that somebody removed.
    lead_unlinked = fields.Boolean(copy=False, readonly=True)
    source = fields.Many2one('utm.source', ondelete='set null', tracking=True)
    ref = fields.Reference(selection_add=[('crm.lead', 'Lead')])

    @api.constrains('lead', 'routing_company_id')
    def _check_lead_company(self):
        for call in self:
            call._check_routed_document(call.lead)

    @api.depends('lead')
    def _get_ref(self):
        for rec in self:
            if rec.lead:
                rec.ref = 'crm.lead,{}'.format(rec.lead.id)
            else:
                super(CrmCall, rec)._get_ref()

    @api.model_create_multi
    def create(self, vals_list):
        calls = super().create(vals_list)
        # The lead can also come from a context default.
        calls._check_lead_access(calls.sudo().lead)
        return calls

    def write(self, vals):
        if 'lead' in vals:
            lead = self.env['crm.lead'].browse(vals['lead'] or [])
            if any(call.lead != lead for call in self.sudo()):
                self._check_lead_access(lead)
            vals = dict(vals, lead_unlinked=not vals['lead'])
        return super().write(vals)

    def _check_lead_access(self, leads):
        # Not a constraint: Odoo 19 runs constraints as superuser. Call events
        # also run as superuser, and their lookup already scopes the lead.
        if leads and not self.env.su:
            check_access(leads.with_env(self.env), 'read')

    def _mail_track(self, tracked_fields, initial_values):
        # Odoo names the old lead with the rights of the user who removed it.
        # A Connect user may unlink a lead they cannot read.
        if initial_values.get('lead'):
            initial_values = dict(initial_values, lead=initial_values['lead'].sudo())
        return super()._mail_track(tracked_fields, initial_values)

    def _match_call_records(self):
        super()._match_call_records()
        try:
            # A failed query must not abort the transaction that logs the call.
            with self.env.cr.savepoint():
                self._match_crm_records()
        except TransactionRollbackError:
            raise
        except Exception:
            logger.exception('CRM call matching error:')

    def _match_crm_records(self):
        self.ensure_one()
        if self.direction == 'incoming' and not self.source:
            self.source = self.env['utm.source'].sudo()._get_source_by_number(self.called)
        if self.lead or self.lead_unlinked:
            return
        lead = self._get_origin_lead()
        number = self._get_contact_number()
        if number and not lead:
            lead = self._routed_business_model('crm.lead').get_lead_by_number(number)
        if lead:
            debug(self, 'Call {} assign <{}> "{}"'.format(self.id, lead.id, lead.name))
            self.lead = lead

    def _get_origin_lead(self):
        """Return the lead a click-to-call started from, if this call may use it."""
        self.ensure_one()
        leads = self.env['crm.lead']
        origin = self._get_origin_record()
        if not origin or origin._name != 'crm.lead':
            return leads
        try:
            self._check_routed_document(origin)
        except ValidationError:
            return leads
        return origin

    def _get_lead_phone_field(self, number):
        """Choose the lead field that stores the number of this call.

        Odoo copies a lead's phone to its contact. A number that differs from
        the contact's main phone goes to mobile, which has no such effect.
        """
        self.ensure_one()
        if is_withheld_caller(number):
            return False
        # sudo: compare numbers even when the user cannot open the contact.
        partner = self.partner.sudo()
        if not partner:
            return 'phone'
        if partner.phone and partner._normalize_phone(partner.phone) == partner._normalize_phone(number):
            return False
        return 'mobile'

    def register_call(self, channel, params):
        try:
            with self.env.cr.savepoint():
                channel.call.sudo()._auto_create_lead()
        except TransactionRollbackError:
            # Entering the savepoint flushes pending call updates. A
            # conflict there requires a fresh transaction from Odoo.
            raise
        except Exception:
            logger.exception('Auto create lead error (handled):')
        return super().register_call(channel, params)

    def _auto_create_lead(self):
        self.ensure_one()
        if self.lead:
            debug(self, '{} lead already set: {}'.format(self.id, self.lead))
            return False
        if self.lead_unlinked:
            debug(self, '{} lead was unlinked by a user'.format(self.id))
            return False
        if not self.direction:
            debug(self, 'Call direction undefined for: {}'.format(self.id))
            return False
        Settings = self.env['connect.settings']
        auto_create_leads_for_in_calls = Settings.get_param('auto_create_leads_for_in_calls')
        auto_create_leads_for_in_answered_calls = Settings.get_param('auto_create_leads_for_in_answered_calls')
        auto_create_leads_for_in_missed_calls = Settings.get_param('auto_create_leads_for_in_missed_calls')
        auto_create_leads_for_in_unknown_callers = Settings.get_param('auto_create_leads_for_in_unknown_callers')
        auto_create_leads_for_out_calls = Settings.get_param('auto_create_leads_for_out_calls')
        auto_create_leads_for_out_answered_calls = Settings.get_param('auto_create_leads_for_out_answered_calls')
        auto_create_leads_for_out_missed_calls = Settings.get_param('auto_create_leads_for_out_missed_calls')
        default_sales_person = Settings.get_param('auto_create_leads_sales_person')
        lead_type = Settings.get_param('auto_create_leads_type')
        data = {}
        if self.direction == 'incoming':
            if not auto_create_leads_for_in_calls:
                debug(self, 'Autocreate not enabled for incoming calls')
                return False
            elif self.status == 'completed' and auto_create_leads_for_in_answered_calls:
                debug(self, 'Creating a lead for answered incoming call.')
            elif self.status != 'completed' and auto_create_leads_for_in_missed_calls:
                debug(self, 'Creating a lead for missed incoming call.')
            elif not self.partner and auto_create_leads_for_in_unknown_callers:
                debug(self, 'Creating a lead for unknown incoming call.')
            else:
                debug(self, 'No CRM call auto create rule matched for {}'.format(self.id))
                return False
            # The PBX user may belong to someone else by now, so the account
            # recorded on the call goes first.
            user_id = (self.answered_user.id or self.answered_pbx_user.user.id
                       or self.called_pbx_users[:1].user.id or default_sales_person.id)
            data = {
                'name': self.partner.name or self.caller or _('Unknown number'),
                'type': lead_type,
                'user_id': user_id,
                'partner_id': self.partner.id,
                'source_id': self.source.id,
            }
        elif self.direction == 'outgoing':
            if not auto_create_leads_for_out_calls:
                debug(self, 'Autocreate not enabled for outgoing calls')
                return False
            if self.called_pbx_users:
                debug(self, 'Autocreate skip "out" call to local users')
                return False
            if not self.partner and len(strip_number(self.called or '')) <= MAX_EXTEN_LEN:
                debug(self, 'Autocreate skip "out" call to an extension or service code')
                return False
            if self.status == 'completed' and auto_create_leads_for_out_answered_calls:
                debug(self, 'Creating a lead for answered outgoing call.')
            elif self.status != 'completed' and auto_create_leads_for_out_missed_calls:
                debug(self, 'Creating a lead for missed outgoing call.')
            else:
                debug(self, 'No outgoing rule matched for {}'.format(self.id))
                return False
            user_id = self.caller_user.id or default_sales_person.id
            data = {
                'name': self.partner.name or self.called,
                'type': lead_type,
                'user_id': user_id,
                'partner_id': self.partner.id,
                'source_id': self.source.id,
            }
        if data:
            number = self._get_contact_number()
            phone_field = number and self._get_lead_phone_field(number)
            if phone_field:
                data[phone_field] = number
            leads = self._routed_business_model('crm.lead')
            if self.sudo().routing_company_id:
                data.update(company_id=leads.env.company.id, user_id=self._routed_assignee(data['user_id']))
            debug(self, 'Lead create data: {}'.format(data))
            lead = leads.create(data)
            debug(self, 'Set lead {} for call {}'.format(lead.id, self.id))
            self.lead = lead
            return True

    def create_lead_button(self):
        self.ensure_one()
        number = self._get_contact_number()
        leads = self._routed_business_model('crm.lead')
        if number and not self.lead and not self.lead_unlinked:
            lead = leads.get_lead_by_number(number)
            if lead:
                self.lead = lead
        context = {}
        if not self.lead:
            # Only a new lead links back. On an existing lead the call ID and
            # defaults would reach contacts and leads created from its form.
            context.update(
                connect_call_id=self.id, connect_lead_call_id=self.id, default_partner_id=self.partner.id)
            phone_field = number and self._get_lead_phone_field(number)
            if phone_field:
                context['default_%s' % phone_field] = number
            if self.source:
                # The form submits an empty source, so create() cannot fill it in.
                context['default_source_id'] = self.source.id
            if self.sudo().routing_company_id:
                context.update(default_company_id=leads.env.company.id, allowed_company_ids=leads.env.companies.ids)
        return {
            'type': 'ir.actions.act_window',
            'res_model': 'crm.lead',
            'res_id': self.lead.id,
            'name': self.lead.name if self.lead else 'New Lead',
            'view_mode': 'form',
            'target': 'current',
            'context': context,
        }

    def unlink_crm_lead(self):
        self.ensure_one()
        self.lead = False

    def get_widget_fields(self):
        fields = super().get_widget_fields()
        fields.append('lead')
        return fields

    def _get_registration_targets(self):
        targets = super()._get_registration_targets()
        record = self.lead
        if record:
            # Posting runs as superuser. Resolving the contact must not fail
            # for a user who cannot read the linked lead.
            targets.append(record.sudo())
        return targets
