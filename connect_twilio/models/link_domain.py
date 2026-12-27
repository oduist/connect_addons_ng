"""Explicit management of an organization's Twilio Link Shortening domain."""

import os
import re
from datetime import timezone
from urllib.parse import urlsplit

from odoo import api, fields, models
from odoo.exceptions import AccessError, UserError, ValidationError

from .catalog import ADMIN
from .messaging_service import SERVICE, changes
from .routing import shown
from .twilio_api import (
    callback_url, messaging_client, request, revision, valid_sid, validate_origin,
)

LINK_OPTIONS = [
    ('configure', 'Configure domain redirects and click reporting'),
    ('associate', 'Attach this domain to the service'),
    ('detach', 'Detach this domain from the service'),
    ('managed', 'Request a Twilio-managed certificate'),
    ('upload', 'Upload a certificate from the server secret'),
    ('remove', 'Delete the customer-provided certificate'),
]
CONFIG = ('config_sid', 'fallback_url', 'callback_url', 'continue_on_failure', 'disable_https')
CERT = ('domain_name', 'certificate_sid', 'date_expires', 'managed', 'requesting', 'cert_in_validation')
RESET = {'link_domain_verified': False, 'link_config_revision': False, 'link_expires': False, 'link_report': False, 'link_checked': False}


def _pem(account, domain):
    """Only the server can supply a PEM. No PEM goes through a browser or database field."""
    from cryptography import x509
    from cryptography.hazmat.primitives import serialization
    from cryptography.exceptions import UnsupportedAlgorithm

    key = 'CONNECT_TWILIO_TLS_%s_%s' % (account, domain)
    pem = os.environ.get(key, '').strip().replace('\\n', '\n').replace('\r\n', '\n')
    if not pem or len(pem) > 65536 or not valid_sid(domain, 'DN') or not valid_sid(account, 'AC'):
        raise ValidationError('Configure the account and domain TLS secret on the Odoo server.')
    try:
        # Only the certificate chain followed by a single unencrypted PKCS#8 key.
        if not re.fullmatch(r'(?:-----BEGIN CERTIFICATE-----\n[A-Za-z0-9+/=\n]+-----END CERTIFICATE-----\n+)+'
                            r'-----BEGIN PRIVATE KEY-----\n[A-Za-z0-9+/=\n]+-----END PRIVATE KEY-----', pem):
            raise ValueError()
        chain, private = pem.split('-----BEGIN PRIVATE KEY-----')
        leaf = chain.split('-----END CERTIFICATE-----', 1)[0] + '-----END CERTIFICATE-----\n'
        certificate = x509.load_pem_x509_certificate(leaf.encode('ascii'))
        secret = serialization.load_pem_private_key(('-----BEGIN PRIVATE KEY-----' + private).encode('ascii'),
                                                   password=None)
        form = serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo
        if certificate.public_key().public_bytes(*form) != secret.public_key().public_bytes(*form):
            raise ValueError()
    except (ValueError, TypeError, UnsupportedAlgorithm):
        raise ValidationError('Check the certificate chain and its matching PKCS#8 private key.') from None
    return pem


def _utc(value):
    if value and value.tzinfo:
        return value.astimezone(timezone.utc).replace(tzinfo=None)
    return value


def _checked(row, domain, service=None):
    if (not row or not valid_sid(domain, 'DN') or row.domain_sid != domain
            or service and row.messaging_service_sid != service):
        raise UserError('Twilio returned a different link domain or service. Review the association.')
    return row


def _domain_client(client, account):
    # These responses omit AccountSid. Do not infer the owning account of an API key.
    if client.username != account:
        raise ValidationError('Use the active account Auth Token to verify a link domain.')
    return client.messaging


def _summary(row, keys):
    return {key: getattr(row, key, None) for key in keys} if row else {}


