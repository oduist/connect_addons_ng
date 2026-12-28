"""Company-scoped directory and customer context for the Telnyx web phone."""
from odoo.addons.connect import compat
import re
import unicodedata

import phonenumbers
from odoo import _ as translate
from odoo import api, fields, models
from odoo.exceptions import AccessError, UserError, ValidationError


_T9 = {letter: str(key) for key, letters in enumerate((
    'abcабвгґ', 'defдежзёє', 'ghiийклїі', 'jklмнопł', 'mnoрстуø', 'pqrsфхцч', 'tuvшщъы', 'wxyzьэюя'
), 2) for letter in letters}


def _t9(value):
    text = unicodedata.normalize('NFKD', (value or '').casefold())
    return ''.join(_T9.get(c, c if c in '0123456789' else '') for c in text)


def _digits(query):
    return re.sub(r'[\s().-]', '', query.strip())


def _match_name_or_number(query, number):
    domain = ['|', ('name', 'ilike', query), (number, 'ilike', _digits(query))]
    if re.fullmatch(r'[2-9]{2,}', _digits(query)):
        domain = ['|', ('telnyx_t9', 'ilike', _digits(query))] + domain
    return domain


class Contact(models.Model):
    _inherit = 'res.partner'

    telnyx_t9 = fields.Char(compute='_compute_telnyx_t9', store=True, index='trigram',
                            groups='connect.group_user,connect.group_admin')

    @api.depends('name')
    def _compute_telnyx_t9(self):
        for rec in self:
            rec.telnyx_t9 = _t9(rec.name)


