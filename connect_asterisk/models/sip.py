"""Managed SIP profile validation and serialization for Asterisk only."""
import re

from odoo import api, fields, models
from odoo.exceptions import ValidationError

from .pbx import ADMIN, TRUNK


TRANSPORTS = [('udp', 'UDP'), ('tcp', 'TCP'), ('tls', 'TLS')]
DTMF = [('rfc4733', 'RFC 4733'), ('auto', 'Automatic'), ('auto_info', 'Automatic or SIP INFO'),
        ('info', 'SIP INFO'), ('inband', 'In-band')]
MEDIA = [('no', 'RTP'), ('sdes', 'SRTP (SDES over TLS)')]
CODECS = ('ulaw', 'alaw', 'g722', 'gsm', 'opus')
CODEC_HELP = 'Comma-separated in priority order. Supported: ulaw, alaw, g722, gsm, opus.'
DID = [('request', 'Request URI'), ('to', 'To'), ('called', 'P-Called-Party-ID'),
       ('diversion', 'Diversion'), ('original', 'X-Original-To'), ('direct', 'X-DID (digits)')]
CALLER = [('network', 'Asterisk caller ID'), ('from', 'From'), ('pai', 'P-Asserted-Identity'),
          ('rpid', 'Remote-Party-ID'), ('direct', 'X-Caller-ID (digits)')]
PROFILE_FIELDS = ('pbx_proxy', 'pbx_proxy_port', 'pbx_codecs', 'pbx_dtmf', 'pbx_media',
                  'pbx_qualify', 'pbx_symmetric', 'pbx_rport', 'pbx_rewrite')


def _options(record, transport):
    if record.pbx_proxy and (not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9.-]{0,251}', record.pbx_proxy)
                             or transport == 'webrtc'):
        raise ValidationError('Use a proxy hostname or IPv4 address on a desk phone or provider.')
    if not 0 <= record.pbx_proxy_port <= 65535 or not 0 <= record.pbx_qualify <= 3600:
        raise ValidationError('Use a valid proxy port and a qualification interval of 0–3600 seconds.')
    codecs = [c.strip().lower() for c in (record.pbx_codecs or '').split(',')]
    if not set(codecs) <= set(CODECS) or len(codecs) != len(set(codecs)):
        raise ValidationError('Use unique codecs in preference order. ' + CODEC_HELP)
    if record.pbx_media == 'sdes' and transport != 'tls':
        raise ValidationError('Select TLS signaling before enabling SDES.')
    return dict(proxy=record.pbx_proxy or None, proxy_port=record.pbx_proxy_port or 0, codecs=codecs,
                dtmf=record.pbx_dtmf, media=record.pbx_media, qualify=record.pbx_qualify,
                rport=record.pbx_rport, symmetric=record.pbx_symmetric, rewrite=record.pbx_rewrite)


class Endpoint(models.Model):
    _inherit = 'connect.asterisk.endpoint'

    pbx_show = fields.Boolean(compute='_compute_pbx_show', groups=ADMIN)

    def _compute_pbx_show(self):
        self.pbx_show = bool(self.env['connect.settings'].sudo().get_param('asterisk_managed'))

    @api.onchange('asterisk_sip_transport')
    def _onchange_managed_transport(self):
        if self.asterisk_sip_transport != 'tls':
            self.pbx_media = 'no'
        if self.asterisk_sip_transport == 'webrtc':
            self.pbx_proxy = False
            self.pbx_proxy_port = 0

    pbx_proxy = fields.Char(string='Outbound proxy', groups=ADMIN)
    pbx_proxy_port = fields.Integer(string='Proxy port', groups=ADMIN, help='0 uses the transport default.')
    pbx_codecs = fields.Char(string='Codecs', default='ulaw,alaw', required=True, groups=ADMIN, help=CODEC_HELP)
    pbx_dtmf = fields.Selection(DTMF, string='DTMF', default='rfc4733', required=True, groups=ADMIN)
    pbx_media = fields.Selection(MEDIA, string='Media', default='no', required=True, groups=ADMIN)
    pbx_qualify = fields.Integer(string='Qualify every (s)', default=30, groups=ADMIN, help='0 disables SIP OPTIONS.')
    pbx_rport = fields.Boolean(string='Force rport', default=True, groups=ADMIN)
    pbx_symmetric = fields.Boolean(string='Symmetric RTP', default=True, groups=ADMIN)
    pbx_rewrite = fields.Boolean(string='Rewrite Contact', default=True, groups=ADMIN)

    @api.constrains('asterisk_sip_transport', *PROFILE_FIELDS)
    def _check_sip_profile(self):
        for rec in self.sudo():
            _options(rec, rec.asterisk_sip_transport)

    def _sip_options(self):
        return _options(self, self.asterisk_sip_transport)