class LinkDomain:
    """One read-only comparison. Do not keep SDK objects or private URLs in Odoo."""

    def __init__(self, service, client):
        self.service = service
        self.api = _domain_client(client, service.account_sid)
        self.v1 = self.api.v1
        self.sid = service.sid
        association = request('link association', self.v1.linkshortening_messaging_service_domain_association(
            self.sid).fetch, allow_missing=True)
        self.attached = False
        if association:
            self.attached = _checked(association, association.domain_sid, self.sid).domain_sid
        self.domain = service.link_domain_sid or self.attached
        if not valid_sid(self.domain, 'DN'):
            raise ValidationError('Enter the DN SID of an onboarded domain or select an associated service.')
        if self.attached and self.attached != self.domain:
            raise ValidationError('Another domain is attached. Clear the DN field to read the current association.')
        self.config = self._fetch(self.v1.domain_config, 'link configuration', CONFIG)
        dns = request('domain DNS validation', self.v1.domain_validate_dns(self.domain).fetch)
        # Twilio documents this response without domain_sid. The request itself names the domain.
        if dns.domain_sid:
            _checked(dns, self.domain)
        self.dns = dns.is_valid is True
        self.cert = self._fetch(self.api.v2.domain_certs, 'domain certificate', CERT)
        self.by_service = {}
        if self.attached:
            ref = self.v1.domain_config_messaging_service(self.sid)
            row = request('service link configuration', ref.fetch, allow_missing=True)
            if row:
                self.by_service = _summary(_checked(row, self.domain, self.sid), CONFIG[:-1])
                if self.by_service != {key: self.config.get(key) for key in CONFIG[:-1]}:
                    raise UserError('The service and domain link configurations differ. Read again before proceeding.')
        self.expires = _utc(self.cert.get('date_expires'))
        self.cert_sid = self.cert.get('certificate_sid')
        if self.cert_sid and not valid_sid(self.cert_sid, 'CW'):
            raise UserError('Twilio returned an invalid certificate SID.')
        self.ready = bool(self.dns and self.cert_sid and self.expires and self.expires > fields.Datetime.now()
                          and self.config and self.config.get('disable_https') is False)
        self.inputs = (self.domain, self.attached, self.dns, self.config, self.by_service, self.cert)

    def _fetch(self, resource, label, keys, *, optional=True):
        row = request(label, resource(self.domain).fetch, allow_missing=optional)
        return _summary(_checked(row, self.domain), keys) if row else {}

    def report(self):
        domain = self.cert.get('domain_name') or ''
        try:
            hostname = urlsplit(domain if '://' in domain else '//' + domain).hostname
        except ValueError:
            hostname = None
        cert_state = self.cert.get('cert_in_validation') or {}
        lines = [
            'Domain   %s   %s' % (self.domain, hostname or ''),
            'Service   %s' % (self.sid if self.attached else 'Not attached'),
            'DNS   %s' % ('Valid' if self.dns else 'Needs attention'),
            'TLS   %s   %s' % (self.cert_sid or 'Not issued', self.expires or ''),
            'Management   %s' % ('Twilio' if self.cert.get('managed') else 'Customer'),
            'Fallback   %s' % shown('fallback_url', self.config.get('fallback_url')),
            'Click callback   %s' % shown('callback_url', self.config.get('callback_url')),
        ]
        if self.cert.get('requesting') or cert_state:
            lines.append('Certificate validation in progress. Read the domain again after validation.')
        if self.config:
            lines.append('On error   %s' % ('Use original links' if self.config.get('continue_on_failure')
                                            else 'Stop delivery'))
        return '\n'.join(lines)

    def values(self):
        verified = self.domain if self.attached and self.ready and self.by_service else False
        return {'link_domain_sid': self.domain, 'link_report': self.report(), 'link_checked': fields.Datetime.now(),
                'link_domain_verified': verified, 'link_expires': self.expires or False,
                'link_config_revision': revision(self.config) if verified else False}

    def _configuration(self):
        service = self.service
        desired = {'continue_on_failure': service.link_continue, 'disable_https': False}
        if service.link_fallback:
            validate_origin(service.link_fallback)
            desired['fallback_url'] = service.link_fallback
        if service.link_report_clicks:
            service._routing_allowed()
            desired['callback_url'] = callback_url(service.env, 'link_event', edge=False)
        if not self.config and 'fallback_url' not in desired:
            raise ValidationError('Enter a public HTTPS fallback for expired links.')
        delta = {key: value for key, value in desired.items() if self.config.get(key) != value}
        if not delta:
            return 'Twilio already has this link configuration.', self.inputs, None

        def publish():
            row = _checked(request('domain configuration', self.v1.domain_config(self.domain).update,
                                   **delta), self.domain)
            if any(getattr(row, k) != v for k, v in delta.items()):
                raise UserError('The returned configuration differs. Read the domain before retrying.')

        return changes(delta, self.config), (self.inputs, delta), publish

    def _association(self, attach):
        pair = self.v1.linkshortening_messaging_service(self.domain, self.sid)
        if attach:
            if self.attached or not self.ready:
                raise ValidationError('Use an unbound service and check DNS, HTTPS, configuration and certificate.')

            def associate():
                _checked(request('link domain association', pair.create), self.domain, self.sid)

            return 'Use this domain for shortened links on %s.' % self.sid, self.inputs, associate
        if not self.attached:
            raise ValidationError('No domain is attached to this service.')
        self.service._check_pending_messages()

        def detach():
            if not request('link domain removal', pair.delete):
                raise UserError('Read the domain association before retrying.')

        return 'Remove the domain association from %s.' % self.sid, self.inputs, detach

    def _certificate(self, action):
        service = self.service
        if self.cert.get('requesting') or self.cert.get('cert_in_validation'):
            raise UserError('Wait for the current certificate request to finish and read its status.')
        if action == 'managed':
            if self.cert_sid or not self.dns:
                raise UserError('Verify DNS before requesting a new certificate for a domain without one.')

            def managed():
                _checked(request('managed certificate', self.v1.request_managed_cert(self.domain).update),
                         self.domain)

            return 'Request a Twilio-managed TLS certificate.', self.inputs, managed
        if self.cert_sid and (self.cert.get('managed') is not False or self.cert_sid != service.link_confirm_cert):
            raise UserError('Enter the current customer-managed certificate SID before replacing or deleting it.')
        resource = self.v1.domain_certs(self.domain)
        if action == 'upload':
            if not self.dns:
                raise UserError('Verify DNS before supplying a certificate.')
            digest = revision(_pem(service.account_sid, self.domain))

            def upload():
                secret = _pem(service.account_sid, self.domain)
                if revision(secret) != digest:
                    raise UserError('The server secret changed. Review the upload again.')
                _checked(request('certificate upload', resource.update, tls_cert=secret), self.domain)

            return 'Submit the certificate chain and matching server key for validation.', (self.inputs, digest), upload
        if action != 'remove' or self.attached or not self.cert_sid:
            raise UserError('Only a detached domain with a customer-managed certificate is eligible for removal.')
        legacy = self._fetch(self.v1.domain_certs, 'certificate confirmation', CERT, optional=False)
        if legacy.get('certificate_sid') != self.cert_sid:
            raise UserError('The certificate changed. Check the domain again.')

        def remove():
            if not request('customer certificate deletion', resource.delete):
                raise UserError('Read the certificate status before retrying.')

        return 'Permanently remove certificate %s from %s.' % (self.cert_sid, self.domain), self.inputs, remove

    def plan(self):
        action = self.service.link_action
        if action == 'configure':
            report, inputs, apply = self._configuration()
        elif action in ('associate', 'detach'):
            report, inputs, apply = self._association(action == 'associate')
        else:
            report, inputs, apply = self._certificate(action)
        prefix = '%s\n%s' % (self.report(), report)
        if action not in ('associate', 'detach'):
            prefix += '\nThis domain may also serve other services and accounts in your organization.'
        return prefix, (action, inputs), apply


