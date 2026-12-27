import json

from odoo import release
if release.version_info[0] >= 19:
    from odoo.tools.urls import urljoin
else:
    from urllib.parse import urljoin

from odoo.addons.connect.models.res_partner import format_number


REDACTED = '[redacted]'
PAY_FIELDS = frozenset({
    'payresult', 'payerrorcode', 'paymentmethod', 'paymentconnector', 'paymentstep',
    'paymentcardnumber', 'paymentcardtype', 'expirationdate', 'securitycode',
    'paymentcardpostalcode', 'bankaccountnumber', 'bankroutingnumber', 'bankaccounttype',
    'paymenterror', 'paymentconfirmationcode', 'paymenttoken', 'tokenid', 'chargeid',
    'cardnumber', 'creditcardnumber', 'cvv', 'cvc',
})
REGISTRATION_BUDGET = 0.8
# Highest priority first when multiple devices report different outcomes.
DIAL_OUTCOMES = [('no_answer', 'No answer'), ('busy', 'Busy'), ('unreachable', 'Unreachable')]


def callback_url(base, path):
    # Treat the entire deployment prefix as a directory, also on Odoo 18.
    return urljoin((base or '').rstrip('/') + '/', path.lstrip('/'))


def has_errors(response):
    if not isinstance(response, dict):
        return True
    return any(isinstance(item, dict) and (item.get('errors') or item.get('error'))
               for item in (response, response.get('data')))


def complete_page(response, items):
    """Accept unpaginated lists and a single complete page of results."""
    if not isinstance(response, dict) or 'meta' not in response:
        return True
    meta = response['meta']
    if not isinstance(meta, dict):
        return False
    page = meta.get('page_number', 1)
    pages = meta.get('total_pages', 1)
    total = meta.get('total_results', len(items))
    return (all(type(v) is int for v in (page, pages, total)) and page == 1
            and (pages == 1 or pages == 0 and not items) and total == len(items))


def dial_outcome(request):
    """Only explicit child failures can continue a live call."""
    parent = request.get('CallStatus')
    if parent in ('completed', 'canceled'):
        return None
    return {
        'busy': 'busy',
        'no-answer': 'no_answer',
        'failed': 'unreachable',
        'canceled': 'unreachable',
    }.get(request.get('DialCallStatus') or parent)


def payment_form(payload):
    """Do not route a Pay callback to an ordinary TeXML endpoint."""
    return any(''.join(c for c in str(key).lower() if c.isalnum()) in PAY_FIELDS for key in payload)


def redact_telnyx_debug_payload(payload):
    """Omit entire payment events, including arbitrary processor messages."""
    if isinstance(payload, dict):
        if payment_form(payload):
            return REDACTED
        redacted = {}
        for key, value in payload.items():
            normalized_key = ''.join(
                char for char in str(key).lower() if char.isalnum()
            )
            if normalized_key in ('recordingurl', 'digits', 'dtmf', 'pin', 'phonepin',
                                   'base64result', 'base64messagehistory', 'messagehistory', 'messages',
                                   'speechresult', 'unstablespeechresult', 'transcript', 'transcriptiontext',
                                   'sipheaderxrtccallid', 'sipheaderxrtcsessid', 'sipheaderxconnectvoice',
                                   'deepfakeresult', 'deepfakescore', 'deepfakeconsistency', 'deepfakeerror'):
                redacted[key] = REDACTED
            else:
                redacted[key] = redact_telnyx_debug_payload(value)
        return redacted
    if isinstance(payload, (list, tuple)):
        return [redact_telnyx_debug_payload(value) for value in payload]
    if isinstance(payload, str) and '*97*' in payload:
        return REDACTED
    return payload


def format_telnyx_debug_payload(payload):
    return json.dumps(redact_telnyx_debug_payload(payload), indent=2)


def find_partner_matches(partners, phone, country, company=None):
    # Odoo raises a UserError when searching for a shorter number.
    if len((phone or '').strip()) < 3:
        return partners.browse()
    # Odoo's phone_mobile_search executes SQL while translating the domain,
    # before the ORM can flush the phone columns used by that SQL.
    partners.flush_model([name for name in ('phone', 'mobile', 'phone_sanitized')
                          if name in partners._fields and partners._fields[name].store])
    domain = [('company_id', 'in', [False, company.id])] if company else []
    found = partners.search(domain + [('phone_mobile_search', '=', phone)])
    normalized = format_number(partners, phone, country)
    if normalized and normalized != phone:
        found |= partners.search(domain + [('phone_mobile_search', '=', normalized)])
    if normalized and 'phone_sanitized' in partners._fields:
        found |= partners.search(domain + [('phone_sanitized', '=', normalized)])
    return found
