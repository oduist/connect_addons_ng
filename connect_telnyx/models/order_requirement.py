"""Country-specific, short-lived responses to Telnyx number requirements."""
from odoo.addons.connect import compat
import base64
import binascii
from datetime import datetime, timedelta
from urllib.parse import urlsplit
from uuid import uuid4

from odoo import api, fields, models
from odoo.exceptions import AccessError, UserError, ValidationError

from .number_order import FINAL, INTERNAL, ORDER, REF, _internal
from .utils import complete_page, has_errors

REQUIREMENT = ORDER + '.requirement'
KINDS = [('textual', 'Text'), ('document', 'Document'), ('address', 'Address'),
         ('datetime', 'Date and time'), ('action', 'Identity check'), ('other', 'Carrier portal')]
PERSON = {'first_name', 'last_name'}
LOCATION = {'street_address', 'extended_address', 'locality', 'administrative_area', 'postal_code'}
ADDRESS = LOCATION | PERSON | {'business_name'}
INPUTS = {'textual': {'answer'}, 'document': {'document', 'filename'}, 'address': ADDRESS,
          'datetime': {'date_value'}, 'action': PERSON, 'other': set()}
SENSITIVE = set.union(*INPUTS.values())
REVIEW = ('approved', 'unapproved', 'pending-approval', 'declined', 'expired')
FILE_LIMIT = 8 * 1024 * 1024
MANDATORY_GROUP = {'CH', 'DK', 'IE', 'IT', 'NO', 'PT', 'SE'}


def _request(settings, method, path, values=None, params=None, *, envelope=False):
    """No carrier-provided error text or submitted values in exception chains."""
    try:
        data = settings._telnyx_api_request(method, path, payload=values, params=params, timeout=16)
        if has_errors(data):
            raise ValueError()
        return data if envelope else data.get('data', data)
    except (UserError, KeyError, TypeError, AttributeError, ValueError):
        raise UserError('Telnyx could not verify this item. Check the carrier portal before retrying.') from None


def _identifier(value):
    if not isinstance(value, str) or not REF.fullmatch(value):
        raise UserError('The carrier reference is missing or invalid.')
    return value


def _file_format(value):
    if not isinstance(value, (bytes, str)) or len(value) > (FILE_LIMIT + 2) // 3 * 4:
        raise ValidationError('Upload a PDF, PNG or JPEG up to 8 MB.')
    try:
        raw = base64.b64decode(value, validate=True)
    except (binascii.Error, ValueError):
        raise ValidationError('Invalid document encoding.') from None
    if len(raw) > FILE_LIMIT:
        raise ValidationError('The document is larger than 8 MB.')
    for magic, extension in ((b'%PDF-', 'pdf'), (b'\x89PNG\r\n\x1a\n', 'png'), (b'\xff\xd8\xff', 'jpg')):
        if raw.startswith(magic):
            return extension
    raise ValidationError('Only PDF, JPEG and PNG documents are accepted.')


def _previous(settings, path, reference):
    key = 'filter[customer_reference]'
    if path in ('documents', 'addresses'):
        key += '[eq]'
    params = {key: reference}
    if path == 'porting_orders':
        params['include_phone_numbers'] = 'true'
    response = _request(settings, 'GET', path, params=params, envelope=True)
    matches = response.get('data')
    if (not isinstance(matches, list) or not complete_page(response, matches)
            or any(has_errors(row) or row.get('customer_reference') != reference for row in matches)):
        raise UserError('Unable to verify previous submissions.')
    if len(matches) > 1:
        raise UserError('Several carrier records share this reference. Review them in the carrier portal.')
    return matches[0] if matches else {}


