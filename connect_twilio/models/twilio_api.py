"""Bounded SDK calls shared by the Twilio adapters."""

from odoo.addons.connect.compat import check_access
import hashlib
import ipaddress
import json
import re
import time
from urllib.parse import parse_qs, urljoin, urlsplit

from odoo import SUPERUSER_ID
from odoo.exceptions import AccessError, UserError, ValidationError
from twilio.base import exceptions as twilio_errors
from twilio.base.exceptions import TwilioException, TwilioRestException
from twilio.http.http_client import TwilioHttpClient


# The SDK raises a separate class for RFC 9457 problem responses. Both carry
# the HTTP status and the Twilio code of a definite answer.
REST_ERRORS = tuple(filter(None, (
    TwilioRestException, getattr(twilio_errors, 'TwilioServiceException', None))))


def require_admin(records, operation='write'):
    if records.env.uid != SUPERUSER_ID and not records.env.user.has_group('connect.group_admin'):
        raise AccessError('Only a Connect administrator can perform this Twilio operation.')
    check_access(records, operation)


def valid_sid(value, prefix):
    return isinstance(value, str) and bool(re.fullmatch(prefix + r'[0-9a-fA-F]{32}', value))


def account_sid(env):
    sid = env['connect.settings'].get_param('account_sid')
    if not sid:
        raise ValidationError('Configure the Twilio Account SID first.')
    return sid


def message_fallback(env):
    settings = env['connect.settings']
    return settings.get_param('twilio_message_fallback_url') or settings.get_param('api_fallback_url')


def callback_url(env, path, *, edge=True, base=None):
    """Only build callbacks on the administrator's public Odoo origin."""
    settings = env['connect.settings'].sudo()
    base = base or settings.get_param('api_url')
    validate_origin(base)
    url = urljoin(base.rstrip('/') + '/', 'twilio/webhook/' + path)
    if edge:
        url += '#e=' + (settings.get_param('twilio_edge') or 'ashburn')
    return url


def verified_callbacks(env):
    settings = env['connect.settings'].sudo()
    mode = settings.get_param('twilio_signature_mode') or 'token'
    if (not settings.get_param('twilio_verify_requests')
            or mode != 'shared' and not settings.get_param('auth_token')
            or mode != 'token' and not (settings.get_param('twilio_webhook_key')
                                        and settings.get_param('twilio_webhook_secret'))):
        raise ValidationError('Enable Twilio verification and configure the selected webhook credentials.')


def refused(status):
    """Twilio answered and applied nothing. A 404 can also follow an earlier, lost deletion."""
    # The SDK copies the status of a problem response from its body, so it may not be a number.
    return isinstance(status, int) and 400 <= status < 500 and status not in (404, 408, 409)


def rejection(exc):
    """The code of a definite refusal, or None if the request may have been accepted."""
    return getattr(exc, 'twilio_rejection', None)


def request(label, operation, *, allow_missing=False, **kwargs):
    """Never interpolate SDK exceptions, URLs or Twilio response text into logs or RPCs."""
    definite = False
    try:
        return operation(**kwargs)
    except REST_ERRORS as exc:
        if allow_missing and exc.status == 404 and str(exc.code) == '20404':
            return None
        code = str(exc.code or exc.status)
        if not code.isdecimal():
            code = 'API error'
        definite = refused(exc.status)
    except TwilioException as exc:
        # Page.process_response raises a base exception carrying the HTTP
        # response. Keep only the numeric error identifier, never its body.
        code = 'API error'
        if len(exc.args) == 2:
            response = exc.args[1]
            status = getattr(response, 'status_code', None)
            if isinstance(status, int) and 400 <= status <= 599:
                code = str(status)
                try:
                    value = str(json.loads(response.text).get('code'))
                    if re.fullmatch(r'[0-9]{3,6}', value):
                        code = value
                except (TypeError, ValueError, AttributeError):
                    pass
    except UserError:
        raise
    except Exception as exc:
        code = type(exc).__name__
    error = UserError('Twilio could not confirm %s (%s). Check the remote state before retrying.' % (label, code))
    if definite:
        # The web client recognizes UserError by its exact class. Mark it instead of deriving another.
        error.twilio_rejection = code
    raise error from None


