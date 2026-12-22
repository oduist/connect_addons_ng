import ast
import json
import logging
from urllib.parse import urljoin

from markupsafe import Markup
from twilio.twiml.messaging_response import MessagingResponse

from odoo import api, fields, models
from odoo.exceptions import AccessError, ValidationError

from .message_event import ERRORS, ORDER, TERMINAL

_logger = logging.getLogger(__name__)


class ConnectMessage(models.Model):
    _inherit = 'connect.message'

    message_sid = fields.Char('Message SID')
    account_sid = fields.Char('Account SID', readonly=True)
    messaging_service_sid = fields.Char('Messaging Service SID', readonly=True)
    twilio_content_sid = fields.Char('Content SID', readonly=True)
    twilio_content_variables = fields.Text('Content variables', readonly=True)
    twilio_external_user_id = fields.Char('External user ID', readonly=True)
    twilio_parent_external_user_id = fields.Char('Parent external user ID', readonly=True)
    twilio_call_request = fields.Boolean(readonly=True)
    twilio_call_permission = fields.Selection([
        ('unknown', 'Not requested'), ('accepted', 'Allowed'),
        ('rejected', 'Declined'), ('expired', 'Expired'),
    ], string='WhatsApp calling', compute='_compute_call_permission')

    @api.depends('account_sid', 'direction', 'from_number', 'to_number', 'message_type')
    def _compute_call_permission(self):
        for msg in self:
            state = False
            if msg.account_sid and msg.message_type == 'WhatsApp':
                pair = (msg.from_number, msg.to_number)
                if msg.direction == 'incoming':
                    pair = pair[::-1]
                state = self.env['connect.twilio.whatsapp.permission']._state(msg.account_sid, *pair)
            msg.twilio_call_permission = state

    @api.model
    def _owned_message_addresses(self):
        numbers = self.env['connect.twilio.number'].sudo().with_context(active_test=False)
        senders = self.env['connect.whatsapp_sender'].sudo().with_context(active_test=False)
        return (super()._owned_message_addresses()
                | set(numbers.search([]).mapped('phone_number'))
                | set(senders.search([]).mapped('number')))

    @api.model
    def receive(self, params):
        if not self.env.su and self.env.user != self.env.ref('connect.user_connect_webhook'):
            raise AccessError('Only the webhook can receive provider messages.')
        return self._receive_twilio(params)

    @api.model
    def _receive_twilio(self, params, verified=False):
        response = str(MessagingResponse())
        account = params.get('AccountSid')
        sid = params.get('MessageSid') or params.get('SmsSid')
        if not account or account != self.env['connect.settings'].get_param('account_sid') or not sid:
            return response
        events = self.env['connect.twilio.message.event'].sudo()
        if (params.get('MessageStatus') or params.get('SmsStatus')) != 'received':
            events._ingest(params)
            return response
        sender = params.get('From') or ''
        recipient = params.get('To') or ''
        if not sender or not recipient:
            return response
        event = events._claim(account, sid, 'received')
        if not event:
            return response
        event.processed = True
        messages = self.sudo()
        if messages.search_count([('message_sid', '=', sid), ('account_sid', 'in', [False, account])]):
            return response
        whatsapp = sender.startswith('whatsapp:')
        values = self.get_receive_message_values(params)
        values.update(message_sid=sid, account_sid=account, status='received',
                      messaging_service_sid=params.get('MessagingServiceSid'))
        if whatsapp:
            sender = sender.removeprefix('whatsapp:')
            recipient = recipient.removeprefix('whatsapp:')
            values.update(message_type='WhatsApp', from_number=sender, to_number=recipient,
                          twilio_external_user_id=params.get('ExternalUserId'),
                          twilio_parent_external_user_id=params.get('ParentExternalUserId'))
        # A BSUID is scoped to the business. Never turn its digits into a phone number.
        opaque = whatsapp and not sender.startswith('+')
        if not opaque:
            values['partner'] = self.env['res.partner'].get_partner_by_number(sender).id
        domain = [('account_sid', '=', account), ('direction', '=', 'outgoing'),
                  ('from_number', '=', recipient), ('to_number', '=', sender),
                  ('message_type', 'in', ['WhatsApp'] if whatsapp else ['sms', 'mms'])]
        original_sid = next((v for k, v in params.items() if k.lower() == 'originalrepliedmessagesid'), None)
        if original_sid:
            previous = messages.search(domain + [('message_sid', '=', original_sid)], limit=1)
            values['parent_message'] = previous.id
        else:
            previous = messages.search(domain, order='id desc', limit=1)
        if (previous.res_model in self.env and previous.res_id
                and self.env[previous.res_model].sudo().browse(previous.res_id).exists()):
            values.update(res_model=previous.res_model, res_id=previous.res_id)
        message = messages.create(values)
        if verified and whatsapp:
            self.env['connect.twilio.whatsapp.permission'].sudo()._record_reply(message, params)
        if not message.res_id and not opaque:
            message._twilio_route_inbound()
        message._twilio_post()
        return response

    def _twilio_route_inbound(self):
        config = self.env['connect.twilio.message_configuration'].search(
            [('number.phone_number', '=', self.to_number)], limit=1)
        model = config.destination or 'res.partner'
        if model not in self.env:
            return
        try:
            with self.env.cr.savepoint():
                defaults = dict(ast.literal_eval(config.default_values or '{}'))
                target = self.env[model].with_context(mail_create_nosubscribe=True).create_record_from_message(
                    self, default_values=defaults)
                self.write({'res_model': model, 'res_id': target.id})
        except Exception:
            _logger.warning('Could not route Twilio message %s to %s', self.id, model)

    def _twilio_post(self, note=None):
        """A missing discussion thread must not roll back an accepted send."""
        if not self.res_model or not self.res_id or self.res_model not in self.env:
            return
        try:
            with self.env.cr.savepoint():
                obj = self.env[self.res_model].browse(self.res_id).exists()
                if not obj or not hasattr(obj, 'message_post'):
                    return
                incoming = self.direction == 'incoming'
                author = self.partner if incoming else self.sender_user.partner_id
                body = Markup('<div>%s</div>') % (note or self.body or '')
                if not note and self.media_url:
                    body += Markup(self.media_widget or '')
                body += Markup('<small><a href="/web#id=%s&amp;model=connect.message&amp;view_type=form">'
                               'Message</a></small>') % self.id
                kind = 'WhatsApp' if self.message_type == 'WhatsApp' else 'sms'
                chatter = obj.with_context(mail_create_nosubscribe=True).message_post(
                    body=body, subtype_xmlid='mail.mt_comment' if incoming else 'mail.mt_note',
                    message_type=kind, author_id=(self.env.ref('connect.user_connect_webhook').partner_id.id
                                                 if note else author.id))
                chatter.connect_message = self
                if not incoming and not note:
                    self.env['mail.notification'].create({
                        'author_id': author.id, 'mail_message_id': chatter.id,
                        'res_partner_id': author.id, 'sms_number': self.from_number,
                        'notification_type': kind, 'is_read': True, 'notification_status': 'ready',
                    })
                self.env['connect.settings'].connect_reload_view(self.res_model)
        except Exception:
            _logger.warning('Could not post Twilio message %s to chatter', self.id)

    def _apply_twilio_status(self, status, code, detail):
        self.ensure_one()
        current = self.status
        if (current in TERMINAL or (current == 'delivered' and status != 'read')
                or (status in ORDER and ORDER[status] <= ORDER.get(current, 0))):
            return
        failed = status in ERRORS
        self.write({'status': status, 'has_error': failed,
                    'error_code': code if failed else False, 'error_message': detail if failed else False})
        if self.message_type == 'WhatsApp' and (failed or status == 'read'):
            self._twilio_post('WhatsApp delivery failed.' if failed else 'WhatsApp message read.')
        self.env['connect.settings'].connect_reload_view('connect.message')

    def send(self, recipient, body, res_id=None, res_model=None, outgoing_callerid=None, **kwargs):
        if self.env['connect.settings']._get_message_provider() != 'twilio':
            return super().send(recipient, body, res_id=res_id, res_model=res_model,
                                outgoing_callerid=outgoing_callerid, **kwargs)
        if kwargs.get('whatsapp'):
            senders = self.env['connect.whatsapp_sender']
            sender = (senders.search([('number', '=', outgoing_callerid)], limit=1)
                      if outgoing_callerid else senders.get_default_sender())
            if not sender:
                raise ValidationError('The WhatsApp sender is unavailable.')
            return sender.send_whatsapp(recipient, body, res_model=res_model, res_id=res_id,
                                        content_sid=kwargs.get('content_sid'),
                                        content_variables=kwargs.get('content_variables'))
        sender = outgoing_callerid or self.env.user.connect_user.twilio_outgoing_callerid.number
        if not sender:
            raise ValidationError('Select an outgoing caller ID first.')
        return self._twilio_send(recipient, sender, body, res_model, res_id)

    @api.model
    def _twilio_send(self, recipient, sender, body, res_model, res_id, whatsapp=False,
                     content_sid=None, content_variables=None, call_request=False):
        self.check_access('create')
        if res_model and res_id:
            self.env[res_model].browse(res_id).check_access('write')
        settings = self.env['connect.settings']
        callback = urljoin(settings.get_param('api_url') or '', 'twilio/webhook/message_status')
        edge = settings.get_param('twilio_edge')
        callback += '#' + ('e=%s&' % edge if edge else '') + 'rp=ct,rt,5xx&rc=2'
        prefix = 'whatsapp:' if whatsapp else ''
        payload = {'to': prefix + recipient, 'from_': prefix + sender, 'status_callback': callback}
        if content_sid:
            payload['content_sid'] = content_sid
            if content_variables:
                try:
                    variables = json.loads(content_variables)
                except (TypeError, ValueError) as exc:
                    raise ValidationError('Enter the template variables as a JSON object.') from exc
                if not isinstance(variables, dict):
                    raise ValidationError('Enter the template variables as a JSON object.')
                if variables:
                    payload['content_variables'] = content_variables
        else:
            payload['body'] = body
        partner = (self.env['res.partner'].get_partner_by_number(recipient)
                   if not whatsapp or recipient.startswith('+') else self.env['res.partner'])
        client = settings.get_client()
        try:
            sent = client.messages.create(**payload)
        except Exception as exc:
            code = getattr(exc, 'code', None) or type(exc).__name__
            raise ValidationError('Twilio did not confirm the send (%s). Check the log in Twilio before retrying.'
                                  % code) from None
        if not sent or not sent.sid:
            raise ValidationError('No Twilio message SID. Check Twilio before retrying.')
        status = getattr(sent, 'status', None) or 'queued'
        message = self.sudo().create({
            'message_type': 'WhatsApp' if whatsapp else 'sms',
            'to_number': recipient, 'from_number': sender, 'body': body,
            'sender_user': self.env.uid, 'partner': partner.id,
            'res_model': res_model, 'res_id': res_id,
            'account_sid': sent.account_sid or settings.get_param('account_sid'),
            'messaging_service_sid': getattr(sent, 'messaging_service_sid', False),
            'num_media': getattr(sent, 'num_media', 0) or 0, 'message_sid': sent.sid,
            'status': status, 'has_error': status in ERRORS or bool(getattr(sent, 'error_code', False)),
            'error_code': getattr(sent, 'error_code', False),
            'error_message': getattr(sent, 'error_message', False),
            'twilio_content_sid': content_sid, 'twilio_content_variables': content_variables,
            'twilio_call_request': call_request,
        })
        message._twilio_post()
        return message.with_env(self.env)

    def action_twilio_reply(self):
        self.ensure_one()
        self.check_access('read')
        if (self.message_type != 'WhatsApp' or self.direction != 'incoming' or not self.account_sid
                or self.account_sid != self.env['connect.settings'].get_param('account_sid')):
            raise ValidationError('Open an incoming WhatsApp message from the current Twilio account.')
        sender = self.env['connect.whatsapp_sender'].search([
            ('number', '=', self.to_number), ('no_sync', '=', False), ('status', '=', 'ONLINE')], limit=1)
        if not sender:
            raise ValidationError('The original WhatsApp sender is unavailable.')
        return {
            'type': 'ir.actions.act_window', 'name': 'Reply via WhatsApp',
            'res_model': 'connect.whatsapp_composer', 'view_mode': 'form', 'target': 'new',
            'context': {'default_phone': self.from_number, 'default_whatsapp_sender_id': sender.id,
                        'default_res_model': self.res_model, 'default_res_id': self.res_id},
        }

    def _check_retry_provider(self, provider):
        super()._check_retry_provider(provider)
        if provider and provider != 'twilio' and any(rec.account_sid or rec.messaging_service_sid for rec in self):
            raise ValidationError('Select the original messaging provider before retrying.')

    def action_retry(self):
        self.ensure_one()
        if self.status not in ERRORS or self.env['connect.settings']._get_message_provider() != 'twilio':
            return super().action_retry()
        self._check_retry_provider('twilio')
        account = self.env['connect.settings'].get_param('account_sid')
        if self.account_sid and account and self.account_sid != account:
            raise ValidationError('Select the original Twilio account before retrying.')
        if self.direction != 'outgoing' or (self.num_media and not self.twilio_content_sid):
            raise ValidationError('Only outgoing text and template messages can be retried here.')
        self.env['connect.message'].send(
            recipient=self.to_number, body=self.body or '', res_id=self.res_id or None,
            res_model=self.res_model or None, outgoing_callerid=self.from_number,
            whatsapp=self.message_type == 'WhatsApp', content_sid=self.twilio_content_sid,
            content_variables=self.twilio_content_variables)
        return True