class Requirement(models.Model):
    _name = REQUIREMENT
    _description = 'Telnyx order requirement'
    _order = 'id'

    order_id = fields.Many2one(ORDER, readonly=True, required=True, index=True, ondelete='cascade')
    company_id = fields.Many2one(related='order_id.company_id', store=True, index=True)
    country = fields.Char(related='order_id.country')
    operations_enabled = fields.Boolean(related='order_id.operations_enabled')
    name = fields.Char(required=True, readonly=True)
    description = fields.Text(readonly=True)
    kind = fields.Selection(KINDS, required=True, readonly=True)
    requirement_ref = fields.Char(required=True, readonly=True, index=True)
    obsolete = fields.Boolean(readonly=True)
    review = fields.Char(readonly=True, string='Carrier review')
    item_ref = fields.Char(readonly=True, copy=False)
    reference = fields.Char(readonly=True, copy=False)
    dirty = fields.Boolean(readonly=True, string='Not sent')
    expires_at = fields.Datetime(readonly=True, string='Local input expires', index=True)
    answer = fields.Text(copy=False)
    date_value = fields.Datetime(copy=False)
    document = fields.Binary(attachment=False, copy=False)
    filename = fields.Char(copy=False)
    first_name = fields.Char(copy=False)
    last_name = fields.Char(copy=False)
    business_name = fields.Char(copy=False)
    street_address = fields.Char(copy=False)
    extended_address = fields.Char(copy=False)
    locality = fields.Char(copy=False, string='City')
    administrative_area = fields.Char(copy=False, string='State / region')
    postal_code = fields.Char(copy=False)
    can_edit = fields.Boolean(compute='_compute_can_edit')

    @api.depends('order_id.state', 'obsolete')
    def _compute_can_edit(self):
        for req in self:
            req.can_edit = not req.obsolete and req.order_id.state not in (*FINAL, 'confirmed', 'sending', 'review')

    @api.model_create_multi
    def create(self, vals_list):
        _internal(self.env)
        return super().create(vals_list)

    def _update(self, **vals):
        return super(Requirement, self.with_context(telnyx_order_internal=INTERNAL)).write(vals)

    @api.ondelete(at_uninstall=False)
    def _preserve(self):
        raise AccessError('Keep the requirement history. Erase local inputs instead.')

    def _lock_input(self):
        self.ensure_one()
        compat.check_access(self, 'write')
        self.order_id._lock()
        compat.invalidate_recordset(self)
        if not self.can_edit:
            raise UserError('This requirement is locked or obsolete.')

    def write(self, vals):
        if self.env.context.get('telnyx_order_internal') is INTERNAL:
            return super().write(vals)
        self._lock_input()
        if not vals or set(vals) - INPUTS[self.kind] or set(vals) == {'filename'}:
            raise AccessError('Only the answer to this requirement can be edited.')
        vals = dict(vals)
        if 'document' in vals:
            vals['filename'] = ('proof.' + _file_format(vals['document'])) if vals['document'] else False
        for key in set(vals) - {'document', 'date_value'}:
            if vals[key] and (not isinstance(vals[key], str) or len(vals[key]) > (4000 if key == 'answer' else 150)):
                raise ValidationError('Shorten the answer or address field.')
        vals.update(expires_at=fields.Datetime.now() + timedelta(days=7), dirty=True,
                    item_ref=False, reference='odoo-' + uuid4().hex)
        return self._update(**vals)

    def _purge(self):
        if self:
            self._update(**{key: False for key in SENSITIVE}, expires_at=False)

    @api.model
    def _expire_inputs(self):
        expired = self.sudo().search([('expires_at', '!=', False), ('expires_at', '<=', fields.Datetime.now())],
                                     order='expires_at', limit=200)
        for order in expired.order_id:
            order._lock()
            items = order.requirement_ids.filtered(lambda r: r.expires_at and r.expires_at <= fields.Datetime.now())
            if items:
                items._purge()
                order._log('purged')

    def _current_input(self):
        if not self.expires_at or self.expires_at <= fields.Datetime.now():
            raise UserError('Enter the missing or expired information before sending.')

    def _value(self):
        if self.kind in ('address', 'document') and self.item_ref:
            return _identifier(self.item_ref)
        self._current_input()
        if self.kind == 'textual' and (self.answer or '').strip():
            return self.answer.strip()
        if self.kind == 'datetime' and self.date_value:
            return self.date_value.isoformat() + 'Z'
        raise UserError('Complete the responses and register the documents and addresses first.')

    def _address_payload(self, settings):
        required = ADDRESS - {'extended_address', 'administrative_area'}
        if not all((self[key] or '').strip() for key in required):
            raise UserError('Complete the contact, business name, street, city and postal code.')
        address = {key: self[key].strip() for key in LOCATION if self[key]}
        address['country_code'] = self.order_id.country
        checked = _request(settings, 'POST', 'addresses/actions/validate', address)
        if not isinstance(checked, dict) or checked.get('result') != 'valid':
            raise UserError('Telnyx could not validate the address. Review it before registering.')
        return dict(address, **{key: self[key].strip() for key in ADDRESS - LOCATION},
                    validate_address=False, address_book=False)

    def action_register(self):
        self._lock_input()
        self._current_input()
        if self.kind not in ('address', 'document') or self.item_ref or not self.reference:
            raise UserError('Choose an unregistered address or document.')
        settings = self.order_id._document_settings()
        path = 'addresses' if self.kind == 'address' else 'documents'
        result = _previous(settings, path, self.reference)
        if not result:
            if self.kind == 'address':
                payload = self._address_payload(settings)
            else:
                value = self.with_context(bin_size=False, bin_size_document=False).document
                extension = _file_format(value)
                payload = {'file': value.decode('ascii') if isinstance(value, bytes) else value,
                           'filename': 'proof.' + extension}
            payload['customer_reference'] = self.reference
            result = _request(settings, 'POST', path, payload)
        if (not isinstance(result, dict) or result.get('status') == 'denied'
                or result.get('av_scan_status') == 'infected'
                or result.get('customer_reference', self.reference) != self.reference):
            raise UserError('Telnyx did not accept the supporting item.')
        self._update(item_ref=_identifier(result.get('id')))
        self._purge()
        self.order_id._log('proof', user=self.env.uid)
        return self._open()

    def _open(self):
        self.ensure_one()
        return {'type': 'ir.actions.act_window', 'name': self.name, 'res_model': REQUIREMENT,
                'views': [(False, 'form')], 'res_id': self.id, 'target': 'current'}

    def action_open(self):
        self.ensure_one()
        compat.check_access(self, 'read')
        return self._open()

    def _verification_suborder(self, settings):
        """Only the individual number resource is guaranteed to identify the suborder."""
        lines = self.order_id.line_ids.filtered(lambda r: r.carrier_status == 'pending')
        missing = lines.filtered(lambda r: not r.suborder_id)
        suborders = set((lines - missing).mapped('suborder_id'))
        if not lines or len(missing) > 4 or len(suborders) > 1:
            raise UserError('Check the suborders in the carrier portal before starting verification.')
        for line in missing:
            path = 'number_order_phone_numbers/' + _identifier(line.carrier_id)
            data = _request(settings, 'GET', path)
            order = line.linked_order_id if self.order_id.mode == 'special' else self.order_id.carrier_id
            if (not order or not isinstance(data, dict) or data.get('id') != line.carrier_id
                    or data.get('order_request_id') != order or data.get('phone_number') != line.phone
                    or data.get('status') != 'pending' or data.get('country_code') != self.order_id.country
                    or data.get('phone_number_type') != self.order_id.kind):
                raise UserError('Check the pending number and its order in the carrier portal.')
            suborders.add(_identifier(data.get('sub_number_order_id')))
        if len(suborders) != 1:
            raise UserError('Check the suborders in the carrier portal before starting verification.')
        return _identifier(suborders.pop())

    def action_verification(self):
        self._lock_input()
        if self.kind != 'action' or not self.order_id.carrier_id:
            raise UserError('Verification is available on submitted orders only.')
        settings = self.order_id._document_settings()
        path = 'external_requirements/%s/sub_number_orders/%s' % (
            _identifier(self.requirement_ref), self._verification_suborder(settings))
        result = _request(settings, 'GET', path)
        if result.get('regulatory_requirement_id') != self.requirement_ref:
            raise UserError('The carrier verification does not match this requirement.')
        link = (result.get('requirement_action') or {}).get('value')
        if not link:
            self._current_input()
            if ({field['name'] for field in result.get('fields_required') or []} != PERSON
                    or not all((self[k] or '').strip() for k in PERSON)):
                raise UserError('Check the required identity fields in the carrier portal.')
            result = _request(settings, 'POST', path, {'requirement': {k: self[k].strip() for k in PERSON}})
            link = (result.get('requirement_action') or {}).get('value')
            self.order_id._log('identity', user=self.env.uid)
            self._purge()
        parsed = urlsplit(link or '')
        if (parsed.scheme != 'https' or parsed.username or parsed.password or not parsed.hostname
                or not any(parsed.hostname == d or parsed.hostname.endswith('.' + d)
                           for d in ('onfido.com', 'onfido.app', 'onfido.eu', 'onfido.app.link'))):
            raise UserError('Open the identity verification from the Telnyx portal.')
        return {'type': 'ir.actions.act_url', 'target': 'new', 'url': link}

