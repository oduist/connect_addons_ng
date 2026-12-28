# -*- coding: utf-8 -*-
import json
import re

REDACTED = '[redacted]'
# Keys whose values must never reach the debug log: signed media links
# and the shared webhook token when 8x8 echoes it back.
SENSITIVE_KEYS = {
    'recordingurl', 'url', 'fileurl', 'externalfileurl', 'dlrcallbackurl',
    'mediaurls', 'token', 'authorization', 'httpauthheader', 'httpauthorization',
}


def redact_eightx8_debug_payload(payload):
    """Return a debug-safe copy of a webhook/API payload."""
    if isinstance(payload, dict):
        redacted = {}
        for key, value in payload.items():
            normalized_key = ''.join(
                char for char in str(key).lower() if char.isalnum())
            if normalized_key in SENSITIVE_KEYS and isinstance(
                    value, (str, list, tuple)):
                redacted[key] = REDACTED
            else:
                redacted[key] = redact_eightx8_debug_payload(value)
        return redacted
    if isinstance(payload, (list, tuple)):
        return [redact_eightx8_debug_payload(value) for value in payload]
    return payload


def format_eightx8_debug_payload(payload):
    return json.dumps(redact_eightx8_debug_payload(payload), indent=2,
                      default=str)


def strip_number(number):
    """Strip number formatting (spaces, dashes, brackets, leading +/0)."""
    if not isinstance(number, str):
        return number
    return re.sub(r"[\s\(\)\-\+]", "", number).lstrip("0")


def to_e164(number):
    """Best-effort E.164 for a dialable number ('' for empty input)."""
    if not number:
        return ''
    digits = re.sub(r'[^\d+]', '', str(number))
    if not digits:
        return ''
    if digits.startswith('+'):
        return '+' + digits[1:].replace('+', '')
    return '+' + digits.lstrip('0')
