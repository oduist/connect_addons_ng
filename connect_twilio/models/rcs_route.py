"""An explicit company route. Only Twilio chooses between RCS and fallback."""

import re
from typing import NamedTuple

from odoo import api, fields, models
from odoo.exceptions import AccessError, UserError, ValidationError

from .catalog import ADMIN
from .messaging_service import MEMBER, SERVICE
from .twilio_api import messaging_client, require_us1, revision, valid_sid, verified_callbacks
from .whatsapp import is_phone


def is_agent(value):
    return isinstance(value, str) and bool(re.fullmatch(r'rcs:[a-zA-Z0-9._@-]{1,255}', value))


def agents(rows):
    return sorted((m['sid'], m['address']) for m in rows if m['kind'] == 'channel'
                  and (m['channel_type'] or '').upper() == 'RCS' and is_agent(m['address']))


def fallback_member(member, media):
    if member['kind'] in ('alpha', 'destination'):
        return not media
    if member['kind'] not in ('phone', 'short'):
        return False
    caps = set((member['capabilities'] or '').split(', '))
    return ('MMS' in caps if media else 'SMS' in caps)


class RcsRoute(NamedTuple):
    sid: str
    label: str
    fallback: str
    senders: list
    digest: str


class RcsSettings(models.Model):
    _inherit = 'connect.settings'

    twilio_rcs_service_id = fields.Many2one(SERVICE, 'RCS with SMS or MMS fallback', company_dependent=True,
                                            groups=ADMIN, ondelete='restrict', copy=False)
    twilio_rcs_fallback_id = fields.Many2one(MEMBER, 'Fallback number', company_dependent=True, groups=ADMIN,
                                             ondelete='restrict', copy=False)
    twilio_rcs_typing = fields.Boolean('Allow RCS typing indicators', groups=ADMIN,
                                        company_dependent=True, copy=False)

    @api.onchange('twilio_rcs_service_id')
    def _onchange_rcs_service(self):
        if self.twilio_rcs_fallback_id.service_id != self.twilio_rcs_service_id:
            self.twilio_rcs_fallback_id = False
        if not self.twilio_rcs_service_id:
            self.twilio_rcs_typing = False

    @api.constrains('twilio_rcs_service_id', 'twilio_rcs_fallback_id', 'twilio_rcs_typing')
    def _check_rcs_service(self):
        for rec in self.sudo():
            if rec.twilio_rcs_service_id:
                require_us1(rec.env, 'RCS')
                rec.twilio_rcs_service_id._check_delivery_service(rec.env.company)
                rec.twilio_rcs_service_id._rcs_plan(rec.twilio_rcs_fallback_id)
            elif rec.twilio_rcs_fallback_id or rec.twilio_rcs_typing:
                raise ValidationError('Select an RCS service or clear the fallback number and typing option.')

    @api.model
    def _rcs_service(self, company):
        require_us1(self.env, 'RCS')
        settings = self.sudo().with_company(company)
        service = settings.get_param('twilio_rcs_service_id')
        if not service:
            raise ValidationError('Select an RCS Messaging Service for this company first.')
        service._check_delivery_service(company)
        return service

    @api.model
    def _rcs_route(self, company, *, media=False, live=False, expected=None):
        if company != self.env.company:
            raise ValidationError('Switch to the document company before choosing RCS.')
        if (not self.env.su and not self.env.user.has_group('connect.group_user')
                and not self.env.user.has_group(ADMIN)):
            raise AccessError('A Connect operator is required for RCS.')
        verified_callbacks(self.env)
        service = self._rcs_service(company)
        fixed = self.sudo().with_company(company).get_param('twilio_rcs_fallback_id')
        route = service._rcs_plan(fixed, media=media)
        if expected and expected != route.digest:
            raise ValidationError('The RCS service or sender selection changed. Open a new message.')
        if live:
            client = messaging_client(self)
            kinds = ['channel', 'phone'] if fixed else ['channel', 'phone', 'short', 'alpha', 'destination']
            # Compare the live pool with the reviewed selection. Never edit it in an operator request.
            rows = service._read_members(client, kinds)
            if service._rcs_plan(fixed, media=media, rows=rows) != route:
                raise ValidationError('RCS sender membership changed. Refresh the service pool before sending.')
        return route


class RcsService(models.Model):
    _inherit = SERVICE

    def _rcs_plan(self, fixed, *, media=False, rows=None):
        self.ensure_one()
        if rows is None:
            rows = self.sender_ids.filtered('present')
        senders = agents(rows)
        if not senders or len({addr for sid, addr in senders}) != len(senders):
            raise ValidationError('Refresh the service pool and check the RCS senders.')
        eligible = [r for r in rows if fallback_member(r, media)]
        if fixed:
            if (fixed.service_id != self or not fixed.present or fixed.kind != 'phone' or not is_phone(fixed.address)
                    or not any(r['sid'] == fixed.sid and r['address'] == fixed.address for r in eligible)):
                raise ValidationError('Check that the fallback phone supports this message in the same service.')
        elif not eligible:
            raise ValidationError('Check the service pool for an eligible SMS or MMS fallback sender.')
        binding = (fixed.sid, fixed.address) if fixed else False
        digest = revision(self.company_id.id, self.account_sid, self.region, self.sid, binding, senders)
        return RcsRoute(self.sid, self.friendly_name, fixed.address if fixed else False,
                        [addr for sid, addr in senders], digest)

    def _check_unused(self):
        super()._check_unused()
        settings = self.env['connect.settings'].sudo().with_company(self.company_id)
        if settings.get_param('twilio_rcs_service_id') == self:
            raise UserError('Remove this service from the RCS sending settings first.')

    def _check_pending_messages(self):
        super()._check_pending_messages()
        if self.operation == 'remove':
            settings = self.env['connect.settings'].sudo().with_company(self.company_id)
            if settings.get_param('twilio_rcs_service_id') == self:
                fixed = settings.get_param('twilio_rcs_fallback_id')
                self._rcs_plan(fixed, rows=self.sender_ids.filtered('present') - self.selected_sender)


class RcsIncomingService(models.Model):
    _inherit = 'connect.message'

    @api.model
    def _incoming_rcs_service(self, account, sid, agent):
        if not is_agent(agent) or sid and not valid_sid(sid, 'MG'):
            return self.env[SERVICE]
        region = self.env['connect.settings'].get_param('twilio_region') or 'us1'
        domain = [('kind', '=', 'channel'), ('present', '=', True), ('address', '=', agent),
                  ('service_id.account_sid', '=', account), ('service_id.region', '=', region)]
        if sid:
            domain.append(('service_id.sid', '=', sid))
        matches = self.env[MEMBER].sudo().search(domain, limit=2)
        if len(matches) != 1 or not agents(matches):
            return self.env[SERVICE]
        service = matches.service_id
        settings = self.env['connect.settings'].sudo().with_company(service.company_id)
        if settings.get_param('twilio_rcs_service_id') != service:
            return self.env[SERVICE]
        return service