def reload_form():
    return {'type': 'ir.actions.client', 'tag': 'reload'}


class TwilioTransport(TwilioHttpClient):
    """The SDK can follow absolute next-page URLs. Never pass auth off Twilio HTTPS."""

    # The default client logs complete URLs, phone filters and response headers.
    # Limit this transport's output without changing other SDK users' log level.
    def log_request(self, kwargs):
        method = kwargs.get('method')
        if method in ('GET', 'POST', 'PUT', 'PATCH', 'DELETE'):
            self.logger.debug('Twilio REST %s', method)

    def log_response(self, status_code, response):
        if type(status_code) is int and 100 <= status_code < 600:
            self.logger.debug('Twilio REST status %s', status_code)

    @staticmethod
    def _port_write(method, parsed):
        if parsed.netloc != 'numbers.twilio.com' or parsed.query:
            return False
        if method == 'POST':
            return parsed.path == '/v1/Porting/PortIn'
        return method == 'DELETE' and bool(re.fullmatch(
            r'/v1/Porting/PortIn/KW[0-9a-fA-F]{32}(?:/PhoneNumber/PU[0-9a-fA-F]{32})?', parsed.path))

    @staticmethod
    def _bulk_export(method, parsed):
        if parsed.netloc != 'bulkexports.twilio.com' or parsed.query:
            return False
        root = r'/v1/Exports/(?:Messages|Calls|Conferences|Participants)'
        job = r'/v1/Exports/Jobs/JS[0-9a-fA-F]{32}'
        if method == 'DELETE':
            return bool(re.fullmatch(job, parsed.path))
        if method == 'POST':
            return bool(re.fullmatch(root + r'/(?:Configuration|Jobs)', parsed.path))
        return method == 'GET' and bool(re.fullmatch(
            job + '|' + root + r'(?:/(?:Configuration|Jobs|Days(?:/\d{4}-\d\d-\d\d)?))?', parsed.path))

    def request(self, method, url, **kwargs):
        try:
            parsed = urlsplit(url)
            valid = (parsed.scheme == 'https' and not parsed.fragment
                     and (parsed.netloc in ('pricing.twilio.com', 'lookups.twilio.com', 'numbers.twilio.com')
                          and method == 'GET'
                          or (parsed.netloc == 'events.twilio.com' and parsed.path.startswith('/v1/')
                              and method in ('GET', 'POST', 'DELETE'))
                          or self._bulk_export(method, parsed)
                          or self._port_write(method, parsed)
                          or re.fullmatch(r'(?:api|accounts|routes|messaging|content|voice|monitor|trunking|'
                                          r'conversations|insights)(?:\.[a-z0-9-]+){0,2}\.twilio\.com', parsed.netloc)))
        except ValueError:
            valid = False
        if not valid:
            raise ValidationError('Unexpected Twilio API URL.')
        kwargs['allow_redirects'] = False
        return super().request(method, url, **kwargs)


class JsonPayload(dict):
    """SDK JSON operations accept an object with to_dict. Omit unselected nested keys."""

    def to_dict(self):
        return dict(self)


def validate_origin(base):
    try:
        parsed = urlsplit(base or '')
        host = (parsed.hostname or '').lower()
        if (parsed.scheme != 'https' or not host or parsed.username is not None
                or parsed.query or parsed.fragment or parsed.port == 0
                or re.search(r'[\s\\?#]', base) or '..' in parsed.path.split('/')
                or host == 'localhost' or host.endswith(('.localhost', '.local'))):
            raise ValueError()
        try:
            ip = ipaddress.ip_address(host)
        except ValueError:
            if not re.fullmatch(r'(?:[a-z0-9][a-z0-9-]*\.)+[a-z][a-z0-9-]*', host):
                raise ValueError() from None
        else:
            if not ip.is_global:
                raise ValueError()
    except (TypeError, ValueError):
        raise ValidationError('Configure a public HTTPS Connect URL without credentials, query or fragment.') from None


def region(env):
    return env['connect.settings'].get_param('twilio_region') or 'us1'


def require_us1(env, feature):
    if region(env) != 'us1':
        raise ValidationError('%s is only enabled in Connect for US1. Check the Twilio region.' % feature)


