"""Bounded SDK calls shared by the Twilio adapters."""

import re
from urllib.parse import urljoin, urlsplit

from odoo import SUPERUSER_ID
from odoo.exceptions import AccessError, UserError, ValidationError
from twilio.base.exceptions import TwilioRestException


def require_admin(records, operation='write'):
    if records.env.uid != SUPERUSER_ID and not records.env.user.has_group('connect.group_admin'):
        raise AccessError('Only a Connect administrator can perform this Twilio operation.')
    records.check_access(operation)


def valid_sid(value, prefix):
    return isinstance(value, str) and bool(re.fullmatch(prefix + r'[0-9a-fA-F]{32}', value))


def account_sid(env):
    sid = env['connect.settings'].get_param('account_sid')
    if not sid:
        raise ValidationError('Configure the Twilio Account SID first.')
    return sid


def callback_url(env, path, *, edge=True, base=None):
    """Only build callbacks on the administrator's public Odoo origin."""
    settings = env['connect.settings'].sudo()
    base = base or settings.get_param('api_url')
    parsed = urlsplit(base or '')
    if (parsed.scheme != 'https' or not parsed.hostname or parsed.username is not None
            or parsed.query or parsed.fragment):
        raise ValidationError('Configure a public HTTPS Connect URL without credentials, query or fragment.')
    url = urljoin(base.rstrip('/') + '/', 'twilio/webhook/' + path)
    if edge:
        url += '#e=' + (settings.get_param('twilio_edge') or 'ashburn')
    return url


def verified_callbacks(env):
    settings = env['connect.settings'].sudo()
    if not settings.get_param('twilio_verify_requests') or not settings.get_param('auth_token'):
        raise ValidationError('Configure the account Auth Token and enable Twilio request verification.')


def request(label, operation, *, allow_missing=False, **kwargs):
    """Never interpolate SDK exceptions, URLs or Twilio response text into logs or RPCs."""
    try:
        return operation(**kwargs)
    except TwilioRestException as exc:
        if allow_missing and exc.status == 404 and str(exc.code) == '20404':
            return None
        code = str(exc.code or exc.status)
        if not code.isdecimal():
            code = 'API error'
    except UserError:
        raise
    except Exception as exc:
        code = type(exc).__name__
    raise UserError('Twilio could not confirm %s (%s). Check the remote state before retrying.'
                    % (label, code)) from None


def reload_form():
    return {'type': 'ir.actions.client', 'tag': 'reload'}