class Directory(models.Model):
    _inherit = 'connect.user'

    telnyx_t9 = fields.Char(compute='_compute_telnyx_t9', store=True, index='trigram',
                            groups='connect.group_user,connect.group_admin')

    @api.depends('name')
    def _compute_telnyx_t9(self):
        for rec in self:
            rec.telnyx_t9 = _t9(rec.name)

    @api.model
    def _telnyx_operator(self):
        if self.env.user.has_group('connect.group_user') or self.env.user.has_group('connect.group_admin'):
            employee = self.search([('user', '=', self.env.uid)], limit=1)
            if employee and employee.user.active and not employee.user.share:
                return employee
        raise AccessError('You need a Connect phone to use the operator workspace.')

    @api.model
    def telnyx_countries(self):
        self._telnyx_operator()
        countries = self.env['res.country'].search([('phone_code', '>', 0)], order='name')
        return [{'code': row.code, 'prefix': row.phone_code, 'name': row.name}
                for row in countries if row.code in phonenumbers.SUPPORTED_REGIONS]

    @api.model
    def _dial_extension(self, digits, *, routes=None, strict=True):
        # Visibility must not turn a reserved extension into a PSTN call.
        # Resolve using the same precedence as the SIP domain, then restore ACLs.
        if routes is None and not self.env.su and digits.isdigit():
            route = self.sudo()._dial_extension(digits, strict=strict).with_env(self.env)
            if route and not compat.has_access(route, 'read'):
                raise ValidationError('Check the destination or enter an international number starting with +.')
            return route
        extensions = self.env['connect.telnyx.exten']
        exact = (extensions.search([('number', '=', digits)], limit=1) if routes is None
                 else routes.filtered(lambda line: line.number == digits))
        if exact or not re.fullmatch('[0-9]{1,18}', digits):
            return exact
        if routes is None:
            routes = extensions.search([])
        matches = routes.filtered(lambda line: line._matches_number(digits))
        if strict and len(matches) > 1:
            raise ValidationError('Several extensions match this number. Check the dial plan.')
        return matches

    @api.model
    def telnyx_mobile_dial_allowed(self, digits):
        self._telnyx_operator()
        return bool(isinstance(digits, str) and re.fullmatch(r'[0-9]{6,15}', digits)
                    and not self.sudo()._dial_extension(digits, strict=False))

    @api.model
    def telnyx_dial_destination(self, digits):
        self._telnyx_operator()
        if not isinstance(digits, str) or not re.fullmatch('[0-9]{9,18}', digits):
            raise ValidationError('Check the phone number.')
        if self._dial_extension(digits):
            return digits
        external = digits[2:] if digits.startswith('00') else digits
        if not re.fullmatch('[1-9][0-9]{0,14}', external):
            raise ValidationError('Check the international number.')
        return '+' + external

    @api.model
    def _telnyx_document_country(self, record, phone, phone_field=None):
        if not record or phone.strip().startswith('+'):
            return False
        if record._name == 'payment.transaction':
            return record.partner_country_id
        if record._name == 'crm.lead':
            return record.country_id or record.partner_id.country_id or record.company_id.country_id
        if record._name == 'hr.employee':
            # country_id is nationality. Never use it to route a personal call.
            if (phone_field == 'private_phone' or (
                    not phone_field and 'private_phone' in record.fields_get(['private_phone'], attributes=['type'])
                    and _digits(record.private_phone or '') == _digits(phone))):
                if not record.private_country_id:
                    raise ValidationError('Enter an international phone number starting with +.')
                return record.private_country_id
            return record.company_id.country_id or self.env.company.country_id
        return False

    @api.model
    def _telnyx_normal_number(self, value, country=None):
        if not isinstance(value, str) or len(value) > 60:
            raise ValidationError('Enter an extension or a phone number.')
        number = _digits(value)
        if re.fullmatch(r'\*[0-9*#]{1,32}', number):
            return number
        if not re.fullmatch(r'\+?[0-9]{1,18}', number):
            raise ValidationError('Select a contact or enter a phone number.')
        if number.isdigit() and (len(number) <= 4 or self._dial_extension(number)):
            return number
        if number.startswith('00'):
            number = '+' + number[2:]
        if number.startswith('+') or not country:
            if not re.fullmatch(r'\+?[0-9]{1,15}', number):
                raise ValidationError('Check the international number.')
            return number
        if not isinstance(country, str) or country not in phonenumbers.SUPPORTED_REGIONS:
            raise ValidationError('Choose a supported country.')
        region = self.env['res.country'].search([('code', '=', country)], limit=1)
        normalized = compat.phone_number(self, number, region) if region else False
        if not normalized:
            raise ValidationError('Check the number and the selected country.')
        return normalized

    @api.model
    def telnyx_normal_number(self, value, country=None):
        self._telnyx_operator()
        return self._telnyx_normal_number(value, country)

    def _telnyx_directory_projection(self):
        busy = self._queue_busy(fields.Datetime.now())
        presence = {'online': translate('Online in Odoo'), 'away': translate('Away in Odoo'),
                    'offline': translate('Offline in Odoo')}
        connected = set(self.env['connect.telnyx.device'].search([
            ('employee_id', 'in', self.ids), ('state', '=', 'active')]).mapped('employee_id').ids)
        result = []
        for rec in self:
            if rec._telnyx_dnd_active():
                status, label = 'dnd', translate('Do not disturb')
            elif rec in busy:
                status, label = 'busy', translate('On a call')
            elif not (rec.telnyx_client_enabled or rec.telnyx_sip_enabled or rec.id in connected):
                status, label = 'none', translate('No phone')
            else:
                status = rec.user.im_status if rec.user.im_status in presence else 'unknown'
                label = presence.get(status, translate('Phone configured'))
            result.append({'id': rec.id, 'user': [rec.user.id], 'name': rec.name,
                           'status': status, 'status_label': label, 'exten_number': rec.telnyx_exten_number})
        return result

    @api.model
    def telnyx_directory(self, query, country=None):
        self._telnyx_operator()
        result = {'users': [], 'partners': [], 'normalized': False}
        query = query.strip() if isinstance(query, str) else ''
        if not 1 <= len(query) <= 60 or not any(c.isalnum() for c in query) or query.startswith('*'):
            return result
        domain = [('user', '!=', self.env.uid), ('user.active', '=', True), ('user.share', '=', False),
                  ('user.company_id', 'in', self.env.companies.ids), ('telnyx_exten_number', '!=', False)]
        employees = self.sudo().search(
            domain + _match_name_or_number(query, 'telnyx_exten_number'), order='name, id', limit=10)
        result['users'] = employees._telnyx_directory_projection()
        try:
            normalized = self._telnyx_normal_number(query, country)
        except ValidationError:
            normalized = False
        result['normalized'] = normalized
        partners = self.env['res.partner']
        if len(query) >= 2 and compat.has_access(partners, 'read'):
            match = _match_name_or_number(query, 'phone_sanitized')
            if normalized and normalized != _digits(query):
                match = ['|', ('phone_sanitized', '=', normalized)] + match
            rows = partners.search([('phone_sanitized', '!=', False)] + match, order='name, id', limit=10)
            result['partners'] = rows.read(['name', 'phone_sanitized'])
            if len(rows) < 10:
                # Odoo leaves phone_sanitized empty for internal extensions.
                local = partners.search([
                    ('phone_sanitized', '=', False), ('phone', '!=', False),
                ] + _match_name_or_number(query, 'phone'), order='name, id', limit=32)
                routes = self.env['connect.telnyx.exten'].search([]) if local else None
                for person in local:
                    if not re.fullmatch(r'[0-9]{1,18}', person.phone or ''):
                        continue
                    try:
                        extension = self._dial_extension(person.phone, routes=routes)
                    except ValidationError:
                        continue
                    if extension:
                        result['partners'].append({
                            'id': person.id, 'name': person.name, 'phone_sanitized': person.phone})
                        if len(result['partners']) == 10:
                            break
        return result

    @api.model
    def _telnyx_visible_contact(self, number, partner_id=None):
        partners = self.env['res.partner']
        if not compat.has_access(partners, 'read'):
            return partners
        if number and number.isdigit() and self._dial_extension(number):
            # Only an explicitly selected internal directory entry may be
            # linked. A matching international subscriber is unrelated.
            if partner_id:
                return partners.search([('id', '=', int(partner_id)), ('phone', '=', number)], limit=1)
            return partners
        if partner_id:
            return partners.search([('id', '=', int(partner_id))], limit=1)
        if not number or len(number) < 5:
            return partners
        normalized = '+' + number if number.isdigit() and len(number) >= 9 else number
        matches = partners.search(['|', ('phone_mobile_search', '=', number),
                                   ('phone_sanitized', '=', normalized)], limit=2)
        # A shared switchboard cannot reliably identify one customer.
        return matches if len(matches) == 1 else partners

    @api.model
    def telnyx_caller(self, number):
        self._telnyx_operator()
        number = self._telnyx_normal_number(number)
        extension = number.isdigit() and self._dial_extension(number)
        if not extension:
            partner = self._telnyx_visible_contact(number)
            return {'partner': {'id': partner.id, 'name': partner.display_name}} if partner else {}
        employee = self.sudo().search([
            ('telnyx_exten', '=', extension.id), ('user.active', '=', True),
            ('user.share', '=', False), ('user.company_id', 'in', self.env.companies.ids)], limit=1)
        if employee:
            return {'employee': {'id': employee.id, 'user': [employee.user.id], 'name': employee.name}}
        return {}

    @api.model
    def telnyx_contact_call(self, identity):
        """Pin the verified operator leg before opening a contact form."""
        self._telnyx_operator()
        if not isinstance(identity, dict):
            return False
        leg = self.env['connect.channel']._telnyx_browser_leg(identity, report=True)
        return leg.call.id if leg.call and not leg.call.partner else False

    @api.model
    def telnyx_number_card(self, number, partner_id=None, country=None):
        practice = self._telnyx_operator().telnyx_practice
        settings = self.env['connect.settings'].sudo()
        verify = bool(settings.get_param('telnyx_verify_documents'))
        number = self._telnyx_normal_number(number, country)
        if number.startswith('*'):
            raise ValidationError('Enter a phone number to see its history.')
        partners = self.env['res.partner']
        partner = self._telnyx_visible_contact(number, partner_id)
        calls = self.env['connect.call']
        variants = [number]
        digits = number.lstrip('+')
        routes = self.sudo()._dial_extension(digits, strict=False)
        if not routes:
            if number.startswith('+'):
                variants.append(digits)
            elif len(number) >= 9:
                variants.append('+' + number)
        sms = bool(not practice and partner and compat.has_access(self.env['sms.composer'], 'create'))
        if sms:
            try:
                provider = self.env['connect.settings']._get_message_provider()
            except UserError:
                provider = False
            # Other providers decide in their own send path whether contact access is needed.
            sms = provider != 'telnyx' or not self.env['connect.message']._telnyx_sms_issue(partner._name, partner.id)
        recent = calls.search([
            ('is_call_attempt', '=', False), '|', ('caller', 'in', variants), ('called', 'in', variants),
        ], order='create_date desc, id desc', limit=12)
        return {
            'number': number,
            'partner': {'id': partner.id, 'name': partner.display_name} if partner else False,
            'create': not (routes and number.isdigit()) and not partner and compat.has_access(partners, 'create'),
            'practice': practice,
            'verifyDocuments': verify,
            'verifyChannels': settings._verification_channels() if verify else [],
            'mail': bool(not practice and partner and partner.email
                         and compat.has_access(partner, partner._mail_post_access)
                         and compat.has_access(self.env['mail.compose.message'], 'create')),
            'sms': sms,
            'documents': [
                {key: doc[key] for key in ('key', 'count', 'create', 'label')}
                for doc in partner._connect_contact_documents()
            ] if partner else [],
            'recent': recent.read(['direction', 'create_date', 'duration_human', 'status']),
        }

    @api.model
    def telnyx_contact_action(self, partner_id, key, create=False):
        """Only native actions for the explicit contact and an installed bridge."""
        self._telnyx_operator()
        unavailable = translate('This action is no longer available for the selected contact.')
        if type(partner_id) is not int or not isinstance(key, str) or type(create) is not bool:
            raise AccessError(unavailable)
        if not create and self.env['connect.settings'].sudo().get_param('telnyx_verify_documents'):
            raise AccessError('Ask the caller to confirm their phone before opening this record.')
        partner = self.env['res.partner'].search([('id', '=', partner_id)], limit=1)
        docs = partner._connect_contact_documents(key, create_only=create) if partner else []
        if len(docs) != 1:
            raise AccessError(unavailable)
        doc, = docs
        if create:
            if not doc['create']:
                raise AccessError(unavailable)
            return {'model': doc['model'], 'context': doc['context']}
        if not doc['count']:
            raise AccessError(unavailable)
        if doc['count'] == 1:
            record = self.env[doc['model']].with_context(active_test=True).search(doc['domain'], limit=1)
            if not record:
                raise AccessError(unavailable)
            return {'model': doc['model'], 'id': record.id}
        return {'model': doc['model'], 'domain': doc['domain']}
