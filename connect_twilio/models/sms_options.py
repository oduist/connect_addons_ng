"""Per-message options are independent of the defaults on a Messaging Service."""
from __future__ import annotations

import re
from datetime import datetime, timezone
from typing import NamedTuple

import phonenumbers

from odoo.exceptions import ValidationError

from .twilio_api import region
from .whatsapp import is_phone

ENCODINGS = [('on', 'Replace similar Unicode characters'), ('off', 'Keep original characters')]


class SmsOptions(NamedTuple):
    validity: int
    encoding: str | bool
    as_mms: bool
    attempt: int
    discard_body: bool
    obfuscate_phone: bool

    def request_fields(self):
        params = {}
        if self.validity:
            params['validity_period'] = self.validity
        if self.encoding:
            params['smart_encoded'] = self.encoding == 'on'
        if self.as_mms:
            params['send_as_mms'] = True
        if self.discard_body:
            params['content_retention'] = 'discard'
        if self.obfuscate_phone:
            params['address_retention'] = 'obfuscate'
        if self.attempt > 1:
            params['attempt'] = self.attempt
        return params

    def receipt_fields(self):
        return {'twilio_validity_period': self.validity, 'twilio_smart_encoding': self.encoding,
                'twilio_as_mms': self.as_mms, 'twilio_attempt': self.attempt,
                'twilio_discard_body': self.discard_body, 'twilio_obfuscate_phone': self.obfuscate_phone}


def sms_options(messages, recipient, kw):
    validity = kw.get('twilio_validity_period', 0)
    encoding = kw.get('twilio_smart_encoding', False)
    as_mms = kw.get('twilio_as_mms', False)
    discard = kw.get('twilio_discard_body', False)
    obfuscate = kw.get('twilio_obfuscate_phone', False)
    previous = kw.get('_twilio_previous_sms')
    if type(validity) is not int or not 0 <= validity <= 36000:
        raise ValidationError('Use 1 to 36,000 seconds or zero for the service default.')
    if (encoding is not False and (not isinstance(encoding, str) or encoding not in dict(ENCODINGS))
            or any(type(value) is not bool for value in (as_mms, discard, obfuscate))):
        raise ValidationError('Check the SMS encoding and MMS options.')
    if previous is not None and (not isinstance(previous, type(messages)) or len(previous) != 1):
        raise ValidationError('Use Retry on the original SMS receipt.')
    if previous is not None and (discard, obfuscate) != (previous.twilio_discard_body, previous.twilio_obfuscate_phone):
        raise ValidationError('Keep both original SMS privacy choices on a retry.')
    if (discard or obfuscate) and (as_mms or kw.get('twilio_feedback') or kw.get('twilio_send_at')
                                  or kw.get('twilio_shorten_urls') or kw.get('content_sid')):
        raise ValidationError('Request Twilio redaction only for an immediate SMS without tracking or templates.')
    if (kw.get('whatsapp') or kw.get('twilio_rcs') or kw.get('twilio_composer_id')
            or region(messages.env) != 'us1'):
        if validity or encoding or as_mms or discard or obfuscate:
            raise ValidationError('These delivery options apply only to US1 text messages.')
        return None
    if as_mms:
        if encoding or validity or kw.get('twilio_feedback') or kw.get('twilio_send_at'):
            raise ValidationError('Send text as MMS immediately without SMS encoding, queue time or feedback.')
        if not is_phone(recipient):
            raise ValidationError('Enter an international phone number for MMS.')
        try:
            country = phonenumbers.region_code_for_number(phonenumbers.parse(recipient, None))
        except phonenumbers.NumberParseException:
            country = None
        if country not in ('US', 'CA', 'AU'):
            raise ValidationError('Text-only MMS requires a US, Canadian or Australian number.')
    # An older receipt might predate attempt tracking. Do not invent its history.
    attempt = 1 if previous is None else (previous.twilio_attempt + 1 if previous.twilio_attempt else 0)
    return SmsOptions(validity, encoding, as_mms, attempt, discard, obfuscate)


def segments(value):
    count = str(value)
    return int(count) if re.fullmatch('[1-9][0-9]{0,5}', count) else 0


def usage(row, *, sms=False):
    """Keep unknown and pending charges distinct from a confirmed zero."""
    values = {}
    sent = getattr(row, 'date_sent', None)
    if isinstance(sent, datetime):
        values['twilio_sent_at'] = sent.astimezone(timezone.utc).replace(tzinfo=None) if sent.tzinfo else sent
    count = segments(getattr(row, 'num_segments', None))
    if sms and count:
        values['twilio_num_segments'] = count
    amount, unit = str(getattr(row, 'price', None)), getattr(row, 'price_unit', None)
    if (re.fullmatch(r'[+-]?[0-9]{1,14}(?:\.[0-9]{1,14})?', amount)
            and isinstance(unit, str) and re.fullmatch('[A-Za-z]{3}', unit)):
        values['twilio_reported_price'] = '%s %s' % (amount, unit.upper())
    return values
