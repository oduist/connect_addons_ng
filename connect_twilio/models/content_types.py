"""Map the Content v1 representations without dropping other channels on import."""

import json
import math
import re
from urllib.parse import urlsplit

from odoo.exceptions import ValidationError

# Required / optional top-level keys, pinned to the audited Content v1 schema.
# Check at publication so an administrator can save incomplete local drafts.
SHAPES = {
    'twilio/text': ('body', ''),
    'twilio/media': ('media', 'body'),
    'twilio/location': ('latitude longitude', 'label id address'),
    'twilio/list-picker': ('body button items', ''),
    'twilio/call-to-action': ('body actions', ''),
    'twilio/quick-reply': ('body actions', ''),
    'twilio/card': ('', 'title body subtitle media actions'),
    'twilio/carousel': ('body cards', ''),
    'twilio/catalog': ('body', 'title subtitle id items dynamic_items'),
    'twilio/pay': ('payment_id body merchant_name country_code currency_code items total_amount',
                   'merchant_identifier payment_url pix boleto payment_link payment_offsite_card '
                   'order_expiration order_expiration_description subtotal_amount total_label'),
    'twilio/flows': ('body button_text pages type', 'subtitle media_url'),
    'twilio/schedule': ('id title time_slots', ''),
    'whatsapp/authentication': ('actions', 'add_security_recommendation code_expiration_minutes'),
    'whatsapp/card': ('body', 'footer media header_text actions'),
    'whatsapp/flows': ('body button_text flow_id', 'subtitle media_url flow_token flow_first_page_id '
                       'is_flow_first_page_endpoint'),
}
CONTENT_TYPES = [(name, name) for name in SHAPES]
CONSENT = {'REQUEST_CONTACT_INFO', 'VOICE_CALL_REQUEST'}
CARD_BUTTONS = {'URL', 'PHONE_NUMBER', 'QUICK_REPLY', 'COPY_CODE', 'VOICE_CALL', 'PIX', 'BOLETO', 'PAYMENT_LINK',
                'REQUEST_LOCATION', 'VIEW_LOCATION', 'CALENDAR_EVENT'}
BUTTONS = {
    'twilio/call-to-action': {'URL', 'PHONE', 'PHONE_NUMBER', 'COPY_CODE', 'VOICE_CALL'} | CONSENT,
    'twilio/quick-reply': {'QUICK_REPLY'},
    'twilio/card': CARD_BUTTONS,
    'whatsapp/card': CARD_BUTTONS,
    'twilio/carousel': {'URL', 'PHONE_NUMBER', 'QUICK_REPLY'},
    'whatsapp/authentication': {'COPY_CODE'},
}
PRIORITY = ('whatsapp/authentication', 'whatsapp/card', 'whatsapp/flows', 'twilio/call-to-action',
            'twilio/carousel', 'twilio/card', 'twilio/quick-reply', 'twilio/list-picker',
            'twilio/location', 'twilio/pay', 'twilio/catalog', 'twilio/flows', 'twilio/schedule',
            'twilio/media', 'twilio/text')


def _unique_pairs(pairs):
    data = dict(pairs)
    if len(data) != len(pairs):
        raise ValueError()
    return data


def parsed(raw, label, expected=dict):
    if not raw:
        return expected()
    try:
        data = json.loads(raw, object_pairs_hook=_unique_pairs)
        json.dumps(data, allow_nan=False)
        if not isinstance(data, expected):
            raise ValueError()
        return data
    except (TypeError, ValueError, RecursionError):
        kind = 'array' if expected is list else 'object'
        raise ValidationError('%s must be a valid JSON %s without duplicate keys.' % (label, kind)) from None


def _text(value):
    return isinstance(value, str) and bool(value.strip())


def _url(value):
    if not _text(value):
        return False
    if re.fullmatch(r'\{\{\s*[\w.-]+\s*\}\}', value):
        return True
    try:
        url = urlsplit(value)
        return bool(url.scheme in ('http', 'https') and url.hostname and url.username is None
                    and not re.search(r'[\s\\]', value))
    except ValueError:
        return False


def _require(obj, fields, label):
    if not isinstance(obj, dict):
        raise ValidationError('Use a JSON object for %s.' % label)
    for name in fields.split():
        if not _text(obj.get(name)):
            raise ValidationError('Enter %s for %s.' % (name, label))


def _array(values, label):
    if not isinstance(values, list) or not values:
        raise ValidationError('Enter at least one item in %s.' % label)
    return values


def _buttons(kind, values, sole):
    for button in _array(values, 'actions'):
        _require(button, '', kind)
        name = button.get('type', 'QUICK_REPLY' if kind == 'twilio/quick-reply' else '')
        if not isinstance(name, str) or name not in BUTTONS[kind]:
            raise ValidationError('Choose a supported button type for %s.' % kind)
        if name in CONSENT and (not sole or len(values) != 1):
            raise ValidationError('Use a contact or permission request alone, without other representations.')
        if kind == 'whatsapp/authentication':
            _require(button, 'copy_code_text', kind)
        elif name != 'REQUEST_CONTACT_INFO':
            _require(button, 'title', kind)
        if name == 'URL' and not _url(button.get('url')):
            raise ValidationError('Enter an HTTP or HTTPS link for the button.')
        if name in ('PHONE', 'PHONE_NUMBER'):
            _require(button, 'phone', kind)
        if name == 'COPY_CODE' and kind != 'whatsapp/authentication':
            _require(button, 'code', kind)
        if name == 'VIEW_LOCATION':
            _require(button, 'latitude longitude', kind)
        if name == 'CALENDAR_EVENT':
            _require(button, 'startTime endTime eventTitle', kind)


