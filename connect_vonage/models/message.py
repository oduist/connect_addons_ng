# -*- coding: utf-8 -*-
import ast
import json
import logging

from markupsafe import Markup
from psycopg2.extensions import TransactionRollbackError

from odoo import models, api, SUPERUSER_ID
from odoo.exceptions import AccessError, UserError, ValidationError

from vonage_messages import Sms

from odoo.addons.connect.compat import check_access
from odoo.addons.connect.models.settings import debug
from .settings import (
    MAX_EXTEN_LEN,
    debug_json,
    format_connect_response,
    lock_vonage_event,
    lock_vonage_webhook,
    to_e164,
    to_vonage_number,
)

logger = logging.getLogger(__name__)

MEDIA_CONTENT_TYPES = {
    'image': 'image/jpeg',
    'sticker': 'image/webp',
    'audio': 'audio/mpeg',
    'video': 'video/mp4',
    'vcard': 'text/vcard',
    'file': 'application/octet-stream',
}

STATUS_MAP = {
    'submitted': 'sent',
    'rejected': 'failed',
    'undeliverable': 'failed',
}
# Receipts can arrive out of order. A status never moves back.
STATUS_RANK = {'sent': 1, 'delivered': 2, 'failed': 2, 'read': 3}


class ConnectMessage(models.Model):
    _inherit = 'connect.message'

    @api.model
    def _owned_message_addresses(self):
        numbers = self.env['connect.vonage.number'].sudo().search([])
        callerids = self.env['connect.vonage.outgoing_callerid'].sudo().search([])
        return (super()._owned_message_addresses()
                | set(numbers.mapped('phone_number'))
                | set(callerids.mapped('number')))

    @api.model
    def _vonage_message_body(self, content_type, content):
        """Text of a message that carries an object instead of plain text."""
        if not isinstance(content, dict):
            return ''
        if content_type == 'location':
            parts = [content.get('name'), content.get('address'),
                     '{}, {}'.format(content.get('lat'), content.get('long'))]
            return '\n'.join(part for part in parts if part)
        # caption: media, title: reply, text: button, emoji: reaction.
        return next((content[key] for key in ('caption', 'title', 'text', 'emoji')
                     if content.get(key)), '')

    @api.model
    def get_vonage_message_values(self, params):
        """Map a Messages API v1 inbound webhook to connect.message vals."""
        channel = params.get('channel') or 'sms'
        message_type = 'WhatsApp' if channel == 'whatsapp' else channel
        content_type = params.get('message_type')
        content = params.get(content_type) if content_type else None
        values = {
            'message_sid': params.get('message_uuid'),
            'from_number': to_e164(params.get('from')),
            'to_number': to_e164(params.get('to')),
            'body': (params.get('text')
                     or self._vonage_message_body(content_type, content)),
            'status': 'received',
            'message_type': message_type,
        }
        if (content_type in MEDIA_CONTENT_TYPES and isinstance(content, dict)
                and content.get('url')):
            values.update({
                'num_media': 1,
                'media_url': content.get('url'),
                'media_content_type': MEDIA_CONTENT_TYPES[content_type],
            })
        return values

    @api.private
    @api.model
    def receive_vonage(self, params):
        message_uuid = params.get('message_uuid')
        if not message_uuid:
            logger.error('Inbound Vonage message has no message_uuid.')
            return False
        if not params.get('from') or not params.get('to'):
            logger.error('Inbound Vonage message %s has no sender or recipient.',
                         message_uuid)
            return False
        lock_vonage_webhook(self.env.cr, 'message', message_uuid)
        if self.sudo().search_count(
                [('message_sid', '=', message_uuid)], limit=1):
            return True
        # Let errors through: Vonage sends the webhook again after a failure.
        debug(self, 'Receive message: %s' % debug_json(params))
        values = self.get_vonage_message_values(params)
        from_number = values['from_number']
        to_number = values['to_number']
        # Determine parent and target for threading
        original_uuid = (params.get('context') or {}).get('message_uuid')
        parent_msg = self.env['connect.message']
        if original_uuid:
            parent_msg = parent_msg.search(
                [('message_sid', '=', original_uuid)], limit=1)
        target_msg = parent_msg or self.env['connect.message'].search(
            [('from_number', '=', to_number),
             ('to_number', '=', from_number)],
            order='create_date desc', limit=1)
        # Several contacts can share the number. The one written to replies.
        Partner = self.env['res.partner']
        found = Partner._find_partners_by_number(from_number)
        partner = ((found & target_msg.sudo().partner)
                   or Partner._select_partner_by_number(found, from_number))
        if partner:
            values['partner'] = partner.id
        if target_msg.res_id and target_msg.res_model in self.env:
            target_rec = self.env[target_msg.res_model].sudo().browse(
                target_msg.res_id)
            if target_rec.exists():
                values.update({
                    'res_model': target_msg.res_model,
                    'res_id': target_msg.res_id,
                })
        if parent_msg:
            values['parent_message'] = parent_msg.id
        message = self.env['connect.message'].sudo().create(values)
        if not message.res_id:
            self._vonage_route_message(message)
        if message.res_model and message.res_id:
            try:
                # A failed post must not lose the received message.
                with self.env.cr.savepoint():
                    self._vonage_post_received(message)
            except TransactionRollbackError:
                raise
            except Exception:
                logger.exception('Cannot post Vonage message %s:', message.id)
        return True

    @api.model
    def _vonage_route_message(self, message):
        """Link a new conversation to the configured destination record."""
        config = self.env['connect.vonage.message_configuration'].sudo().search(
            [('number.phone_number', '=', message.to_number)], limit=1)
        dest_model = config.destination or 'res.partner'
        if dest_model not in self.env:
            logger.warning('Destination model %s not found', dest_model)
            return
        defaults = {}
        try:
            defaults = dict(ast.literal_eval(config.default_values or '{}'))
        except Exception as e:
            logger.error(
                'Invalid default data: %s\n%s', config.default_values, e)
        try:
            with self.env.cr.savepoint():
                new_rec = self.env[dest_model].with_context(
                    mail_create_nosubscribe=True,
                ).sudo().create_record_from_message(
                    message, default_values=defaults)
                links = {'res_model': dest_model, 'res_id': new_rec.id}
                if dest_model == 'res.partner' and not message.partner:
                    links['partner'] = new_rec.id
                message.write(links)
        except TransactionRollbackError:
            raise
        except Exception as e:
            logger.warning(
                'create_record_from_message failed for %s: %s', dest_model, e)

    @api.model
    def _vonage_post_received(self, message):
        obj = self.env[message.res_model].with_user(
            SUPERUSER_ID).browse(message.res_id)
        if not hasattr(obj, 'message_post'):
            return
        # Odoo makes links of all URLs in an SMS body, up to the next space.
        # Keep the markup away from them and add the media after the post.
        # Other types keep the media in the post, so that emails include it.
        is_sms = message.message_type != 'WhatsApp'
        media = Markup('<div>{}</div>').format(
            Markup(message.media_widget or '')) if message.media_url else Markup()
        body = Markup(
            "<div class='d-flex flex-row px-1'>"
            "<span class='px-1'>{} </span></div>").format(message.body or '')
        link = Markup(
            '<small><a href="/web#id={}&model=connect.message'
            '&view_type=form">Message</a></small>').format(message.id)
        kwargs = {
            'body': body + link + (Markup() if is_sms else media),
            'subtype_id': self.env.ref('mail.mt_comment').id,
            # Chatter has no type for the other channels, such as mms.
            'message_type': 'sms' if is_sms else 'WhatsApp',
        }
        if message.partner:
            kwargs['author_id'] = message.partner.id
        chatter = obj.with_context(
            mail_create_nosubscribe=True).message_post(**kwargs)
        chatter.connect_message = message
        if is_sms and media:
            chatter.body += media
        self.env['connect.settings'].connect_reload_view(message.res_model)

    @api.private
    @api.model
    def vonage_update_message_status(self, params):
        self = self.sudo()
        debug(self, 'Message status: %s' % json.dumps(params, indent=2))
        message_uuid = params.get('message_uuid')
        message = self.search(
            [('message_sid', '=', message_uuid)], limit=1) if message_uuid else self
        if not message:
            logger.warning('Status for unknown message %s', message_uuid)
            return False
        raw_status = params.get('status')
        if not raw_status:
            return False
        status = STATUS_MAP.get(raw_status, raw_status)
        if STATUS_RANK.get(status, 1) < STATUS_RANK.get(message.status, 0):
            return True
        vals = {'status': status, 'has_error': False,
                'error_code': False, 'error_message': False}
        if status == 'failed':
            # Vonage sends the numeric code in title and the text in detail.
            error = params.get('error') or {}
            title = str(error.get('title') or '')
            vals.update({
                'has_error': True,
                'error_code': (title if title.isdigit()
                               else str(error.get('type') or raw_status)),
                'error_message': error.get('detail') or title or raw_status,
            })
        message.write(vals)
        return True

    def send(self, recipient, body, res_id=None, res_model=None,
             outgoing_callerid=None, **kwargs):
        if self.env['connect.settings']._get_message_provider() != 'vonage':
            return super().send(
                recipient, body, res_id=res_id, res_model=res_model,
                outgoing_callerid=outgoing_callerid, **kwargs)
        sender_user = self.env.user
        if not self.env.su and not sender_user.has_group('connect.group_user'):
            raise AccessError('Only Connect users can send Vonage messages.')
        if res_model and res_id:
            # The note is posted as superuser, so check the sender first.
            check_access(self.env[res_model].browse(res_id).exists(), 'read')
        # The ledger keeps E.164: replies are matched on the exact number.
        digits = to_vonage_number(recipient) or ''
        if digits.startswith('0'):
            recipient = self.env['connect.settings']._vonage_dial_number(
                digits, self.env['res.partner'])
        elif len(digits) > MAX_EXTEN_LEN:
            # This also drops the zero of +44 (0)20.
            recipient = self.env['connect.settings']._vonage_dial_number(
                '+' + digits, self.env['res.partner'])
        else:
            recipient = to_e164(digits)
        if outgoing_callerid:
            sender = outgoing_callerid
        else:
            number = sender_user.connect_user.vonage_outgoing_callerid
            if not number:
                raise ValidationError(
                    'You dont have an outgoing callerid number!')
            sender = number.number
        client = self.env['connect.settings'].vonage_get_client()
        try:
            response = client.messages.send(Sms(
                to=to_vonage_number(recipient),
                from_=to_vonage_number(sender),
                text=body,
            ))
        except Exception as e:
            logger.exception('Vonage message send error:')
            raise ValidationError(format_connect_response(e))
        lock_vonage_event(self.env.cr, response.message_uuid)
        Partner = self.env['res.partner']
        found = Partner._find_partners_by_number(recipient)
        # Several contacts can share the number. Keep the one written to.
        partner = (found.filtered(
            lambda rec: res_model == 'res.partner' and rec.id == res_id)
            or Partner._select_partner_by_number(found, recipient))
        message_data = {
            'message_type': 'sms',
            'message_sid': response.message_uuid,
            'from_number': sender,
            'to_number': recipient,
            'body': body,
            'sender_user': sender_user.id,
            'partner': partner.id,
            'res_id': res_id,
            'res_model': res_model,
            'status': 'sent',
        }
        message = self.env['connect.message'].sudo().create(message_data)
        if res_model and res_id:
            try:
                # Vonage has accepted the SMS. A failed note must not discard
                # it, and a replayed request would send it again.
                with self.env.cr.savepoint():
                    self._vonage_post_sent(message)
            except Exception:
                logger.exception('Cannot post Vonage message %s:', message.id)
        return message

    @api.model
    def _vonage_post_sent(self, message):
        obj = self.env[message.res_model].with_user(
            SUPERUSER_ID).browse(message.res_id).exists()
        if not obj or not hasattr(obj, 'message_post'):
            return
        link = Markup(
            '<small><a href="/web#id={}&model=connect.message'
            '&view_type=form">Message</a></small>').format(message.id)
        chatter = obj.with_context(mail_create_nosubscribe=True).message_post(
            # The space ends a URL, which Odoo turns into a link.
            body=Markup('{} <br/>{}').format(message.body or '', link),
            subtype_id=self.env.ref('mail.mt_note').id,
            message_type=message.message_type,
            author_id=message.sender_user.partner_id.id)
        self.env['mail.notification'].sudo().create([{
            'author_id': chatter.author_id.id,
            'mail_message_id': chatter.id,
            'res_partner_id': chatter.author_id.id,
            'sms_number': message.from_number,
            'notification_type': message.message_type,
            'is_read': True,
            'notification_status': 'ready',
        }])
        self.env['connect.settings'].connect_reload_view(message.res_model)

    def action_retry(self):
        if (not any(rec.status == 'failed' for rec in self)
                or self.env['connect.settings']._get_message_provider() != 'vonage'):
            return super().action_retry()
        self._check_retry_provider('vonage')
        for rec in self:
            if rec.status != 'failed':
                continue
            try:
                self.env['connect.message'].send(
                    recipient=rec.to_number,
                    body=rec.body or '',
                    res_id=rec.res_id or None,
                    res_model=rec.res_model or None,
                    outgoing_callerid=rec.from_number or None,
                )
            except UserError:
                raise
            except Exception as e:
                logger.exception(
                    'Retry send failed for message %s: %s', rec.id, e)
        return True
