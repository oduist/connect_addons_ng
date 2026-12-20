import json

from odoo.addons.connect.models.res_partner import format_number


REDACTED = '[redacted]'
REGISTRATION_BUDGET = 0.8
# Highest priority first when multiple devices report different outcomes.
DIAL_OUTCOMES = [('no_answer', 'No answer'), ('busy', 'Busy'), ('unreachable', 'Unreachable')]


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


def redact_telnyx_debug_payload(payload):
    """Return a debug-safe copy without signed recording URLs."""
    if isinstance(payload, dict):
        redacted = {}
        for key, value in payload.items():
            normalized_key = ''.join(
                char for char in str(key).lower() if char.isalnum()
            )
            if normalized_key in ('recordingurl', 'digits', 'dtmf', 'pin', 'phonepin',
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
    domain = [('company_id', 'in', [False, company.id])] if company else []
    found = partners.search(domain + [('phone_mobile_search', '=', phone)])
    normalized = format_number(partners, phone, country)
    if normalized and normalized != phone:
        found |= partners.search(domain + [('phone_mobile_search', '=', normalized)])
    if normalized and 'phone_sanitized' in partners._fields:
        found |= partners.search(domain + [('phone_sanitized', '=', normalized)])
    return found