def validate_type(kind, value, sole):
    if kind not in SHAPES or not isinstance(value, dict):
        raise ValidationError('Choose a supported content type and provide its JSON properties.')
    required, optional = SHAPES[kind]
    if set(value) - set((required + ' ' + optional).split()):
        raise ValidationError('Remove unsupported properties for %s.' % kind)
    structured = {'actions', 'items', 'cards', 'media', 'pages', 'latitude', 'longitude',
                  'add_security_recommendation', 'code_expiration_minutes', 'is_flow_first_page_endpoint',
                  'pix', 'boleto', 'payment_link', 'payment_offsite_card'}
    _require(value, ' '.join(set(required.split()) - structured), kind)
    if any(not isinstance(value[k], str) for k in set(value) - structured):
        raise ValidationError('Use text for the labels and identifiers in %s.' % kind)
    if 'actions' in required or 'actions' in value:
        _buttons(kind, value.get('actions'), sole)
    if kind == 'twilio/media' or 'media' in value:
        if not all(_url(url) for url in _array(value.get('media'), 'media')):
            raise ValidationError('Use HTTP or HTTPS links for media.')
    if 'media_url' in value and not _url(value['media_url']):
        raise ValidationError('Enter a valid media URL.')
    if kind == 'twilio/location':
        for name, bound in (('latitude', 90), ('longitude', 180)):
            coordinate = value.get(name)
            if (type(coordinate) not in (int, float) or not -bound <= coordinate <= bound
                    or not math.isfinite(coordinate)):
                raise ValidationError('Enter a valid %s.' % name)
    elif kind == 'twilio/list-picker':
        for item in _array(value.get('items'), 'items'):
            _require(item, 'id item', kind)
    elif kind == 'twilio/card':
        if not (_text(value.get('title')) or _text(value.get('body'))) or sum(map(bool, value.values())) < 2:
            raise ValidationError('A card needs a title or body and at least one other field.')
    elif kind == 'twilio/carousel':
        for card in _array(value.get('cards'), 'cards'):
            _require(card, 'body', kind)
            if not _url(card.get('media')):
                raise ValidationError('Enter one media link for each carousel card.')
            _buttons(kind, card.get('actions'), sole)
    elif kind == 'twilio/catalog' and 'items' in value:
        for item in _array(value['items'], 'items'):
            if not isinstance(item, dict) or not (item.get('id') or item.get('name')):
                raise ValidationError('Enter a catalog item ID or name.')
    elif kind == 'twilio/flows':
        for page in _array(value.get('pages'), 'pages'):
            _require(page, 'id', kind)
            for item in _array(page.get('layout'), 'layout'):
                _require(item, 'type', 'flow component')
    elif kind == 'whatsapp/authentication':
        if not sole or len(value['actions']) != 1:
            raise ValidationError('Use a single authentication button without other representations.')
        if 'code_expiration_minutes' in value and (type(value['code_expiration_minutes']) is not int
                                                    or value['code_expiration_minutes'] <= 0):
            raise ValidationError('Use a positive number of minutes for code expiry.')
    elif kind == 'twilio/pay':
        _require(value, 'items', kind)
        methods = {'pix', 'boleto', 'payment_link', 'payment_offsite_card'}.intersection(value)
        if not methods:
            raise ValidationError('Select a payment method.')
        for name in methods:
            _require(value[name], 'type', name)
            if name == 'payment_offsite_card':
                _require(value[name].get('offsite_card_pay'), 'last_four_digits credential_id', name)
            elif value[name]['type'] not in ('ORDER_DETAILS', 'ORDER_STATUS'):
                raise ValidationError('Choose an order details or order status payment.')
    for field in ('add_security_recommendation', 'is_flow_first_page_endpoint'):
        if field in value and not isinstance(value[field], bool):
            raise ValidationError('Use a boolean value for %s.' % field)


def representations(template):
    template.ensure_one()
    kind = template.content_type
    details = parsed(template.twilio_details, 'Type properties')
    if 'body' in details or 'actions' in details:
        raise ValidationError('Use the Body and Actions fields for the primary representation.')
    if template.body:
        details['body'] = template.body
    if template.actions:
        details['actions'] = parsed(template.actions, 'Actions', list)
    others = parsed(template.twilio_alternatives, 'Other representations')
    if kind in others:
        raise ValidationError('The primary content type is already present.')
    types = {kind: details, **others}
    for name, value in types.items():
        validate_type(name, value, len(types) == 1)
    return types


def initial_values(row, language):
    types = row.types or {}
    kind = next((name for name in PRIORITY if name in types), None)
    if not kind or not all(isinstance(value, dict) for value in types.values()):
        return None
    data = dict(types[kind])
    actions = data.pop('actions', None)
    others = {key: value for key, value in types.items() if key != kind}
    body = data.pop('body', False)
    return {
        'friendly_name': row.friendly_name or row.sid, 'language': language.id, 'content_type': kind,
        'body': body or False, 'variables': json.dumps(row.variables or {}, sort_keys=True),
        'actions': json.dumps(actions, sort_keys=True) if actions else False,
        'twilio_language_tag': row.language,
        'twilio_details': json.dumps(data, sort_keys=True) if data else False,
        'twilio_alternatives': json.dumps(others, sort_keys=True) if others else False,
    }
