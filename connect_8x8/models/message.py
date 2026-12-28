# -*- coding: utf-8 -*-
import ast
import logging
import re
import uuid

from markupsafe import Markup
from psycopg2.extensions import TransactionRollbackError

from odoo import fields, models, api, SUPERUSER_ID
from odoo.exceptions import UserError, ValidationError

from odoo.addons.connect import compat
from odoo.addons.connect.models.settings import debug

from .utils import format_eightx8_debug_payload, to_e164

logger = logging.getLogger(__name__)

FAILED_STATUSES = ['rejected', 'undelivered', 'failed']
# Receipts can arrive out of order. A status never moves back.
STATUS_RANK = {
    'queued': 1, 'sent': 2, 'delivered': 3, 'undelivered': 3, 'rejected': 3,
    'failed': 3, 'read': 4,
}


class ConnectMessage(models.Model):
    _inherit = 'connect.message'

    eightx8_can_retry = fields.Boolean(compute='_compute_eightx8_can_retry')

    @api.depends('status', 'direction')
    @api.depends_context('uid')
    def _compute_eightx8_can_retry(self):
        try:
            selected = self.env['connect.settings']._get_message_provider()
        except UserError:
            selected = False
        for rec in self:
            # The core button covers the "failed" status.
            rec.eightx8_can_retry = (
                selected == '8x8' and rec.direction == 'outgoing'
                and rec.status in ('undelivered', 'rejected'))

    @api.model
    def _owned_message_addresses(self):
        numbers = self.env['connect.8x8.number'].sudo().with_context(active_test=False)
        return super()._owned_message_addresses() | set(numbers.search([]).mapped('phone_number'))

    # -- inbound -----------------------------------------------------------

    @api.model
    def _eightx8_address(self, value):
        """E.164, except for a sender name such as MyBank."""
        value = str(value or '').strip()
        return value if re.search(r'[^\W\d_]', value) else to_e164(value)

    @api.model
    def _eightx8_inbound_values(self, payload):
        return {
            'message_sid': payload.get('umid'),
            'from_number': self._eightx8_address(payload.get('source')),
            'to_number': self._eightx8_address(payload.get('destination')),
            'body': payload.get('body') or '',
            'num_media': 0,
            'message_type': 'sms',
            'status': 'received',
        }

    @api.private
    @api.model
    def eightx8_receive(self, event):
        """Process an 8x8 SMS webhook (inbound message or delivery receipt)."""
        # Let errors through: 8x8 sends the event again after a 4xx or 5xx.
        event_type = event.get('eventType') or ''
        payload = event.get('payload') or {}
        debug(self, 'On SMS webhook {}: {}'.format(
            event_type, format_eightx8_debug_payload(payload)))
        if event_type == 'inbound_message_received':
            self._eightx8_receive_inbound(payload)
        elif event_type == 'outbound_message_status_changed':
            self._eightx8_receive_status(payload)
        return ''

    @api.model
    def _eightx8_receive_inbound(self, payload):
        if payload.get('umid') and self.sudo().search_count(
                [('message_sid', '=', payload['umid'])]):
            # 8x8 retries deliveries; the same message must not appear twice.
            return False
        values = self._eightx8_inbound_values(payload)
        from_number = values.get('from_number')
        to_number = values.get('to_number')
        Partner = self.env['res.partner']
        found = Partner._find_partners_by_number(from_number)
        # Thread on the last message exchanged with this correspondent.
        last_message = self.env['connect.message'].search([
            ('from_number', '=', to_number),
            ('to_number', '=', from_number),
        ], order='create_date desc', limit=1)
        # Several contacts can share the number. The one written to replies.
        partner = ((found & last_message.sudo().partner)
                   or Partner._select_partner_by_number(found, from_number))
        if partner:
            values['partner'] = partner.id
        target_msg = last_message
        valid_target = False
        if (target_msg and target_msg.res_id
                # A ledger message has no chatter and is no destination.
                and target_msg.res_model != self._name
                and target_msg.res_model in self.env):
            target_rec = self.env[target_msg.res_model].sudo().browse(
                target_msg.res_id)
            if target_rec.exists():
                values.update({
                    'res_model': target_msg.res_model,
                    'res_id': target_msg.res_id,
                })
                valid_target = True
        message = self.env['connect.message'].sudo().create(values)
        if not valid_target:
            # The last message may have been sent without a document.
            target_msg = message
            # Admin-only configuration read on behalf of the webhook user.
            config = self.env['connect.8x8.message_configuration'].sudo().search(
                [('number.phone_number', '=', to_number)], limit=1)
            dest_model = (config.destination
                          if config and config.destination else 'res.partner')
            defaults = {}
            if config and config.default_values:
                try:
                    defaults = dict(ast.literal_eval(config.default_values or '{}'))
                except Exception as e:
                    logger.error('Invalid default data: %s\n%s',
                                 config.default_values, e)
            if dest_model in self.env:
                try:
                    with self.env.cr.savepoint():
                        new_rec = self.env[dest_model].with_context(
                            mail_create_nosubscribe=True
                        ).sudo().create_record_from_message(
                            message, default_values=defaults)
                        links = {'res_model': dest_model, 'res_id': new_rec.id}
                        if dest_model == 'res.partner' and not partner:
                            links['partner'] = new_rec.id
                        message.write(links)
                    partner = partner or message.partner
                except TransactionRollbackError:
                    raise
                except Exception as e:
                    logger.warning(
                        'create_record_from_message failed for %s: %s',
                        dest_model, e)
            else:
                logger.warning('Destination model %s not found', dest_model)
        if target_msg.res_model and target_msg.res_id:
            obj = self.env[target_msg.res_model].with_user(
                SUPERUSER_ID).browse(target_msg.res_id)
            if obj.exists() and hasattr(obj, 'message_post'):
                body = Markup(
                    "<div class='d-flex flex-row px-1'>"
                    "<span class='px-1'>{}</span></div>").format(
                        values.get('body') or '')
                link = Markup(
                    '<small><a href="/web#id={}&model=connect.message'
                    '&view_type=form">Message</a></small>').format(message.id)
                kwargs = {
                    'body': body + link,
                    'subtype_id': self.env.ref('mail.mt_comment').id,
                    'message_type': message.message_type,
                }
                if partner:
                    kwargs['author_id'] = partner.id
                try:
                    # A failed post must not lose the received message.
                    with self.env.cr.savepoint():
                        chatter = obj.with_context(
                            mail_create_nosubscribe=True).message_post(**kwargs)
                        chatter.connect_message = message
                except TransactionRollbackError:
                    raise
                except Exception:
                    logger.exception('Cannot post 8x8 message %s:', message.id)
                self.env['connect.settings'].connect_reload_view(
                    target_msg.res_model)
        return message

    @api.model
    def _eightx8_receive_status(self, payload):
        status = payload.get('status') or {}
        state = (status.get('state') or '').lower()
        umid = payload.get('umid')
        message = self.env['connect.message'].sudo().search(
            [('message_sid', '=', umid)], limit=1) if umid else False
        if not message and payload.get('clientMessageId'):
            message = self.env['connect.message'].sudo().search(
                [('message_sid', '=', payload['clientMessageId'])], limit=1)
        if not message or not state:
            return False
        if STATUS_RANK.get(state, 1) < STATUS_RANK.get(message.status, 0):
            return message
        vals = {'status': state, 'has_error': False,
                'error_code': False, 'error_message': False}
        if state in FAILED_STATUSES:
            vals.update({
                'has_error': True,
                'error_code': str(status.get('errorCode') or status.get('detail') or ''),
                'error_message': status.get('errorMessage') or status.get('detail') or '',
            })
        message.write(vals)
        return message

    # -- outbound ----------------------------------------------------------

    @api.model
    def _eightx8_linked_record(self, res_model, res_id):
        """Record that gets the note and the customer's next replies."""
        if not res_model or not res_id or res_model not in self.env:
            # The module owning the record may be uninstalled.
            return None, None
        record = self.env[res_model].browse(res_id).exists()
        compat.check_access(record, 'read')
        if not record:
            return None, None
        if res_model != self._name:
            return res_model, res_id
        # Written from the form of a ledger message: continue on its record.
        for model, linked_id in [
                (record.res_model, record.res_id), ('res.partner', record.partner.id)]:
            if model and linked_id and model != self._name and model in self.env:
                linked = self.env[model].browse(linked_id).exists()
                if linked and compat.has_access(linked, 'read'):
                    return model, linked_id
        return None, None

    def send(self, recipient, body, res_id=None, res_model=None,
             outgoing_callerid=None, **kwargs):
        if self.env['connect.settings']._get_message_provider() != '8x8':
            return super().send(
                recipient, body, res_id=res_id, res_model=res_model,
                outgoing_callerid=outgoing_callerid, **kwargs)
        # Reachable over RPC, while the API key is read with sudo. Only Connect
        # users may send paid messages.
        compat.check_access(self, 'create')
        sender_user = self.env.user
        # The note is posted as superuser, so check the sender first.
        res_model, res_id = self._eightx8_linked_record(res_model, res_id)
        recipient = to_e164(recipient)
        Partner = self.env['res.partner']
        found = Partner._find_partners_by_number(recipient)
        # Several contacts can share the number. Keep the one written to.
        partner = (found.filtered(
            lambda rec: res_model == 'res.partner' and rec.id == res_id)
            or Partner._select_partner_by_number(found, recipient))
        sender = outgoing_callerid or self._eightx8_default_sender(sender_user)
        client_message_id = 'odoo-{}'.format(uuid.uuid4())
        response = self.eightx8_client_send(
            recipient, sender, body, client_message_id)
        status = response.get('status') or {}
        code = (status.get('code') or '').lower()
        if code == 'rejected':
            # Raising rolls the transaction back, so there is nothing to
            # record: surface the reason to the sender instead.
            raise ValidationError(
                'Unable to send the message: {}'.format(
                    status.get('description') or 'rejected by 8x8'))
        message_data = {
            'message_type': 'sms',
            'to_number': recipient,
            'from_number': sender,
            'body': body,
            'sender_user': sender_user.id,
            'res_id': res_id,
            'res_model': res_model,
            'status': 'queued' if code == 'queued' else (code or 'sent'),
            'partner': partner.id,
            'num_media': 0,
            'message_sid': response.get('umid') or client_message_id,
        }
        message = self.env['connect.message'].sudo().create(message_data)
        if res_model and res_id:
            try:
                # 8x8 has accepted the SMS. A failed note must not discard it,
                # and a replayed request would send it again.
                with self.env.cr.savepoint():
                    self._eightx8_post_note(message, res_model, res_id)
            except Exception:
                logger.exception('Cannot post 8x8 message %s:', message.id)
        return message

    def _eightx8_post_note(self, message, res_model, res_id):
        obj = self.env[res_model].with_user(SUPERUSER_ID).browse(res_id).exists()
        if not obj or not hasattr(obj, 'message_post'):
            return
        link = Markup(
            '<small><a href="/web#id={}&model=connect.message'
            '&view_type=form">Message</a></small>').format(message.id)
        chatter = obj.with_context(
            mail_create_nosubscribe=True).message_post(
                body=Markup('{}<br/>').format(message.body) + link,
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
        self.env['connect.settings'].connect_reload_view(res_model)

    @api.model
    def _eightx8_default_sender(self, user):
        """Sender for an SMS: the user's 8x8 caller ID, else the default
        SMS sender (alphanumeric or number), else the default caller ID."""
        number = user.connect_user.eightx8_outgoing_callerid
        if number:
            return number.number
        sender = self.env['connect.settings'].sudo().get_param('eightx8_sms_sender')
        if sender:
            return sender.strip()
        number = self.env['connect.8x8.outgoing_callerid'].sudo().get_default()
        if number:
            return number.number
        raise ValidationError(
            'Set a default SMS sender in the 8x8 settings or an outgoing '
            'caller ID first!')

    @api.private
    def eightx8_client_send(self, recipient, sender, body, client_message_id):
        settings = self.env['connect.settings']
        payload = {
            'source': sender,
            'destination': recipient,
            'text': body,
            'clientMessageId': client_message_id,
            'encoding': 'AUTO',
            'dlrCallbackUrl': settings.get_eightx8_webhook_url('sms/status'),
        }
        try:
            response = settings.eightx8_sms_request(
                'POST', 'messages', payload=payload) or {}
        except ValidationError:
            raise
        except Exception as e:
            logger.exception('Cannot send an 8x8 message:')
            raise ValidationError('Unable to send the message: {}'.format(e))
        if not response.get('umid'):
            raise ValidationError('The 8x8 API did not return a message ID.')
        logger.info('Message %s is queued at 8x8.', response['umid'])
        return response

    def action_retry(self):
        if (not any(rec.status in ['failed'] + FAILED_STATUSES for rec in self)
                or self.env['connect.settings']._get_message_provider() != '8x8'):
            return super().action_retry()
        self._check_retry_provider('8x8')
        for rec in self:
            if rec.status not in ['failed'] + FAILED_STATUSES:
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
                logger.exception('Retry send failed for message %s: %s', rec.id, e)
        return True
