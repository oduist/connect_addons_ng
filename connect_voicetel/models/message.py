# -*- coding: utf-8 -*-
import ast
import logging

from markupsafe import Markup
from psycopg2.extensions import TransactionRollbackError

from .settings import format_connect_response
from .voiceml_response import MessagingResponse

from odoo import models, fields, api, SUPERUSER_ID
from odoo.exceptions import ValidationError
from odoo.addons.connect.compat import check_access

logger = logging.getLogger(__name__)

FAILED_STATUSES = ('failed', 'undelivered')
FINAL_STATUSES = FAILED_STATUSES + ('delivered', 'read')


class ConnectMessage(models.Model):
    _inherit = 'connect.message'

    voicetel_account_sid = fields.Char('VoiceML Account SID')

    @api.model
    def _owned_message_addresses(self):
        numbers = self.env['connect.voicetel.number'].sudo()
        return super()._owned_message_addresses() | set(numbers.search([]).mapped('phone_number'))

    @api.private
    @api.model
    def voicetel_receive(self, params):
        """Store an inbound message or apply a delivery receipt.

        A message that cannot be stored raises, so that Odoo can replay the
        request and VoiceML can use the fallback URL. Acknowledging it would
        lose the message.
        """
        if params.get('AccountSid') != self.env[
            'connect.settings'
        ].sudo().get_param('voicetel_account_sid'):
            logger.warning(
                "Received VoiceML SMS webhook with incorrect AccountSid"
            )
        elif params.get('SmsStatus') == 'received':
            self._voicetel_receive_message(params)
        else:
            self._voicetel_update_message_status(params)
        return str(MessagingResponse())

    @api.model
    def _voicetel_receive_message(self, params):
        messages = self.env['connect.message']
        sid = params.get('MessageSid')
        logger.info('Received VoiceTel message %s', sid)
        # The fallback URL repeats a message whose first delivery timed out.
        if sid and messages.sudo().search_count(
                [('message_sid', '=', sid), ('direction', '=', 'incoming')]):
            return
        from_number = params.get('From')
        to_number = params.get('To')
        values = self.get_receive_message_values(params)
        values['message_type'] = 'sms'
        original_sid = next(
            (value for key, value in params.items()
             if str(key).lower() == 'originalrepliedmessagesid' and value),
            None,
        )
        previous = messages
        if original_sid:
            previous = messages.search(
                [('message_sid', '=', original_sid)], limit=1)
            if previous:
                values['parent_message'] = previous.id
        if not previous:
            previous = messages.search(
                [
                    ('from_number', '=', to_number),
                    ('to_number', '=', from_number),
                ],
                order='create_date desc',
                limit=1,
            )
        # Contacts can share a number. The answer comes from the one we wrote to.
        partners = self.env['res.partner']
        found = partners._find_partners_by_number(from_number)
        partner = ((found & previous.sudo().partner)
                   or partners._select_partner_by_number(found, from_number))
        if partner:
            values['partner'] = partner.id
        if previous._voicetel_has_target():
            values.update(
                {'res_model': previous.res_model, 'res_id': previous.res_id})
        message = messages.sudo().create(values)
        if not message.res_id:
            message._voicetel_route_inbound()
        message._voicetel_post_inbound()

    def _voicetel_has_target(self):
        """Whether the record this message is linked to still exists."""
        if not self.res_model or not self.res_id or self.res_model not in self.env:
            return False
        return bool(self.env[self.res_model].sudo().browse(self.res_id).exists())

    def _voicetel_route_inbound(self):
        """Create the record configured for the number and link it."""
        self.ensure_one()
        # sudo: the webhook user has no access to the routing configuration,
        # which is deliberately admin-only.
        config = self.env['connect.voicetel.message_configuration'].sudo().search(
            [('number.phone_number', '=', self.to_number)], limit=1)
        model = config.destination or 'res.partner'
        if model not in self.env:
            logger.warning('Destination model %s not found', model)
            return
        try:
            # A rejected default value must not lose the stored message.
            with self.env.cr.savepoint():
                defaults = dict(ast.literal_eval(config.default_values or '{}'))
                record = (
                    self.env[model]
                    .sudo()
                    .with_context(mail_create_nosubscribe=True)
                    .create_record_from_message(self, default_values=defaults)
                )
                links = {'res_model': model, 'res_id': record.id}
                if model == 'res.partner' and not self.partner:
                    links['partner'] = record.id
                self.write(links)
        except TransactionRollbackError:
            # Odoo replays the whole request in a fresh transaction.
            raise
        except Exception as e:
            logger.warning(
                'Could not route message %s to %s (%s)',
                self.id, model, type(e).__name__)

    def _voicetel_chatter_link(self):
        self.ensure_one()
        return Markup(
            '<small><a href="/web#id=%s&amp;model=connect.message&amp;view_type=form">'
            'Message</a></small>') % self.id

    def _voicetel_post_inbound(self):
        self.ensure_one()
        if not self._voicetel_has_target():
            return
        obj = self.env[self.res_model].with_user(SUPERUSER_ID).browse(self.res_id)
        if not hasattr(obj, 'message_post'):
            return
        # The text comes from an outside sender, so it is escaped here. Odoo
        # turns every address in an SMS note into a link that ends at the next
        # space: end the text with one, and hide the address of the media tag.
        # Markup.replace() would escape the entity, so work on a plain string.
        media = Markup(str(self.media_widget or '').replace('://', '&#58;//'))
        body = Markup(
            "<div class='d-flex flex-row px-1'><span class='px-1'>%s </span>%s</div>"
        ) % (self.body or '', media)
        kwargs = {
            'body': body + self._voicetel_chatter_link(),
            'subtype_id': self.env.ref('mail.mt_comment').id,
            'message_type': self.message_type,
        }
        if self.partner:
            kwargs['author_id'] = self.partner.id
        try:
            with self.env.cr.savepoint():
                chatter = obj.with_context(
                    mail_create_nosubscribe=True).message_post(**kwargs)
                chatter.connect_message = self
        except TransactionRollbackError:
            raise
        except Exception as e:
            logger.warning(
                'Could not post message %s to the chatter (%s)',
                self.id, type(e).__name__)
            return
        self.env['connect.settings'].connect_reload_view(self.res_model)

    @api.model
    def _voicetel_update_message_status(self, params):
        sid = params.get('MessageSid')
        status = params.get('MessageStatus') or params.get('SmsStatus')
        logger.info('Received VoiceTel message %s status %s', sid, status)
        # Without a SID the search would match every message that has none.
        if not sid or not status:
            return
        message = self.env['connect.message'].sudo().search(
            [('message_sid', '=', sid), ('status', '!=', 'received')])
        # Receipts can arrive out of order.
        message = message.filtered(
            lambda rec: rec.status not in FINAL_STATUSES or status in FINAL_STATUSES)
        values = {'status': status}
        if status in FAILED_STATUSES:
            values.update({
                'error_code': params.get('ErrorCode'),
                'has_error': True,
            })
            # VoiceML does not send ErrorMessage on status callbacks.
            if params.get('ErrorMessage'):
                values['error_message'] = params.get('ErrorMessage')
        message.write(values)

    def send(
        self,
        recipient,
        body,
        res_id=None,
        res_model=None,
        outgoing_callerid=None,
        **kwargs,
    ):
        if self.env['connect.settings']._get_message_provider() != 'voicetel':
            return super().send(
                recipient, body, res_id=res_id, res_model=res_model,
                outgoing_callerid=outgoing_callerid, **kwargs)
        # Reachable over RPC, while the API key and the default caller ID are
        # read with sudo. Only Connect users may send paid messages.
        check_access(self, 'create')
        sender_user = self.env.user
        record = None
        if res_model and res_id and res_model in self.env:
            record = self.env[res_model].browse(res_id).exists()
            # The chatter note below is posted as the superuser. Refuse a
            # record the sender cannot open before the message is paid for.
            check_access(record, 'read')
        sender = outgoing_callerid or sender_user.connect_user._voicetel_outgoing_number()
        if not sender:
            raise ValidationError(
                'Select an outgoing caller ID for the user or a default one first!')
        sent = self.voicetel_client_send(recipient, sender, body)
        partners = self.env['res.partner']
        found = partners._find_partners_by_number(recipient)
        # Contacts can share a number: prefer the one this record is about.
        # sudo: the sender may read the document but not its contact.
        linked = partners
        if record and res_model == 'res.partner':
            linked = record.sudo()
        elif record and record._fields.get('partner_id') \
                and record._fields['partner_id'].comodel_name == 'res.partner':
            linked = record.sudo().partner_id
        partner = ((found & linked)
                   or partners._select_partner_by_number(found, recipient))
        # sudo: the ledger keeps every accepted message, whoever sent it.
        message = self.env['connect.message'].sudo().create({
            'message_type': 'sms',
            'to_number': recipient,
            'body': body,
            'sender_user': sender_user.id,
            'res_id': res_id,
            'res_model': res_model,
            'status': 'sent',
            'voicetel_account_sid': sent.account_sid,
            'from_number': sender,
            'partner': partner.id,
            'num_media': sent.num_media,
            'message_sid': sent.sid,
        })
        if record and hasattr(record, 'message_post'):
            message._voicetel_post_outbound(record)

    def _voicetel_post_outbound(self, record):
        """Log a sent message. VoiceTel already accepted it, so an error here
        must not roll the receipt back and invite a second send."""
        self.ensure_one()
        author = self.sender_user.partner_id
        try:
            with self.env.cr.savepoint():
                chatter = record.with_user(SUPERUSER_ID).with_context(
                    mail_create_nosubscribe=True
                ).message_post(
                    # The space ends a link at the end of the text.
                    body=Markup('%s <br/>%s') % (
                        self.body or '', self._voicetel_chatter_link()),
                    subtype_id=self.env.ref('mail.mt_note').id,
                    message_type=self.message_type,
                    author_id=author.id,
                )
                self.env['mail.notification'].sudo().create({
                    'author_id': author.id,
                    'mail_message_id': chatter.id,
                    'res_partner_id': author.id,
                    'sms_number': self.from_number,
                    'notification_type': self.message_type,
                    'is_read': True,
                    'notification_status': 'ready',
                })
        except Exception as e:
            # A conflict is not re-raised: replaying the request would send
            # the message again.
            logger.warning(
                'Could not post message %s to the chatter (%s)',
                self.id, type(e).__name__)
            return
        self.env['connect.settings'].connect_reload_view(record._name)

    @api.private
    def voicetel_client_send(self, recipient, sender, body):
        settings = self.env['connect.settings'].sudo()
        client = settings.get_voicetel_client()
        try:
            message = client.messages.create(
                to=recipient,
                from_=sender,
                body=body,
                status_callback=settings.voicetel_webhook_url(
                    'voicetel/webhook/message'),
            )
        except Exception as e:
            logger.warning('VoiceML message request failed (%s)', type(e).__name__)
            raise ValidationError('VoiceTel could not send the message: {}'.format(
                format_connect_response(e))) from e
        if message.error_code:
            logger.warning(
                'VoiceML refused message %s: %s', message.sid, message.error_code)
            raise ValidationError('VoiceTel refused the message: {} {}'.format(
                message.error_code, message.error_message or '').strip())
        logger.info('Message %s is sent.', message.sid)
        return message

    def _check_retry_provider(self, provider):
        super()._check_retry_provider(provider)
        if provider and provider != 'voicetel' and any(rec.voicetel_account_sid for rec in self):
            raise ValidationError('Select the original messaging provider before retrying.')

    def action_retry(self):
        if not any(rec.status == 'failed' for rec in self):
            return super().action_retry()
        provider = self.env['connect.settings']._get_message_provider()
        if provider != 'voicetel':
            if any(rec.voicetel_account_sid for rec in self):
                self._check_retry_provider(provider)
            return super().action_retry()
        self._check_retry_provider('voicetel')
        for rec in self:
            if rec.status != 'failed':
                continue
            self.env['connect.message'].send(
                recipient=rec.to_number,
                body=rec.body or '',
                res_id=rec.res_id or None,
                res_model=rec.res_model or None,
                outgoing_callerid=rec.from_number or None,
            )
        return True