class LinkSettings(models.Model):
    _inherit = 'connect.settings'

    twilio_manage_links = fields.Boolean('Allow domain and certificate changes', groups=ADMIN)


class ServiceLinks(models.Model):
    _inherit = SERVICE

    operation = fields.Selection(selection_add=[('links', 'Short links and domain')], ondelete={'links': 'set default'})
    link_domain_sid = fields.Char('Domain SID', copy=False)
    link_action = fields.Selection(LINK_OPTIONS, 'Domain action', default='configure', required=True, copy=False)
    link_domain_verified = fields.Char('Verified domain', readonly=True, copy=False)
    link_config_revision = fields.Char(readonly=True, copy=False)
    link_report = fields.Text('Domain status', readonly=True, copy=False)
    link_checked = fields.Datetime('Domain checked', readonly=True, copy=False)
    link_expires = fields.Datetime('TLS expiration', readonly=True, copy=False)
    link_enabled = fields.Boolean('Offer shortening in the composers', copy=False)
    link_fallback = fields.Char('Fallback for expired links', copy=False)
    link_continue = fields.Boolean('Send original links on shortening failure', copy=False)
    link_report_clicks = fields.Boolean('Route link events to Connect', copy=False)
    link_confirm_cert = fields.Char('Confirm current certificate SID', copy=False)
    link_consent = fields.Boolean('I checked other uses of this domain in our organization', copy=False)

    def _protected_fields(self):
        return super()._protected_fields() | set(RESET)

    def write(self, vals):
        if 'link_domain_sid' in vals:
            if self._protected_fields().intersection(vals):
                raise AccessError('Read the domain to refresh its verified state.')
            if 'company_id' in vals:
                raise AccessError('The service company cannot be changed.')
            return self._save_service(dict(vals, **RESET, link_enabled=False, link_consent=False,
                                           link_confirm_cert=False))
        if 'link_action' in vals:
            vals = {'link_consent': False, 'link_confirm_cert': False, **vals}
        return super().write(vals)

    @api.constrains('link_domain_sid', 'link_enabled', 'link_domain_verified')
    def _check_link_state(self):
        for rec in self:
            if rec.link_domain_sid and not valid_sid(rec.link_domain_sid, 'DN'):
                raise ValidationError('Enter a valid DN domain SID.')
            if rec.link_enabled and not rec._shortening_ready():
                raise ValidationError('Read the associated domain and confirm DNS and HTTPS first.')

    def _shortening_ready(self):
        return bool(self.sid and self.link_config_revision and self.link_domain_verified
                    and self.link_domain_verified == self.link_domain_sid and self.link_expires and self.link_expires > fields.Datetime.now())

    def _clear_binding(self):
        self._save_service(dict(RESET, link_domain_sid=False, link_enabled=False, link_consent=False,
                                link_confirm_cert=False, link_fallback=False, link_report_clicks=False))
        return super()._clear_binding()

    def action_read_links(self):
        self._lock_service()
        if self.region != 'us1':
            raise ValidationError('Link Shortening is unavailable in this region.')
        client = self._check_service()
        self._remote(client)
        state = LinkDomain(self, client)
        data = state.values()
        if not data['link_domain_verified'] or data['link_config_revision'] != self.link_config_revision:
            data['link_enabled'] = False
        self._save_service(dict(data, link_confirm_cert=False, link_consent=False))
        return True

    def _service_plan(self, client, row):
        if self.operation != 'links':
            return super()._service_plan(client, row)
        if self.region != 'us1':
            raise ValidationError('Link Shortening is unavailable in this region.')
        if not row:
            raise ValidationError('Link a service first.')
        return LinkDomain(self, client).plan()

    def action_apply_service(self):
        if self.operation != 'links':
            return super().action_apply_service()
        self._confirm_review()
        if not self.env['connect.settings'].get_param('twilio_manage_links'):
            raise UserError('Enable domain changes in the Messaging Services settings.')
        if self.link_action not in ('associate', 'detach') and not self.link_consent:
            raise UserError('Confirm the organization-wide impact and review the change again.')
        super().action_apply_service()
        self._save_service(dict(RESET, link_enabled=False, link_confirm_cert=False, link_consent=False),
                           'Request accepted. Read the domain again to verify its status before enabling shortening.')
        return True

    def _shortening_domain(self, send_at=None):
        self.ensure_one()
        if not self.link_enabled or not self._shortening_ready():
            raise ValidationError('Check the verified link domain for this service.')
        if send_at and fields.Datetime.to_datetime(send_at) >= self.link_expires:
            raise ValidationError('Use a time before certificate expiry or refresh the renewed certificate.')
        api_ref = _domain_client(messaging_client(self.env['connect.settings']), self.account_sid)
        ref = api_ref.v1.domain_config_messaging_service(self.sid)
        domain = self.link_domain_verified
        current = _checked(request('short link verification', ref.fetch), domain, self.sid)
        # The per-service API omits disable_https. Check the full configuration too.
        full = _checked(request('short link settings', api_ref.v1.domain_config(domain).fetch), domain)
        if (revision(_summary(full, CONFIG)) != self.link_config_revision
                or _summary(current, CONFIG[:-1]) != _summary(full, CONFIG[:-1])):
            raise ValidationError('The link configuration changed. Ask an administrator to verify it again.')
        return domain