class Trunk(models.Model):
    _inherit = TRUNK

    transport = fields.Selection(TRANSPORTS, default='udp', required=True)
    pbx_proxy = fields.Char(string='Outbound proxy', groups=ADMIN)
    pbx_proxy_port = fields.Integer(string='Proxy port', groups=ADMIN, help='0 uses the transport default.')
    pbx_codecs = fields.Char(string='Codecs', default='ulaw,alaw', required=True, groups=ADMIN, help=CODEC_HELP)
    pbx_dtmf = fields.Selection(DTMF, string='DTMF', default='rfc4733', required=True, groups=ADMIN)
    pbx_media = fields.Selection(MEDIA, string='Media', default='no', required=True, groups=ADMIN)
    pbx_qualify = fields.Integer(string='Qualify every (s)', default=60, groups=ADMIN, help='0 disables SIP OPTIONS.')
    pbx_rport = fields.Boolean(string='Force rport', default=True, groups=ADMIN)
    pbx_symmetric = fields.Boolean(string='Symmetric RTP', default=True, groups=ADMIN)
    pbx_rewrite = fields.Boolean(string='Rewrite Contact', default=False, groups=ADMIN)
    ingress_id = fields.Many2one(TRUNK, ondelete='restrict', string='Share inbound source with',
                                 domain=[('ingress_id', '=', False)],
                                 help='Use the primary provider for inbound signaling and DID extraction.')
    source_host = fields.Char(string='Inbound source', help='Defaults to the proxy or provider host.')
    did_source = fields.Selection(DID, required=True, default='request', string='DID from')
    caller_source = fields.Selection(CALLER, required=True, default='network', string='Caller ID from')
    did_strip = fields.Integer(string='Strip DID characters')
    did_prepend = fields.Char(string='Prepend to DID')
    caller_strip = fields.Integer(string='Strip caller characters')
    caller_prepend = fields.Char(string='Prepend to caller ID')

    @api.onchange('transport')
    def _onchange_transport(self):
        if self.transport == 'tls' and self.port == 5060:
            self.port = 5061
        elif self.transport in ('udp', 'tcp') and self.port == 5061:
            self.port = 5060
        if self.transport != 'tls':
            self.pbx_media = 'no'

    @api.constrains('transport', 'source_host', 'ingress_id', 'did_strip', 'caller_strip',
                    'did_prepend', 'caller_prepend', *PROFILE_FIELDS)
    def _check_sip_profile(self):
        for rec in self:
            _options(rec, rec.transport)
            if rec.source_host and not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9.-]{0,251}', rec.source_host):
                raise ValidationError('Enter an inbound hostname or IPv4 address without a port.')
            if rec.ingress_id and (rec.ingress_id == rec or rec.ingress_id.ingress_id):
                raise ValidationError('Choose a primary inbound provider. Do not chain shared sources.')
            if not all(0 <= n <= 20 for n in (rec.did_strip, rec.caller_strip)) or not all(
                    re.fullmatch(r'[+]?[0-9]{0,20}', v or '') for v in (rec.did_prepend, rec.caller_prepend)):
                raise ValidationError('Use 0–20 stripped characters and an optional + followed by digits.')

    def _inbound_host(self):
        return (self.source_host or self.pbx_proxy or self.host).lower().rstrip('.')

    def _export(self):
        data = super()._export()
        data.update(transport=self.transport, options=_options(self, self.transport),
                    ingress=self.ingress_id.id or None, source=self._inbound_host())
        if not self.ingress_id:
            data.update(did_source=self.did_source, caller_source=self.caller_source,
                        did_strip=self.did_strip, did_prepend=self.did_prepend or '',
                        caller_strip=self.caller_strip, caller_prepend=self.caller_prepend or '')
        return data

    def _check_ingress(self, routes):
        primary = {}
        for rec in self:
            if rec.ingress_id:
                if rec.ingress_id.ingress_id or rec.ingress_id not in self:
                    raise ValidationError('A shared inbound source must point to a primary provider.')
                continue
            host = rec._inbound_host()
            if host in primary:
                raise ValidationError(f'{host} is already an inbound source. Choose a shared inbound provider.')
            primary[host] = rec.id
        selected = {}
        for route in routes.filtered(lambda r: r.direction == 'in'):
            source = route.trunk_id.ingress_id or route.trunk_id
            key = (source.id, route.number_id.phone_number or '')
            if key in selected and selected[key] != route.trunk_id:
                raise ValidationError('Each DID or catch-all must belong to one provider per shared source.')
            selected[key] = route.trunk_id


class Settings(models.Model):
    _inherit = 'connect.settings'

    asterisk_tls_ready = fields.Boolean(string='SIP TLS listener ready', readonly=True, groups=ADMIN)
