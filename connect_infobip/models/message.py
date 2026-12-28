# -*- coding: utf-8 -*-
import ast
import logging
import re

from markupsafe import Markup
from psycopg2.extensions import TransactionRollbackError

from odoo import models, api, fields, SUPERUSER_ID
from odoo.exceptions import UserError, ValidationError

from odoo.addons.connect.compat import check_access, has_access

logger = logging.getLogger(__name__)

FAILED_STATUSES = ['undeliverable', 'expired', 'rejected']

DLR_STATUS_MAP = {
    'accepted': 'sent',
    'pending': 'sent',
    'delivered': 'delivered',
    'undeliverable': 'undeliverable',
    'expired': 'expired',
    'rejected': 'rejected',
}

# Reports can arrive out of order. A final status never moves back.
STATUS_RANK = {
    'delivered': 2, 'undeliverable': 2, 'expired': 2, 'rejected': 2, 'read': 3,
}


class ConnectMessage(models.Model):
    _inherit = 'connect.message'

    infobip_bulk_id = fields.Char(readonly=True)
    infobip_can_retry = fields.Boolean(compute='_compute_infobip_can_retry')

    @api.depends('status', 'direction')
    @api.depends_context('uid')
    def _compute_infobip_can_retry(self):
        try:
            selected = self.env['connect.settings']._get_message_provider()
        except UserError:
            selected = False
        for rec in self:
            rec.infobip_can_retry = (
                selected == 'infobip' and rec.direction == 'outgoing'
                and rec.status in FAILED_STATUSES)

    @api.model
    def _owned_message_addresses(self):
        numbers = self.env['connect.infobip.number'].sudo().with_context(active_test=False)
        senders = self.env['connect.infobip.whatsapp_sender'].sudo().with_context(active_test=False)
        return (super()._owned_message_addresses()
                | set(numbers.search([]).mapped('phone_number'))
                | set(senders.search([]).mapped('number')))

    @api.model
    def _infobip_format_number(self, number):
        """Infobip carries MSISDNs without the + prefix; the ledger and the
        number models store E.164 with it."""
        if not number:
            return number
        number = str(number)
        if re.match(r'^[0-9]+$', number):
            return '+{}'.format(number)
        return number

    @api.model
    def _infobip_clean_number(self, number):
        """Drop the separators people type inside a phone number."""
        # Invisible direction marks come along with numbers copied from other apps.
        number = re.sub(
            r'[\u200e\u200f\u202a-\u202e\u2066-\u2069]', '', number or '').strip()
        if re.match(r'(\+|00)(?!\s*39)', number):
            # The zero of +44 (0)20 is dialed only inside the country. Italy
            # keeps it.
            number = number.replace('(0)', '')
        return re.sub(r'^00', '+', re.sub(r'[\s().-]', '', number))

    @api.model
    def _infobip_find_partner(self, number, preferred=None):
        """Contact with this number. Several contacts can share it: the
        preferred one, to whom or from whom we write, wins."""
        Partner = self.env['res.partner']
        found = Partner._find_partners_by_number(number)
        return (found & (preferred or Partner).sudo()
                )[:1] or Partner._select_partner_by_number(found, number)

    @api.model
    def _infobip_message_values(self, result):
        """Map one inbound SMS result to connect.message values."""
        return {
            'message_sid': result.get('messageId'),
            'from_number': self._infobip_format_number(result.get('from')),
            'to_number': self._infobip_format_number(result.get('to')),
            'body': result.get('cleanText') or result.get('text'),
            'num_media': 0,
            'status': 'received',
            'message_type': 'sms',
        }

    @api.model
    def _infobip_whatsapp_values(self, result):
        """Map one inbound WhatsApp result (typed message object)."""
        message = result.get('message') or {}
        # The link of a location opens a map or a page, not a file.
        is_location = message.get('type') == 'LOCATION'
        media_url = False if is_location else message.get('url')
        fallback = ''
        if is_location:
            fallback = ', '.join(str(message[key]) for key in (
                'name', 'address', 'latitude', 'longitude', 'url')
                if message.get(key) not in (None, ''))
        if not fallback and message.get('type') and not media_url:
            # Name the type, or the user sees an empty message.
            fallback = '[{}]'.format(message['type'])
        values = {
            'message_sid': result.get('messageId'),
            'from_number': self._infobip_format_number(result.get('from')),
            'to_number': self._infobip_format_number(result.get('to')),
            'body': (message.get('text') or message.get('caption')
                     # Button and list replies carry only a title.
                     or message.get('title') or message.get('emoji')
                     or fallback),
            'num_media': 0,
            'status': 'received',
            'message_type': 'WhatsApp',
        }
        if media_url:
            values.update({
                'media_url': media_url,
                'num_media': 1,
            })
        return values

    @api.model
    def _infobip_receive(self, event):
        """Process the inbound SMS webhook ({"results": [...]} envelope,
        Numbers API forward-to-HTTP)."""
        return self._infobip_apply_results(
            event, lambda result: self._infobip_dispatch_inbound(
                self._infobip_message_values(result)))

    @api.model
    def _infobip_receive_whatsapp(self, event):
        """Process each WhatsApp result independently of its siblings."""
        return self._infobip_apply_results(
            event, lambda result: self._infobip_dispatch_inbound(
                self._infobip_whatsapp_values(result)))

    @api.model
    def _infobip_apply_results(self, event, handler):
        for result in event.get('results') or []:
            try:
                with self.env.cr.savepoint():
                    handler(result)
            except TransactionRollbackError:
                # Odoo replays the request in a fresh transaction.
                raise
            except Exception:
                logger.exception('Error processing Infobip webhook result')
        return ''

    @api.model
    def _infobip_dispatch_inbound(self, values):
        """Thread an inbound message or route it to a configured record."""
        sid = values.get('message_sid')
        if sid:
            existing = self.sudo().search([
                ('message_sid', '=', sid),
                ('message_type', '=', values['message_type']),
                ('status', '=', 'received'),
            ], limit=1)
            if existing:
                return existing
        from_number = values.get('from_number')
        to_number = values.get('to_number')
        # Determine parent and target: thread on the last message
        # exchanged with this correspondent.
        last_message = self.env['connect.message'].search(
            [
                ('message_type', '=', values['message_type']),
                ('from_number', '=', to_number),
                ('to_number', '=', from_number),
            ],
            order='create_date desc',
            limit=1,
        )
        # The contact we wrote to is the one who replies.
        partner = self._infobip_find_partner(
            from_number, last_message.sudo().partner)
        if partner:
            values.update({'partner': partner.id})
        target_msg = last_message
        valid_target = False
        if (
            target_msg
            and target_msg.res_model
            and target_msg.res_id
            # A ledger message has no chatter and is no destination.
            and target_msg.res_model != self._name
            # The module owning the linked record may be uninstalled.
            and target_msg.res_model in self.env
        ):
            target_rec = (
                self.env[target_msg.res_model]
                .sudo()
                .browse(target_msg.res_id)
            )
            if target_rec.exists():
                values.update(
                    {
                        'res_model': target_msg.res_model,
                        'res_id': target_msg.res_id,
                    }
                )
                valid_target = True
            else:
                logger.warning(
                    'Target record %s(%s) does not exist anymore',
                    target_msg.res_model,
                    target_msg.res_id,
                )
                target_msg = False
        message = self.env['connect.message'].sudo().create(values)
        # Message destination handling
        if not valid_target:
            target_msg = message
            valid_target = True
            config = self.env[
                'connect.infobip.message_configuration'
            ].sudo().search(
                [('number.phone_number', '=', to_number)], limit=1
            )
            dest_model = (
                config.destination
                if config and config.destination
                else 'res.partner'
            )
            defaults = {}
            if config and config.default_values:
                try:
                    defaults = dict(
                        ast.literal_eval(
                            config.default_values or '{}'
                        )
                    )
                except Exception as e:
                    logger.error(
                        'Invalid default data: %s\n%s',
                        config.default_values,
                        e,
                    )
            if dest_model in self.env:
                try:
                    # A database error here must not lose the message.
                    with self.env.cr.savepoint():
                        new_rec = (
                            self.env[dest_model]
                            .with_context(
                                mail_create_nosubscribe=True
                            )
                            .sudo()
                            .create_record_from_message(
                                message, default_values=defaults
                            )
                        )
                        links = {
                            'res_model': dest_model,
                            'res_id': new_rec.id,
                        }
                        if dest_model == 'res.partner' and not partner:
                            links['partner'] = new_rec.id
                        message.write(links)
                    partner = partner or message.partner
                except TransactionRollbackError:
                    raise
                except Exception as e:
                    logger.warning(
                        'create_record_from_message failed for %s: %s',
                        dest_model,
                        e,
                    )
            else:
                logger.warning(
                    'Destination model %s not found', dest_model
                )
        # Add message to chatter
        if (
            valid_target
            and target_msg
            and target_msg.res_model
            and target_msg.res_id
        ):
            obj = (
                self.env[target_msg.res_model]
                .with_user(SUPERUSER_ID)
                .browse(target_msg.res_id)
            )
            if obj.exists() and hasattr(obj, 'message_post'):
                # The text comes from outside: format() escapes it. The space
                # ends a URL: Odoo makes links in an SMS body and would take
                # the markup after a query string into the link.
                body = Markup(
                    "<div class='d-flex flex-row px-1'>"
                    "<span class='px-1'>{} </span></div>"
                ).format(values.get('body') or '')
                if message.media_url:
                    body = Markup(
                        "<div class='d-flex flex-row'>"
                        "<span class='px-1'>{}</span>"
                        "<br/>{}</div>"
                    ).format(
                        values.get('body') or '',
                        # Built from escaped values by the core compute.
                        Markup(message.media_widget),
                    )
                kwargs = {
                    'body': body + self._infobip_message_link(message),
                    'subtype_id': self.env.ref('mail.mt_comment').id,
                    'message_type': message.message_type,
                }
                if partner:
                    kwargs.update({'author_id': partner.id})
                try:
                    # A failed post must not lose the received message.
                    with self.env.cr.savepoint():
                        chatter = obj.with_context(
                            mail_create_nosubscribe=True
                        ).message_post(**kwargs)
                        chatter.connect_message = message
                except TransactionRollbackError:
                    raise
                except Exception:
                    logger.exception(
                        'Cannot post Infobip message %s:', message.id)
                self.env[
                    'connect.settings'
                ].connect_reload_view(target_msg.res_model)
        return message

    @api.model
    def _infobip_message_link(self, message):
        return Markup(
            '<small><a href="/web#id={}&model=connect.message&view_type=form">'
            'Message</a></small>').format(message.id)

    @api.model
    def _infobip_process_delivery_report(self, event):
        """Unified SMS + WhatsApp delivery report handler. SMS reports
        arrive via the per-send notifyUrl; WhatsApp DLR forwarding is
        pointed at the same URL on the Infobip side (ADR-036)."""
        return self._infobip_apply_results(event, self._infobip_update_delivery)

    @api.model
    def _infobip_update_delivery(self, result):
        if not result.get('messageId'):
            return
        message = self.env['connect.message'].sudo().search([
            ('message_sid', '=', result.get('messageId')),
            ('status', '!=', 'received'),
        ], limit=1)
        if not message:
            return
        status_info = result.get('status') or {}
        group = (status_info.get('groupName') or '').lower()
        if not group:
            return
        status = DLR_STATUS_MAP.get(group, group)
        if STATUS_RANK.get(status, 1) < STATUS_RANK.get(message.status, 0):
            return
        repeated = message.status == status
        if group not in FAILED_STATUSES:
            message.write({
                'status': status, 'has_error': False,
                'error_code': False, 'error_message': False,
            })
            return
        error = result.get('error') or {}
        if error.get('id') == 0 or error.get('name') == 'NO_ERROR':
            # The reason is in the status when the handset reported none.
            error = {}
        message.write({
            'status': status,
            'error_code': str(error.get('id') or error.get('name')
                              or status_info.get('id') or ''),
            'error_message': (error.get('description')
                              or status_info.get('description')),
            'has_error': True,
        })
        # Mirror the Twilio status-callback UX: surface the
        # failure in the chatter of the related record.
        if (message.message_type == 'WhatsApp' and not repeated
                and message.res_model and message.res_id):
            connect_partner = self.env.ref(
                'connect.user_connect_webhook').partner_id
            sender = self.env['connect.infobip.whatsapp_sender'].search(
                [('number', '=', message.from_number)], limit=1)
            sender.chatter_post(
                message.res_model, message.res_id, connect_partner.id,
                'Failed to send this WhatsApp message')

    @api.model
    def _infobip_linked_record(self, res_model, res_id):
        """Record that gets the note and the customer's next replies."""
        if not res_model or not res_id or res_model not in self.env:
            # The module owning the record may be uninstalled.
            return None, None
        record = self.env[res_model].browse(res_id).exists()
        check_access(record, 'read')
        if not record:
            # The record may be deleted since the first message.
            return None, None
        if res_model != self._name:
            return res_model, res_id
        # Written from the form of a ledger message: continue on its record.
        for model, linked_id in [
                (record.res_model, record.res_id), ('res.partner', record.partner.id)]:
            if model and linked_id and model != self._name and model in self.env:
                linked = self.env[model].browse(linked_id).exists()
                if linked and has_access(linked, 'read'):
                    return model, linked_id
        return None, None

    def send(
        self,
        recipient,
        body,
        res_id=None,
        res_model=None,
        outgoing_callerid=None,
        **kwargs,
    ):
        if self.env['connect.settings']._get_message_provider() != 'infobip':
            return super().send(
                recipient, body, res_id=res_id, res_model=res_model,
                outgoing_callerid=outgoing_callerid, **kwargs)
        # Portal users can reach this method over RPC too.
        check_access(self.env['connect.message'], 'read')
        sender_user = self.env.user
        # The note is posted as superuser, so check the sender first.
        res_model, res_id = self._infobip_linked_record(res_model, res_id)
        recipient = self._infobip_clean_number(recipient)
        if not recipient.startswith('0'):
            # Replies arrive in international form and must match this number.
            recipient = self._infobip_format_number(recipient)
        message_data = {
            'message_type': 'sms',
            'to_number': recipient,
            'body': body,
            'sender_user': sender_user.id,
            'res_id': res_id,
            'res_model': res_model,
            'status': 'sent',
        }
        if outgoing_callerid:
            sender = outgoing_callerid
        else:
            number = sender_user.connect_user.infobip_outgoing_callerid
            if not number:
                raise ValidationError(
                    'You dont have an outgoing callerid number!'
                )
            sender = number.number
        result = self._infobip_client_send(recipient, sender, body)
        self._infobip_lock_sent(result['messageId'])
        partner = self._infobip_find_partner(
            recipient, self.env['res.partner'].browse(
                res_id if res_model == 'res.partner' else []))
        status_info = result.get('status') or {}
        group = (status_info.get('groupName') or '').lower()
        message_data.update(
            {
                'from_number': sender,
                'partner': partner.id,
                'message_sid': result.get('messageId'),
                'infobip_bulk_id': result.get('bulkId'),
            }
        )
        if group in FAILED_STATUSES:
            message_data.update(
                {
                    'status': DLR_STATUS_MAP.get(group, group),
                    'error_code': str(status_info.get('id') or ''),
                    'error_message': status_info.get('description'),
                    'has_error': True,
                }
            )
        message = self.env['connect.message'].sudo().create(message_data)
        # Add message to chatter
        if res_model and res_id:
            try:
                # Infobip has accepted the SMS. A failed note must not discard
                # it, or the user would send the same text again.
                with self.env.cr.savepoint():
                    self._infobip_post_note(message, res_model, res_id)
            except Exception:
                logger.exception('Cannot post Infobip message %s:', message.id)
        return message

    @api.model
    def _infobip_lock_sent(self, sid):
        """Let the delivery report wait until this message is committed.

        The webhook controller takes the same lock. Do not wait for it here:
        a deadlock would make Odoo send the message again.
        """
        self.env.cr.execute(
            'SELECT pg_try_advisory_xact_lock(hashtext(%s))', [str(sid)])

    def _infobip_post_note(self, message, res_model, res_id):
        obj = (
            self.env[res_model]
            .with_user(SUPERUSER_ID)
            .browse(res_id)
            .exists()
        )
        if not obj or not hasattr(obj, 'message_post'):
            return
        chatter = obj.with_context(
            mail_create_nosubscribe=True
        ).message_post(
            # The space ends a URL, which Odoo turns into a link.
            body=(Markup('{} <br/>').format(message.body or '')
                  + self._infobip_message_link(message)),
            subtype_id=self.env.ref('mail.mt_note').id,
            message_type=message.message_type,
            author_id=message.sender_user.partner_id.id,
        )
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

    def _infobip_client_send(self, recipient, sender, body):
        """Send one SMS via /sms/2/text/advanced. The per-message notifyUrl
        delivers DLRs without account-level subscription setup (ADR-036).
        Returns the first messages[] entry (with bulkId)."""
        Settings = self.env['connect.settings']
        payload = {
            'messages': [{
                # Infobip expects MSISDNs without the + prefix.
                'from': (sender or '').lstrip('+'),
                'destinations': [{'to': (recipient or '').lstrip('+')}],
                'text': body,
                'notifyUrl': Settings._get_infobip_webhook_url(
                    'message_status'),
                'notifyContentType': 'application/json',
                'intermediateReport': True,
            }]
        }
        response = Settings._infobip_api_request(
            'POST', '/sms/2/text/advanced', payload)
        messages = response.get('messages') or []
        result = dict(messages[0]) if messages else {}
        if not result.get('messageId'):
            raise ValidationError('The Infobip API did not return a message ID.')
        result['bulkId'] = response.get('bulkId')
        logger.info('Message %s is sent.', result['messageId'])
        return result

    def action_retry(self):
        if (not any(rec.status in ['failed'] + FAILED_STATUSES for rec in self)
                or self.env['connect.settings']._get_message_provider() != 'infobip'):
            return super().action_retry()
        self._check_retry_provider('infobip')
        for rec in self:
            if rec.status not in ['failed'] + FAILED_STATUSES:
                continue
            try:
                if rec.message_type == 'WhatsApp':
                    rec._infobip_retry_whatsapp()
                    continue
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
                    'Retry send failed for message %s: %s', rec.id, e
                )
        return True

    def _infobip_retry_whatsapp(self):
        """Repeat on WhatsApp: the sender may not be able to send SMS."""
        self.ensure_one()
        sender = self.env['connect.infobip.whatsapp_sender'].search(
            [('number', '=', self.from_number)], limit=1)
        if not sender:
            raise ValidationError(
                'The WhatsApp sender of this message is no longer available.')
        return sender.send_whatsapp(
            self.to_number, self.body or '',
            res_model=self.res_model or None, res_id=self.res_id or None)
