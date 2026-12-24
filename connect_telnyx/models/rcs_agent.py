# -*- coding: utf-8 -*-
import logging
import re
from urllib.parse import quote

from markupsafe import Markup

from odoo import models, fields, api, release
from odoo.exceptions import UserError, ValidationError
if release.version_info[0] >= 19:
    from odoo.models import Constraint

from odoo.addons.connect.models.settings import debug
from .flow_graph import E164
from .message import sdk_receipt
from .settings import format_connect_response

logger = logging.getLogger(__name__)


class TelnyxRcsAgent(models.Model):
    """RCS agents provisioned in the Telnyx account (ADR-033).

    Agents are onboarded through Telnyx/Google RBM — Odoo only syncs
    them and sends messages on their behalf.
    """
    _name = 'connect.telnyx.rcs_agent'
    _description = 'Telnyx RCS Agent'
    _rec_name = 'agent_name'
    _order = 'agent_name'

    agent_id = fields.Char(string='Agent ID', required=True, readonly=True, index=True)
    agent_name = fields.Char(string='Name', readonly=True)
    enabled = fields.Boolean(readonly=True)
    profile_id = fields.Char(string='Messaging Profile ID', readonly=True)
    is_default = fields.Boolean(string='Default RCS Agent')

    if release.version_info[0] >= 19:
        _agent_id_unique = Constraint('UNIQUE(agent_id)', 'This RCS agent already exists!')
    else:
        _sql_constraints = [
            ('agent_id_unique', 'UNIQUE(agent_id)', 'This RCS agent already exists!'),
        ]

    @api.constrains('is_default')
    def _check_single_default(self):
        for rec in self:
            if rec.is_default:
                others = self.search([('is_default', '=', True), ('id', '!=', rec.id)], limit=1)
                if others:
                    raise ValidationError('Only one RCS agent can be marked as default.')

    @api.model
    def sync(self):
        settings = self.env['connect.settings']
        settings._telnyx_require_admin()
        items = settings._telnyx_inventory('messaging/rcs/agents', key='agent_id')
        for agent_id, item in items.items():
            vals = {
                'agent_id': agent_id,
                'agent_name': item.get('agent_name'),
                'enabled': item.get('enabled') is True,
                'profile_id': item.get('profile_id'),
            }
            rec = self.search([('agent_id', '=', agent_id)], limit=1)
            if rec:
                rec.write(vals)
            else:
                self.create([vals])
                debug(self, 'Created RCS agent {}'.format(agent_id))
        missing = self.search([('agent_id', 'not in', list(items))])
        linked = self.env['connect.telnyx.ai.messaging'].sudo().search([]).mapped('rcs_id')
        reserved = missing.filtered(lambda row: row.id in linked.ids)
        if reserved:
            reserved.write({'enabled': False})
            missing -= reserved
        if missing:
            debug(self, 'Removing missing RCS agents: {}'.format(
                ', '.join(missing.mapped('agent_id'))))
            missing.unlink()

    def action_sync(self):
        self.sync()
        return True

    @api.model
    def get_default_agent(self):
        default = self.search([('is_default', '=', True), ('enabled', '=', True)], limit=1)
        if default:
            return default
        return self.search([('enabled', '=', True)], limit=1)

    def _checked_route(self, recipient):
        self.ensure_one()
        self.check_access('read')
        self.env['connect.message'].check_access('create')
        if (not self.enabled or not isinstance(recipient, str) or not E164.fullmatch(recipient)
                or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9@._-]{0,255}', self.agent_id or '')):
            raise ValidationError('Choose an active RCS agent and a full international number.')
        self.env['connect.telnyx.ai.messaging']._check_manual_sender('rcs', self)
        settings = self.env['connect.settings'].sudo()
        profile = self.profile_id or settings.get_param('telnyx_messaging_profile_id')
        if not profile:
            raise ValidationError('Sync the RCS agent messaging profile first.')
        return profile

    def _check_fallback(self, recipient, sender):
        sid = self._checked_route(recipient)
        profile = self.env['connect.telnyx.sms.profile']._current()
        if (not profile or not profile.enabled or sid != profile.profile_sid or profile._private()
                or not any(n['number'] == sender and n['company'] == self.env.company.id
                           for n in profile.snapshot['attached'])):
            raise ValidationError('Use a verified SMS number from the same unmasked profile and company.')
        self.env['connect.telnyx.sms.consent']._check_send(recipient, sender, sid)
        settings = self.env['connect.settings'].sudo()
        settings._telnyx_check_binding()
        if profile._read_profile(settings, sid) != profile.snapshot:
            raise ValidationError('Refresh the SMS profile and review the fallback sender.')
        return sid

    def _device_mode(self, recipient, *, carousel=False):
        self._checked_route(recipient)
        settings = self.env['connect.settings'].sudo()
        settings._telnyx_check_binding()
        path = 'messaging/rcs/capabilities/%s/%s' % (quote(self.agent_id, safe=''), quote(recipient, safe=''))
        try:
            result = settings._telnyx_api_request('GET', path, timeout=6)
        except UserError:
            return 'unknown'
        data = result.get('data') if isinstance(result, dict) else None
        if (not isinstance(data, dict) or result.get('errors') or data.get('errors')
                or data.get('phone_number', recipient) != recipient
                or data.get('agent_id', self.agent_id) != self.agent_id):
            return 'unknown'
        flags, status = data.get('features'), data.get('status')
        if status == 'RCS is disabled or agent is not provisioned for the carrier' and not flags:
            return 'sms'
        if (status not in (None, 'Success') or not isinstance(flags, list)
                or not flags or not all(isinstance(item, str) and item for item in flags)):
            return 'unknown'
        if carousel:
            return 'carousel' if 'RICHCARD_CAROUSEL' in flags else 'text'
        return 'card' if 'RICHCARD_STANDALONE' in flags else 'text'

    def send_rcs(self, recipient, body, res_model=None, res_id=None,
                 raise_on_error=True, sms_fallback_from=None):
        """Send an RCS text message (with optional SMS fallback) and
        create connect.message + chatter.

        Args:
            recipient (str): E.164 phone.
            body (str): Message text.
            res_model / res_id: Optional record to post to chatter.
            raise_on_error (bool): Raise ValidationError on failures.
            sms_fallback_from (str): E.164 sender for the SMS fallback;
                no fallback is requested when empty.
        """
        self.ensure_one()
        profile_id = (self._check_fallback(recipient, sms_fallback_from) if sms_fallback_from
                      else self._checked_route(recipient))
        self.env['connect.message']._telnyx_message_document(res_model, res_id, require_write=True)
        # A lost response can follow acceptance. Do not replay a billable POST.
        client = self.env['connect.settings'].get_telnyx_client().with_options(max_retries=0)
        kwargs = {
            'agent_id': self.agent_id,
            'to': recipient,
            'messaging_profile_id': profile_id,
            'agent_message': {
                'content_message': {'text': body or ''},
            },
            'type': 'RCS',
        }
        if sms_fallback_from:
            kwargs['sms_fallback'] = {
                'from': sms_fallback_from,
                'text': body or '',
            }
        self.env['connect.telnyx.sms.dispatch']._reserve_wizard(self.env.context.get('telnyx_single'))
        try:
            response = client.messages.rcs.send(**kwargs)
            message = response.data
        except Exception as e:
            if raise_on_error:
                raise ValidationError('Unable to send RCS message: {}'.format(
                    format_connect_response(e)))
            logger.error('Unable to send RCS message to %s via %s: %s',
                         recipient, self.agent_id, e)
            return False
        message_sid = getattr(message, 'id', None) if message else None
        if not message_sid:
            if raise_on_error:
                raise ValidationError('RCS API did not return a message ID.')
            logger.error('RCS API did not return a message ID for recipient %s', recipient)
            return False

        try:
            receipt = sdk_receipt(message, 'RCS', self.agent_id, recipient, profile_id)
        except ValidationError:
            if raise_on_error:
                raise
            return False

        sender_user = self.env.user
        partner = self.env['res.partner'].get_partner_by_number(recipient)
        msg_vals = {
            'message_type': 'RCS',
            'to_number': recipient,
            'from_number': self.agent_id,
            'body': body,
            'sender_user': sender_user.id,
            'partner': partner.id if partner else False,
            'res_model': res_model,
            'res_id': res_id,
            **receipt,
            'message_sid': message_sid,
        }
        msg = self.env['connect.message'].with_context({}).sudo().create(msg_vals)

        if res_model and res_id:
            chatter_message = Markup("<div class='d-flex flex-row'>"
                                     "<p class='px-1'>{}</p></div>").format(body or '')
            self.chatter_post(res_model, res_id, self.env.user.partner_id.id, chatter_message)
        return msg

    @api.private
    def chatter_post(self, res_model, res_id, author, body):
        try:
            mt_note = self.env.ref('mail.mt_note').id
            obj = self.env[res_model].browse(res_id)
            if hasattr(obj, 'message_post'):
                chatter = obj.with_context(mail_create_nosubscribe=True).message_post(
                    body=body,
                    subtype_id=mt_note,
                    message_type='RCS',
                    author_id=author,
                )
                self.env['mail.notification'].with_context({}).sudo().create([{
                    'author_id': chatter.author_id.id,
                    'mail_message_id': chatter.id,
                    'res_partner_id': chatter.author_id.id,
                    'sms_number': self.agent_id,
                    'notification_type': 'RCS',
                    'is_read': True,
                    'notification_status': 'ready',
                }])
                self.env['connect.settings'].connect_reload_view(res_model)
        except Exception as e:
            logger.warning('Failed to post RCS chatter message on %s,%s: %s', res_model, res_id, e)
