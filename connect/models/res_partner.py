from odoo.addons.connect.compat import check_access, filtered_access, has_access
import logging
import phonenumbers
import re
from phonenumbers import phonenumberutil
from odoo import models, fields, api, release
from odoo.exceptions import AccessError
from .settings import debug

logger = logging.getLogger(__name__)


def strip_number(number):
    if not isinstance(number, str):
        return number
    pattern = r'[\s\(\)\-\+]'
    return re.sub(pattern, '', number).lstrip('0')


def format_number(self, number, country=None, format_type='e164'):
    res = False
    try:
        phone_nbr = phonenumbers.parse(number, country or None)
        if not phonenumbers.is_possible_number(phone_nbr):
            debug(self, '{} country {} parse impossible'.format(
                number, country
            ))
        elif format_type == 'e164':
            res = phonenumbers.format_number(
                phone_nbr, phonenumbers.PhoneNumberFormat.E164)
        else:
            logger.error('WRONG FORMATTING PASSED: %s', format_type)
    except phonenumberutil.NumberParseException:
        debug(self, '{} {} {} got NumberParseException'.format(
            number, country, format_type
        ))
    except Exception:
        logger.exception('FORMAT NUMBER ERROR: ')
    finally:
        debug(self, '{} county {} format {}: {}'.format(
            number, country, format_type, res))
        return res or number