def sms_client(settings):
    """Keep US1 Messages on the configured edge. Never fall back across regions."""
    selected = region(settings.env)
    if selected == 'ie1':
        return settings._twilio_client(ie_sms=True)
    if selected != 'us1':
        raise ValidationError('Twilio Messaging is not available in AU1. No request was sent.')
    return settings.get_client()


def messaging_client(settings, *, services=False):
    """Services also support IE1 SMS. Content, channels and links stay on US1."""
    if not services:
        require_us1(settings.env, 'WhatsApp, RCS, Content and link management')
    client = sms_client(settings)
    if client.region == 'us1':
        client.edge = client.region = None
    return client


def revision(*parts):
    return hashlib.sha256(json.dumps(parts, sort_keys=True, default=str).encode()).hexdigest()


def _paid_attempts(cr):
    """Rewind on full rollback, forget on commit, never share across cursors."""
    key = 'connect_twilio.paid_attempts'
    if key not in cr.postcommit.data:
        results = []

        def begin():
            cr.postcommit.data[key] = {'results': results, 'index': 0}
            # Odoo clears postcommit.data before prerollback runs. Arm the
            # next attempt after rollback, even if a retry fails before its
            # first paid operation. A commit clears both rollback hooks.
            cr.prerollback.add(lambda: cr.postrollback.add(begin))

        begin()
    return cr.postcommit.data[key]


def paid_request(env, operation, scope, payload, submit):
    """Keep synchronous receipts while Odoo retries the same SQL transaction."""
    settings = env['connect.settings']
    signature = revision(operation, env.uid, env.company.id, settings.get_param('account_sid'),
                         settings.get_param('twilio_region'), scope, payload)
    state = _paid_attempts(env.cr)
    slots, index = state['results'], state['index']
    state['index'] += 1
    if index < len(slots):
        previous, result = slots[index]
        if signature != previous or result is None:
            raise ValidationError('A previous Twilio request may have been accepted. Check Twilio before retrying.')
        return dict(result)
    # Reserve the position even if the SDK times out or returns invalid data.
    # Only callers returning normalized, scalar receipt fields may use this.
    slots.append((signature, None))
    result = submit()
    slots[index] = (signature, dict(result))
    return result


def read_pages(resource, label, *, deadline=None, page_size=50, max_items=1000, check_page=None, **filters):
    """Rebuild each page with the original SDK resource and filters, never a remote URL."""
    deadline = deadline or time.monotonic() + 30
    version = resource._version
    original = version.absolute_url(resource._uri)
    canonical = urlsplit(original)
    regional = urlsplit(version.domain.twilio.get_hostname(original))
    items, seen = [], set()
    page_args = {}
    for _index in range(20):
        if time.monotonic() >= deadline:
            raise UserError('Catalog read timed out. Select a smaller scope and preview again.')
        page = request(label, resource.page, page_size=page_size, **filters, **page_args)
        try:
            if check_page:
                check_page(page, _index)
            items.extend(page)
            following = page.next_page_url
            if len(items) > max_items:
                break
            if not following:
                return items
            parsed = urlsplit(urljoin(original, following))
            if (parsed.scheme != 'https' or parsed.netloc not in {canonical.netloc, regional.netloc}
                    or parsed.path != canonical.path or parsed.fragment):
                raise ValueError()
            query = parse_qs(parsed.query, max_num_fields=40)
            if any(len(query.get(key, ())) > 1 for key in ('Page', 'PageToken')):
                raise ValueError()
            number = query.get('Page', [''])[0]
            token = query.get('PageToken', [''])[0]
            cursor = token or number
            if not cursor or cursor in seen or len(cursor) > 2048 or number and not number.isdecimal():
                raise ValueError()
            seen.add(cursor)
            page_args = {}
            if number:
                page_args['page_number'] = int(number)
            if token:
                page_args['page_token'] = token
        except (TypeError, AttributeError, KeyError, ValueError):
            raise UserError('Invalid %s page. No changes were applied.' % label) from None
    raise UserError('The %s catalog exceeds the limit of 20 pages or %s records.' % (label, format(max_items, ',')))
