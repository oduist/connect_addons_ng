"""Follow up on the signed-in salesperson's sent quotations."""
from datetime import timedelta
import logging
import re
import secrets

from odoo import _
from odoo.addons.connect.compat import has_access
from odoo import api, fields, models, tools
from odoo.addons.connect_telnyx.models.ai_employee import ADMIN, DENIED, stamp
from odoo.addons.connect_telnyx.models.flow_graph import E164


_logger = logging.getLogger(__name__)
LIST = 'list_pending_quotations'
DETAIL = 'get_quotation_details'
CALL = 'call_quotation_customer'
SEND = 'send_quotation'
OPTIONS = {'employee_quotes', 'employee_quote_calls', 'employee_quote_email'}


class QuotationAssistant(models.Model):
    _inherit = 'connect.telnyx.ai_assistant'

    employee_quotes = fields.Boolean('List and read my sent quotations', groups=ADMIN, copy=False)
    employee_quote_calls = fields.Boolean('Call quotation customers', groups=ADMIN, copy=False)
    employee_quote_email = fields.Boolean('Resend quotations by email', groups=ADMIN, copy=False)

    @api.model
    def _telnyx_remote_fields(self):
        return super()._telnyx_remote_fields() | OPTIONS

    def _employee_tools(self):
        result = super()._employee_tools()
        if not self.employee_quotes:
            return result
        selection = {'selection': {'type': 'string', 'description': 'Selection from the most recent list.'},
                     'position': {'type': 'integer', 'description': 'One-based position in that list.'}}
        result.extend([
            self._webhook_tool(LIST, 'List my valid sent quotations, oldest by quotation date first. '
                               'Sent status does not establish whether the buyer replied.', {
                                   'minimum_days': {'type': 'integer', 'minimum': 0, 'maximum': 3650,
                                                    'description': 'Use 0 unless an age in days was requested.'},
                                   'sort': {'type': 'string', 'enum': ['oldest', 'highest'],
                                            'description': 'Use oldest unless asked for highest total.'}},
                               ['minimum_days', 'sort']),
            self._webhook_tool(DETAIL, 'Read one quotation.', selection, list(selection)),
        ])
        if self.employee_quote_calls:
            result.append(self._webhook_tool(
                CALL, 'First omit confirmation. Read the customer back, wait for a new spoken yes, then '
                'repeat with the returned confirmation token to connect this call. Never read tokens aloud.',
                dict(selection, confirmation={'type': 'string'}), list(selection)))
        if self.employee_quote_email and self.employee_login == 'sms':
            result.append(self._webhook_tool(
                SEND, 'Preview the recipient first. After consent repeat with request_code true. '
                'Then repeat with the new SMS code as digits, omitting request_code.',
                dict(selection, request_code={'type': 'boolean'}, code={'type': 'string'}), list(selection)))
        return result

    def _employee_action(self, name, payload, env, employee, call, data):
        context = env.context  # Translate using the employee language.
        if name not in (LIST, DETAIL, CALL, SEND):
            return super()._employee_action(name, payload, env, employee, call, data)
        if not self.employee_quotes or not env.user.has_group('sales_team.group_sale_salesman'):
            _logger.info('Telnyx quotation access denied for call %s', call.id)
            return DENIED
        orders = env['sale.order']
        domain = [('user_id', '=', env.uid), ('company_id', '=', env.company.id), ('state', '=', 'sent'),
                  '|', ('validity_date', '=', False), ('validity_date', '>=', fields.Date.today())]
        if name == LIST:
            # Older tools may omit optional filters or send empty placeholders.
            days = payload.get('minimum_days')
            sort = payload.get('sort')
            if days in (None, ''):
                days = 0
            elif isinstance(days, str) and re.fullmatch('[0-9]{1,4}', days):
                days = int(days)
            if sort in (None, ''):
                sort = 'oldest'
            unknown = set(payload) - {'minimum_days', 'sort'}
            if unknown or type(days) is not int or not 0 <= days <= 3650 or sort not in ('oldest', 'highest'):
                _logger.warning('Invalid Telnyx quotation filters for call %s (days=%s, sort=%s, extra=%s)',
                                call.id, type(days).__name__, type(sort).__name__, bool(unknown))
                return DENIED
            if days:
                domain.append(('date_order', '<=', fields.Datetime.now() - timedelta(days=days)))
            ordering = 'date_order, id' if sort == 'oldest' else 'amount_total desc, id'
            rows = orders.search(domain, order=ordering, limit=6)
            data.pop('pending', None)
            data.pop('challenge', None)
            data.update(selection=secrets.token_hex(6), orders=rows[:5].ids)
            return {'ok': True, 'status': 'listed', 'selection': data['selection'], 'more': len(rows) > 5,
                    'quotations': [self._quote_values(order, i) for i, order in enumerate(rows[:5], 1)]}

        index = payload.get('position')
        if isinstance(index, str) and re.fullmatch('[1-5]', index):
            index = int(index)
        if (not data.get('selection') or payload.get('selection') != data['selection']
                or type(index) is not int or not 1 <= index <= len(data['orders'])):
            return DENIED
        order = orders.search(domain + [('id', '=', data['orders'][index - 1])], limit=1)
        if not order:
            return DENIED
        values = self._quote_values(order, index)
        extra = set(payload) - {'position', 'selection'}
        if name == DETAIL and not extra:
            lines = order.order_line.filtered(lambda line: not line.display_type)
            return dict(values, ok=True, status='read', more_lines=len(lines) > 10, items=[
                {'product': line.product_id.display_name, 'quantity': line.product_uom_qty} for line in lines[:10]])
        if name == CALL and self.employee_quote_calls and employee.telnyx_external_transfer:
            target = order.partner_id.phone_sanitized
            if not E164.fullmatch(target or '') or extra - {'confirmation'}:
                return DENIED
            if payload.get('confirmation') in (None, ''):
                extra.discard('confirmation')
        elif name == SEND and self.employee_login == 'sms' and self.employee_quote_email and has_access(order, 'write'):
            target = tools.email_normalize(order.partner_id.email or '')
            # Empty optional arguments are placeholders, not a request to send.
            if payload.get('request_code') in (None, False, ''):
                extra.discard('request_code')
            if payload.get('code') in (None, ''):
                extra.discard('code')
            if not target or extra not in (set(), {'request_code'}, {'code'}):
                return DENIED
        else:
            return DENIED
        # The model can refer to an approved selection but cannot replace its destination.
        fingerprint = tools.hmac(self.env, 'connect.telnyx.quote.action', (
            name, data['binding'], data['selection'], order.id, order.partner_id.id, target,
            str(order.write_date), order.amount_total, order.currency_id.id,
            [(line.id, str(line.write_date)) for line in order.order_line]))
        pending = data.get('pending', {})
        if not extra:
            if (pending.get('fingerprint') != fingerprint or pending['until'] <= stamp()
                    or (data.get('challenge') and data['challenge']['until'] <= stamp())):
                data.pop('challenge', None)
                pending = data['pending'] = dict(fingerprint=fingerprint, token=secrets.token_hex(8), until=stamp(240))
            if name == CALL:
                return dict(values, ok=True, status='confirm_call', confirmation=pending['token'])
            return dict(values, ok=True, status='confirm_email', recipient=target)
        if pending.get('fingerprint') != fingerprint or pending['until'] <= stamp():
            return DENIED
        if name == CALL:
            if payload['confirmation'] != pending['token']:
                return DENIED
            data.pop('pending')
            result = call._employee_dial(employee, target, data)
            if data.get('closed'):
                data['dial_order'] = order.id
                call._employee_log(employee, 'Dial · ' + order.name)
            return result
        if 'request_code' in extra:
            if payload['request_code'] is not True or data.get('challenge'):
                return DENIED
            result = call._employee_sms(employee, self, data, fingerprint)
            if result.get('ok'):
                # The employee just approved this exact recipient and order.
                pending['until'] = data['challenge']['until']
            return result
        if not call._employee_verify(employee, data, payload['code'], fingerprint):
            return DENIED
        data.pop('pending')
        # Queue and consume in one transaction. Explicitly replace all template recipients.
        template = env.ref('sale.email_template_edi_sale')
        template.send_mail(order.id, force_send=False, raise_exception=True, email_values={
            'email_to': target, 'email_cc': False, 'recipient_ids': [(5, 0, 0)],
        })
        order.with_context(mail_notify_force_send=False).message_post(
            body=_('Quotation queued by the employee voice assistant for %s.', target),
            subtype_xmlid='mail.mt_note')
        call._employee_log(employee, 'Queued · ' + order.name)
        return {'ok': True, 'status': 'queued'}

    def _quote_values(self, order, position):
        return {'position': position, 'reference': order.name, 'customer': order.partner_id.display_name,
                'date': fields.Date.to_string(fields.Datetime.context_timestamp(order, order.date_order)),
                'valid_until': fields.Date.to_string(order.validity_date),
                'total': order.amount_total, 'currency': order.currency_id.name, 'salesperson': order.user_id.name}


class EmployeeCall(models.Model):
    _inherit = 'connect.call'

    telnyx_dial_quotation_id = fields.Many2one(
        'sale.order', string='Dialled quotation', compute='_compute_dial_quotation', groups=ADMIN)

    def _employee_receipt(self, data):
        receipt = super()._employee_receipt(data)
        if data.get('dial_order'):
            receipt['dial_order'] = data['dial_order']
        return receipt

    @api.depends('telnyx_employee_session')
    @api.depends_context('uid', 'company')
    def _compute_dial_quotation(self):
        for call in self:
            order_id = (call.sudo().telnyx_employee_session or {}).get('dial_order')
            order = self.env['sale.order'].browse(order_id).exists() if order_id else False
            call.telnyx_dial_quotation_id = order if order and has_access(order, 'read') else False