class Partner(models.Model):
    _inherit = 'res.partner'

    def _connect_document_types(self):
        """Business bridges describe their exact relationship with this contact."""
        self.ensure_one()
        return {}

    def _connect_contact_documents(self, key=None, *, create_only=False):
        """Resolve installed document types in the operator's environment."""
        self.ensure_one()
        check_access(self, 'read')
        documents = []
        for code, spec in self._connect_document_types().items():
            if key is not None and key != code:
                continue
            records = self.env[spec['model']].with_context(active_test=True)
            link = spec.get('link', 'partner_id')
            try:
                if not has_access(records, 'read'):
                    continue
                extra = spec.get('domain', [])
                required = {link, *(field for field, _, _ in extra)}
                if 'company_id' in records._fields:
                    required.add('company_id')
                if not required.issubset(records.fields_get(allfields=list(required), attributes=['type'])):
                    continue
                domain = [(link, '=', self.id), *extra]
                if 'company_id' in required:
                    domain.append(('company_id', 'in', [False, *self.env.companies.ids]))
                count = None if create_only else records.search_count(domain)
                create = spec.get('create') if has_access(records, 'create') else False
                if count or create:
                    documents.append({
                        'key': code, 'label': spec['label'], 'count': count, 'create': create or False,
                        'model': records._name, 'domain': domain, 'sequence': spec['sequence'],
                        'context': {f'default_{link}': self.id, **spec.get('context', {})} if create else {},
                    })
            except AccessError:
                # An optional application must not block the rest of the phone.
                continue
        return sorted(documents, key=lambda row: (row['sequence'], row['key']))

    @api.model
    def create_record_from_message(self, message, default_values=None):
        number = message.from_number
        partner = self.get_partner_by_number(number)
        if not partner:
            # Contacts of several companies share this number. Reuse the
            # standalone contact created for an earlier message instead of
            # adding a duplicate for every new one.
            partner = self._find_partners_by_number(number).filtered(
                lambda rec: not rec.parent_id and not rec.is_company)[:1]
        if partner:
            return partner
        vals = {
            'name': number,
            'phone': number,
        }
        if isinstance(default_values, dict):
            vals.update(default_values)
        return self.create(vals)

    connect_calls_count = fields.Integer(compute='_get_connect_calls_count')
    connect_messages_count = fields.Integer(compute='_get_connect_messages_count')
    connect_recorded_calls = fields.One2many('connect.recording', 'partner')
    connect_user = fields.Many2one('connect.user', compute='_get_connect_user')
    if release.version_info[0] >= 19:
        mobile = fields.Char()

    def _get_connect_user(self):
        for rec in self:
            # Several users can share a contact.
            users = self.env['res.users'].sudo().search([('partner_id', '=', rec.id)])
            rec.connect_user = users.connect_user[:1]

    @api.model_create_multi
    def create(self, vals_list):
        call = self.env['connect.call']
        if self.env.context.get('connect_call_id'):
            # The context comes from the client: only link a call the user can see.
            call = call.browse(self.env.context['connect_call_id']).exists()
            if call and not has_access(call, 'read'):
                call = call.browse()
        previous = call.sudo().partner
        res = super().create(vals_list)
        try:
            # The context also reaches contacts created later from the same form.
            # Keep an assigned contact, except a company created for this contact.
            if call and res and (not previous or previous == res[0].parent_id):
                # Users who can read the call but not write it may still link it.
                call.sudo().partner = res[0]
        except Exception as e:
            logger.exception(e)
        # NB: no registry.clear_cache() here. There is no ormcache keyed on
        # partner data in this addon (connect_*_count are non-stored computes,
        # get_partner_by_number does a live search), so clearing the whole
        # ORM cache on every partner create/write/unlink was pure overhead
        # on a hot path. Removed; the ORM invalidates its own field caches.
        return res

    def _normalize_phone(self, number):
        if not number or self.env['connect.settings'].sudo().get_param('disable_phone_format'):
            return number
        country = self._get_country()
        try:
            phone_nbr = phonenumbers.parse(number, country)
            if phonenumbers.is_possible_number(phone_nbr) or \
                    phonenumbers.is_valid_number(phone_nbr):
                number = phonenumbers.format_number(
                    phone_nbr, phonenumbers.PhoneNumberFormat.E164)
        except phonenumbers.phonenumberutil.NumberParseException:
            stripped = strip_number(number)
            # A single leading zero marks a national number. Without a country
            # its international form is unknown, so do not invent one. Drop the
            # separators: leads and employees are matched by the exact value.
            compact = re.sub(r'[\s\(\)\-]', '', number)
            if re.match(r'0(?!0)', compact):
                return compact
            # Keep empty values and text such as "anonymous" or "n/a" as they are.
            if stripped and re.search(r'\d', stripped) and not re.search(r'[^\W\d_]', stripped):
                number = '+{}'.format(stripped)
        except Exception as e:
            logger.warning('Normalize phone error: %s', e)
        return number

    @api.model
    def _find_partners_by_number(self, number):
        """Return every contact with this number."""
        # Odoo refuses to search for fewer than three characters. A short
        # extension or caller ID belongs to no contact and must not stop a call.
        if len((number or '').strip()) < 3:
            return self.browse()
        operation = self.env['connect.settings'].get_param('number_search_operation') or '='
        found = self.sudo().search([('phone_mobile_search', operation, number)])
        if not found:
            normalized = format_number(self, number, self.env.company.country_id.code)
            if normalized and normalized != number:
                found = self.sudo().search([('phone_mobile_search', operation, normalized)])
            if not found and normalized and 'phone_sanitized' in self._fields:
                found = self.sudo().search([('phone_sanitized', operation, normalized)])
        return found

    @api.model
    def get_partner_by_number(self, number):
        return self._select_partner_by_number(
            self._find_partners_by_number(number), number)

    @api.model
    def _select_partner_by_number(self, found, number):
        """Choose the contact to show among all contacts with this number."""
        debug(self, '{} belongs to partners: {}'.format(
            number, found.mapped('id')
        ))
        parents = found.mapped('parent_id')
        if len(found) == 1:
            return found
        elif len(parents) == 0 and len(found) > 1:
            logger.warning('MANY PARTNERS FOR NUMBER %s', number)
            return found[0]
        elif len(parents) > 1 and len(found) > 1:
            logger.warning(
                'MANY PARTNERS DIFFERENT COMPANIES FOR NUMBER %s', number)
            return self.env['res.partner']
        elif len(parents) == 1 and len(found) == 2 and len(
                found.filtered(
                    lambda r: r.parent_id.id in [k.id for k in parents])) == 1:
            debug(self, 'one partner from one parent found')
            return found.filtered(
                lambda r: r.parent_id in [k for k in parents])[0]
        elif len(parents) == 1 and len(found) > 1 and len(found.filtered(
                lambda r: r.parent_id in [k for k in parents])) > 1:
            debug(self, 'MANY PARTNERS SAME PARENT COMPANY {}'.format(number))
            return parents[0]
        else:
            return self.env['res.partner']

    def _get_country(self):
        partner = self
        if partner and partner.country_id:
            return partner.country_id.code
        elif partner and partner.parent_id and partner.parent_id.country_id:
            return partner.parent_id.country_id.code
        elif partner and partner.company_id and partner.company_id.country_id:
            return partner.company_id.country_id.code
        elif self.env.user and self.env.user.company_id.country_id:
            return self.env.user.company_id.country_id.code

    def _get_connect_calls_count(self):
        for rec in self:
            if rec.is_company:
                rec.connect_calls_count = self.env[
                    'connect.call'].sudo().search_count(
                    ['|', ('partner', '=', rec.id),
                          ('partner.parent_id', '=', rec.id)])
            else:
                rec.connect_calls_count = self.env[
                    'connect.call'].sudo().search_count(
                    [('partner', '=', rec.id)])

    def _get_connect_messages_count(self):
        for rec in self:
            if rec.is_company:
                rec.connect_messages_count = self.env['connect.message'].sudo().search_count(
                    ['|', ('partner', '=', rec.id), ('partner.parent_id', '=', rec.id)]
                )
            else:
                rec.connect_messages_count = self.env['connect.message'].sudo().search_count(
                    [('partner', '=', rec.id)]
                )

    def _phone_format(self, number=None, country=None, company=None, force_format='E164', **kwargs):
        # Odoo 16 has no fname argument. Accept it as later series do.
        if number is None and kwargs.get('fname'):
            number = self[kwargs['fname']]
        return super()._phone_format(number, country=country, company=company, force_format=force_format)

    @api.model
    def api_get_partner(self, number):
        # The lookup searches every contact. Consider only those the caller may
        # read, so a hidden contact does not replace a visible one.
        found = filtered_access(
            self._find_partners_by_number(number).sudo(self.env.su), 'read')
        partner = self._select_partner_by_number(found.sudo(), number).sudo(self.env.su)
        if partner and has_access(partner, 'read'):
            return {'id': partner.id, 'name': partner.display_name}
        else:
            return {'id': False, 'name': 'Unknown'}