class OrderRequirements(models.Model):
    _inherit = ORDER

    requirement_ids = fields.One2many(REQUIREMENT, 'order_id', string='Requirements', readonly=True)
    requirements_checked = fields.Datetime(readonly=True)
    group_ref = fields.Char(string='Requirement group', readonly=True, copy=False)
    group_review = fields.Char(string='Group review', readonly=True, copy=False)

    def _document_settings(self):
        settings, account = self._allow_paid()
        if not self.customer_account:
            self._change(customer_account=account)
        return settings

    def _requirements(self, settings):
        response = _request(settings, 'GET', 'regulatory_requirements', params={
            'filter[country_code]': self.country, 'filter[phone_number_type]': self.kind,
            'filter[action]': 'ordering',
        }, envelope=True)
        groups = response.get('data')
        if not isinstance(groups, list) or not complete_page(response, groups):
            raise UserError('Incomplete carrier response. Check requirements in the Telnyx portal.')
        result = {}
        for group in groups:
            if (not isinstance(group, dict) or group.get('country_code') != self.country
                    or group.get('phone_number_type') != self.kind
                    or group.get('action', 'ordering') != 'ordering'
                    or not isinstance(group.get('regulatory_requirements'), list)):
                raise UserError('The carrier requirements do not match this order.')
            for row in group['regulatory_requirements']:
                ref = _identifier(row.get('id') if isinstance(row, dict) else None)
                if ref in result:
                    raise UserError('Duplicate carrier requirement. Check the carrier portal.')
                kind = row.get('field_type')
                result[ref] = {'name': (row.get('name') or 'Telnyx requirement')[:255],
                               'description': (row.get('description') or '')[:4000],
                               'kind': kind if kind in dict(KINDS) else 'other'}
        return result

    def action_load_requirements(self):
        self._lock()
        if self.mode == 'release' or self.state in (*FINAL, 'confirmed', 'sending', 'review'):
            raise UserError('This order is locked.')
        current = self._requirements(self.env['connect.settings'])
        known = {row.requirement_ref: row for row in self.requirement_ids}
        for ref, row in known.items():
            if ref not in current or current[ref]['kind'] != row.kind:
                row._purge()
                row._update(obsolete=True, dirty=False, item_ref=False)
        for ref, fields_in in current.items():
            if ref in known:
                row = known[ref]
                row._update(**fields_in, obsolete=False, dirty=row.dirty or row.obsolete)
            else:
                self.env[REQUIREMENT].with_context({}, telnyx_order_internal=INTERNAL,
                    allowed_company_ids=self.env.companies.ids).create(dict(
                        fields_in, order_id=self.id, requirement_ref=ref, dirty=True))
        self._change(requirements_checked=fields.Datetime.now())
        self._log('requirements_loaded', user=self.env.uid)
        return self._open()

    def _group_rows(self):
        return self.requirement_ids.filtered(lambda r: not r.obsolete and r.kind != 'action')

    def _check_requirements(self, settings):
        if self.mode == 'release':
            return
        current = self._requirements(settings)
        local = {r.requirement_ref: r.kind for r in self.requirement_ids if not r.obsolete}
        if local != {ref: r['kind'] for ref, r in current.items()}:
            raise UserError('Check the current country requirements before confirming the order.')
        rows = self._group_rows()
        if self.country in MANDATORY_GROUP and not self.group_ref:
            raise UserError('This country requires a completed requirement group before ordering.')
        if self.group_ref:
            if rows.filtered('dirty'):
                raise UserError('Send the updated responses before ordering.')
            data = self._get_group(settings)
            if data.get('status') not in ('approved', 'unapproved', 'pending-approval'):
                raise UserError('Review the requirement group before ordering.')
            answers = {r['requirement_id']: r for r in data.get('regulatory_requirements') or []}
            for ref in rows.mapped('requirement_ref'):
                entry = answers.get(ref) or {}
                if not entry.get('field_value') or entry.get('status') in ('declined', 'expired'):
                    raise UserError('A requirement is missing, declined or expired.')
        elif rows.filtered(lambda r: r.expires_at or r.item_ref):
            raise UserError('Send the completed group or erase pending responses first.')

    def _get_group(self, settings):
        data = _request(settings, 'GET', 'requirement_groups/' + _identifier(self.group_ref))
        self._validate_group(data)
        return data

    def _validate_group(self, data):
        if (not isinstance(data, dict) or data.get('customer_reference') != self.reference
                or data.get('country_code') != self.country or data.get('phone_number_type') != self.kind
                or data.get('action') != 'ordering' or data.get('status') not in REVIEW
                or (self.group_ref and data.get('id') != self.group_ref)):
            raise UserError('The returned group does not match this order.')
        _identifier(data.get('id'))

    def _review_group(self, data, sent=None):
        self._validate_group(data)
        previous = self.group_review
        self._change(group_ref=data['id'], group_review=data['status'])
        details = {item.get('requirement_id'): item for item in data.get('regulatory_requirements') or []}
        for row in self._group_rows():
            entry = details.get(row.requirement_ref) or {}
            status = entry.get('status')
            vals = {'review': status if status in REVIEW else False}
            # A stale PATCH response may still contain the previous answer.
            received = entry.get('field_value')
            expected = sent and sent[row.requirement_ref]
            if expected and row.kind == 'datetime' and received != expected:
                try:
                    if (datetime.fromisoformat(received.replace('Z', '+00:00'))
                            == datetime.fromisoformat(expected.replace('Z', '+00:00'))):
                        received = expected
                except (AttributeError, ValueError):
                    pass
            if expected and received == expected:
                vals['dirty'] = False
                row._purge()
            row._update(**vals)
        if previous != data['status'] and data['status'] in ('expired', 'declined'):
            self._log('correction')

    def _ready_for_documents(self):
        self._lock()
        if self.state in (*FINAL, 'confirmed', 'sending', 'review'):
            raise UserError('Documents cannot be sent in this state.')
        return self._document_settings()

    def action_send_group(self):
        settings = self._ready_for_documents()
        rows = self._group_rows()
        if not rows or rows.filtered(lambda r: r.kind == 'other'):
            raise UserError('Load the current requirements and check unsupported items in the carrier portal.')
        existing = (self._get_group(settings) if self.group_ref
                    else _previous(settings, 'requirement_groups', self.reference))
        if existing:
            self._validate_group(existing)
            if existing.get('status') == 'pending-approval':
                raise UserError('Wait for Telnyx to finish reviewing the current submission.')
        prior = {item.get('requirement_id'): item.get('field_value')
                 for item in existing.get('regulatory_requirements') or []}
        values = []
        for row in rows:
            ref = row.requirement_ref
            value = row._value() if row.dirty or not prior.get(ref) else prior[ref]
            values.append({'requirement_id': ref, 'field_value': value})
        payload = {'customer_reference': self.reference, 'regulatory_requirements': values}
        if existing:
            result = _request(settings, 'PATCH', 'requirement_groups/' + _identifier(existing['id']), payload)
        else:
            result = _request(settings, 'POST', 'requirement_groups', dict(
                payload, country_code=self.country, phone_number_type=self.kind, action='ordering'))
        self._review_group(result, sent={v['requirement_id']: v['field_value'] for v in values})
        self._log('group', user=self.env.uid)
        return self._open()

    def action_preapprove_group(self):
        settings = self._ready_for_documents()
        if self._group_rows().filtered('dirty') or self.group_review not in ('unapproved', 'declined', 'expired'):
            raise UserError('Send the complete group before requesting pre-approval.')
        data = _request(settings, 'POST', 'requirement_groups/%s/submit_for_approval' % _identifier(self.group_ref))
        self._review_group(data)
        self._log('preapproval', user=self.env.uid)
        return self._open()

    def action_review_group(self):
        self._lock()
        settings = self.env['connect.settings']
        settings._telnyx_check_binding()
        if self.customer_account != settings._telnyx_identity():
            raise UserError('Check the Telnyx account for this group.')
        self._review_group(self._get_group(settings))
        self._log('group_status', user=self.env.uid)
        return self._open()

    def action_link_group(self):
        settings = self._ready_for_documents()
        if (self.state not in ('submitted', 'partial', 'requirements') or not self.carrier_id
                or not self.group_ref):
            raise UserError('Choose an active carrier order with a requirement group.')
        self._check_requirements(settings)
        if self.mode == 'special' and self.carrier_status != 'ordered':
            _request(settings, 'PATCH', 'advanced_orders/%s/requirement_group' % _identifier(self.carrier_id),
                     self._submission()[1])
        else:
            lines = self.line_ids.filtered(lambda r: r.carrier_status == 'pending')
            if not lines:
                raise UserError('No pending number to update.')
            items = [_identifier(line.carrier_id) for line in lines]
            for item in items:
                path = 'number_order_phone_numbers/%s/requirement_group' % item
                _request(settings, 'POST', path, {'requirement_group_id': self.group_ref})
        self._log('attached', user=self.env.uid)
        self._change(next_check=fields.Datetime.now(), checks=0)
        return self._open()

    def action_erase_inputs(self):
        self._lock()
        self.requirement_ids.filtered('expires_at')._purge()
        self._log('purged', user=self.env.uid)
        return self._open()
