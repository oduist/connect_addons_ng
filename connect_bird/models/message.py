# -*- coding: utf-8 -*-
from odoo.addons.connect.compat import check_access, oldest_unchecked_first
import ast
import logging
import re
from datetime import timedelta

from markupsafe import Markup
from psycopg2.extensions import TransactionRollbackError

from odoo import models, fields, api, SUPERUSER_ID, release
from odoo.exceptions import AccessError, ValidationError
from odoo.tools import config as odoo_config

from odoo.addons.connect.models.res_partner import format_number

logger = logging.getLogger(__name__)

# Normalize Bird message statuses to the core display vocabulary. Statuses
# not listed here are stored as-is (sent, delivered, ...).
BIRD_MESSAGE_STATUS_MAP = {
    'accepted': 'sent',
    'processing': 'sent',
    'undelivered': 'failed',
    'rejected': 'failed',
    'expired': 'failed',
}
BIRD_PENDING_STATUSES = ('sent', 'queued', 'scheduled')
BIRD_FAILED_STATUSES = ('undelivered', 'failed', 'rejected', 'expired')
# Receipts can arrive out of order. A status never moves back.
BIRD_STATUS_RANK = {
    'queued': 1, 'scheduled': 1, 'sent': 2, 'failed': 3, 'delivered': 4,
    'read': 5, 'received': 6,
}


class ConnectMessage(models.Model):
    _inherit = 'connect.message'

    bird_message_id = fields.Char('Bird Message ID', index=True, readonly=True)
    bird_number = fields.Many2one(
        'connect.bird.number', ondelete='set null', readonly=True)

    bird_template_sid = fields.Char(copy=False, readonly=True)
    bird_template_params = fields.Json(
        copy=False, readonly=True, groups='connect.group_admin')
    bird_status_only = fields.Boolean(
        copy=False, readonly=True, index=True, groups='connect.group_admin')
    bird_last_poll = fields.Datetime(copy=False, readonly=True)

    @api.depends('status', 'sender_user', 'bird_message_id')
    def _compute_direction(self):
        """A receipt can identify an outbound message even for a shared sender."""
        bird = self.filtered('bird_message_id')
        for rec in bird:
            rec.direction = 'incoming' if rec.status == 'received' else 'outgoing'
        if self - bird:
            super(ConnectMessage, self - bird)._compute_direction()

    @api.model
    def _check_bird_send(self, res_model, res_id):
        if not self.env.su and not self.env.user.has_group('connect.group_user'):
            raise AccessError('Only Connect users can send Bird messages.')
        if res_model and res_id:
            # The module that owns the target model may have been uninstalled.
            target = res_model in self.env and self.env[res_model].browse(res_id).exists()
            if not target:
                raise ValidationError('The target record no longer exists.')
            target.ensure_one()
            operation = getattr(target, '_mail_post_access', 'write')
            if release.version_info[0] >= 18:
                check_access(target, operation)
            else:
                target.check_access_rights(operation)
                target.check_access_rule(operation)

    @api.model
    def _map_bird_message_status(self, status):
        return BIRD_MESSAGE_STATUS_MAP.get(status, status)

    @api.model
    def _normalize_bird_status(self, status):
        """Flatten a status that may arrive as a plain string or object."""
        if isinstance(status, dict):
            status = (status.get('value') or status.get('state')
                      or status.get('status') or '')
        return self._map_bird_message_status(status or 'sent')

    @api.model
    def _bird_error_values(self, error, raw_status):
        if not isinstance(error, dict):
            error = {'message': str(error or '')}
        return {
            'has_error': True,
            'error_code': str(error.get('code') or ''),
            'error_message': (error.get('description') or error.get('message')
                              or raw_status),
        }

    @api.model
    def _format_bird_recipient(self, recipient, res_model=None, res_id=None):
        """E.164 where possible, so that replies match the sent message.

        A national number belongs to the country of the contact written to.
        """
        if re.search('[a-zA-Z]', recipient or ''):
            # A WhatsApp user or group ID.
            return recipient
        country = self.env.company.country_id
        if res_model == 'res.partner' and res_id:
            partner = self.env['res.partner'].browse(res_id)
            country = partner.country_id or partner.parent_id.country_id or country
        return format_number(self, recipient, country.code or None)

    @api.model
    def _get_bird_sender_number(self, outgoing_callerid=None, product='sms'):
        """Resolve the sender number, or None. Bird refuses its own text or
        template without ``from``, so the only capable number needs no
        default mark. Among several, a person has to choose.
        """
        Number = self.env['connect.bird.number']
        # An empty recordset explicitly selects the workspace sender on retry.
        if isinstance(outgoing_callerid, models.BaseModel):
            return outgoing_callerid or None
        if outgoing_callerid:
            number = Number.search([
                '|', ('number', '=', outgoing_callerid),
                ('sid', '=', outgoing_callerid),
            ], limit=1)
            if not number:
                raise ValidationError(
                    'No Bird number matches sender {}!'.format(
                        outgoing_callerid))
            return number
        user_number = self.env.user.connect_user.bird_message_number
        if (user_number and user_number.status != 'removed'
                and user_number.has_capability(product)):
            return user_number
        numbers = Number.search([('status', '!=', 'removed')]).filtered(
            lambda number: number.has_capability(product))
        return (numbers.filtered('is_default')[:1]
                or (numbers if len(numbers) == 1 else None))

    def send(self, recipient, body, res_id=None, res_model=None,
             outgoing_callerid=None, **kwargs):
        if self.env['connect.settings']._get_message_provider() != 'bird':
            return super().send(
                recipient, body, res_id=res_id, res_model=res_model,
                outgoing_callerid=outgoing_callerid, **kwargs)
        return self.send_bird(
            recipient, body, res_id=res_id, res_model=res_model,
            outgoing_callerid=outgoing_callerid)

    def send_bird(self, recipient, body, res_id=None, res_model=None,
                  outgoing_callerid=None):
        """Free-form SMS transport, callable directly (bypassing the
        provider dispatch) by the Bird composers.

        WhatsApp accepts only template sends on the platform (and
        free-form SMS may still be gated for the workspace) — the API
        error is surfaced to the user as is; templates go through
        send_bird_template().
        """
        self._check_bird_send(res_model, res_id)
        settings = self.env['connect.settings']
        recipient = self._format_bird_recipient(recipient, res_model, res_id)
        number = self._get_bird_sender_number(outgoing_callerid)
        payload = {
            'to': recipient,
            'text': body,
            'category': settings.sudo().get_param(
                'bird_sms_category') or 'transactional',
        }
        if number:
            payload['from'] = number.number
        res = settings._bird_request('POST', '/sms/messages', payload)
        if not res:
            raise ValidationError(
                'Bird could not send the message, check the Odoo log.')
        logger.info('Bird sms message %s is sent.', res.get('id'))
        return self._register_bird_outgoing_message(
            res, number, 'sms', recipient, res.get('text') or body,
            res_id, res_model)

    def send_bird_template(self, recipient, template, params=None,
                           res_id=None, res_model=None,
                           outgoing_callerid=None):
        """Send a message template (the primary send path on the Bird
        platform: WhatsApp is template-only, and templates start a
        WhatsApp conversation outside the 24-hour window).

        ``template`` is a connect.bird.message_template record or id,
        ``params`` a {key: value} dict for the template variables. A
        numbered WhatsApp placeholder has its number as the key.
        """
        self._check_bird_send(res_model, res_id)
        if not isinstance(template, models.BaseModel):
            template = self.env['connect.bird.message_template'].browse(template)
        template.ensure_one()
        settings = self.env['connect.settings']
        recipient = self._format_bird_recipient(recipient, res_model, res_id)
        # A built-in template selects its own sender and refuses ``from``.
        number = None if template.scope == 'system' else self._get_bird_sender_number(
            outgoing_callerid, template.product)
        # Bird checks the format of every value it receives, also an empty one.
        # A location header is an object.
        params = {str(key): value if isinstance(value, dict) else str(value)
                  for key, value in (params or {}).items() if value not in (None, '')}
        if template.product == 'whatsapp':
            if number and not number.has_capability('whatsapp'):
                raise ValidationError('Choose a WhatsApp-capable Bird number.')
            payload = {
                'to': recipient,
                'template': {'slug': template.name, 'parameters': params},
            }
            if template.locale:
                payload['template']['language'] = template.locale
            if number:
                payload['from'] = number.number
            path = '/whatsapp/messages'
        else:
            template_ref = ({'id': template.sid}
                            if (template.sid or '').startswith('smt_')
                            else {'name': template.name})
            template_ref['parameters'] = params
            if template.locale:
                # A template can refuse a send that names no language.
                template_ref['language'] = template.locale
            payload = {
                'to': recipient,
                'template': template_ref,
            }
            if number:
                payload['from'] = number.number
            path = '/sms/messages'
        res = settings._bird_request('POST', path, payload)
        if not res:
            raise ValidationError(
                'Bird could not send the template, check the Odoo log.')
        body = (res.get('text') or template.body_preview
                or 'Template: {}'.format(template.name))
        return self._register_bird_outgoing_message(
            res, number, template.product, recipient, body,
            res_id, res_model, template.sid, params)

    def _register_bird_outgoing_message(self, res, number, product,
                                        recipient, body, res_id=None,
                                        res_model=None, template_sid=None,
                                        template_params=None):
        """Create the ledger record and post to the target chatter."""
        sender_user = self.env.user
        Partner = self.env['res.partner']
        found = Partner._find_partners_by_number(recipient)
        # Several contacts can share the number. Keep the one written to.
        partner = (found.filtered(
            lambda rec: res_model == 'res.partner' and rec.id == res_id)
            or Partner._select_partner_by_number(found, recipient))
        from_number = (self._bird_address(res.get('from'))
                       or self._bird_address(res.get('business'))
                       or (number.number if number else ''))
        if product == 'whatsapp' and from_number and (
                not number or number.number != from_number):
            number = self.env['connect.bird.number'].search(
                [('number', '=', from_number)], limit=1)
        vals = {
            'bird_message_id': res.get('id'),
            'bird_template_sid': template_sid,
            'bird_template_params': template_params,
            'bird_status_only': False,
            'bird_number': number.id if number else False,
            'message_type': 'WhatsApp' if product == 'whatsapp' else 'sms',
            'from_number': from_number,
            'to_number': recipient,
            'body': body,
            'sender_user': sender_user.id,
            'partner': partner.id if partner else False,
            'res_id': res_id,
            'res_model': res_model,
            'status': self._normalize_bird_status(res.get('status')),
        }
        ledger = self.env['connect.message'].sudo()
        message = ledger.search([
            ('bird_message_id', '=', res.get('id')),
            ('bird_status_only', '=', True),
        ], limit=1) if res.get('id') else ledger
        if message:
            # A receipt visible before registration takes precedence over acceptance.
            vals['status'] = message.status
        elif vals['status'] == 'failed':
            vals.update(self._bird_error_values(res.get('last_error'), 'failed'))
        if vals['status'] in ('delivered', 'read'):
            vals['bird_template_params'] = False
        if message:
            message.write(vals)
        else:
            message = ledger.create(vals)
        # Add message to chatter
        if res_model and res_id:
            try:
                # Bird already has the message. A failed note must not discard
                # the ledger record, and a replayed request would send it again.
                with self.env.cr.savepoint():
                    self._post_bird_note(message, res_model, res_id)
            except Exception:
                logger.exception('Cannot post Bird message %s:', message.id)
        return message

    def _post_bird_note(self, message, res_model, res_id):
        obj = self.env[res_model].browse(res_id)
        if not hasattr(obj, 'message_post'):
            return
        link = Markup(
            '<small><a href="/web#id={}&model=connect.message&view_type=form">'
            'Message</a></small>').format(message.id)
        chatter = obj.with_context(mail_create_nosubscribe=True).message_post(
            body=Markup('{}<br/>').format(message.body or '') + link,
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
    def _bird_address(self, value):
        """Address of an SMS (plain string) or WhatsApp (object) party.

        A WhatsApp user can hide the phone number behind a business-scoped
        user ID, which also works as a recipient.
        """
        if isinstance(value, dict):
            value = (value.get('phone_number') or value.get('bsuid')
                     or value.get('group_id'))
        return str(value or '')

    @api.model
    def _extract_bird_message_data(self, data):
        """(message_id, from_number, to_number, text, media, error) from a
        message object or webhook event ``data``.

        Handles both product shapes: SMS objects carry plain ``from`` /
        ``to`` / ``text`` and a ``media`` list; WhatsApp objects carry
        ``from`` / ``to`` / ``text`` objects and one object named after the
        content type. All payload-shape assumptions are centralized here so
        live-traffic fixes touch one place.
        """
        message_id = (data.get('sms_id') or data.get('whatsapp_id')
                      or data.get('message_id') or data.get('id'))
        sender, recipient = data.get('business'), data.get('contact')
        if data.get('direction') in ('inbound', 'incoming'):
            sender, recipient = recipient, sender
        from_number = self._bird_address(data.get('from') or sender)
        to_number = self._bird_address(data.get('to') or recipient)
        media = data.get('media')
        media = [item for item in media if isinstance(item, dict)] \
            if isinstance(media, list) else []
        for name in ('image', 'video', 'audio', 'sticker', 'document'):
            if isinstance(data.get(name), dict):
                media.append(data[name])
        text = data.get('text') or data.get('body')
        if isinstance(text, dict):
            text = text.get('body')
        if not text:
            # A tapped button or list row, or the caption of a file.
            reply = data.get('interactive_reply') or {}
            choice = reply.get('button') or reply.get('list') or {}
            text = choice.get('text') or next(
                (item['caption'] for item in media if item.get('caption')),
                # An MMS can carry only a subject.
                data.get('subject') or '')
        error = data.get('error') or data.get('last_error') or {}
        return message_id, from_number, to_number, text, media, error

    @api.model
    def _receive_bird(self, data, event_type):
        """Create a ledger record from an inbound Bird message event."""
        (bird_message_id, from_number, to_number, text, media, _error) = \
            self._extract_bird_message_data(data)
        if not bird_message_id:
            logger.warning('Bird inbound message without id, ignored.')
            return True
        # Bird retries webhooks: dedupe by message id.
        if self.sudo().search(
                [('bird_message_id', '=', bird_message_id)], limit=1):
            return True
        logger.info('Received Bird %s event for %s.', event_type, bird_message_id)
        if not from_number:
            logger.warning('Bird inbound message without sender, ignored.')
            return True
        number = self.env['connect.bird.number'].sudo().search(
            [('number', '=', to_number)], limit=1)
        values = {
            'bird_message_id': bird_message_id,
            'bird_number': number.id,
            'from_number': from_number,
            'to_number': to_number or '',
            'body': text,
            'status': 'received',
            'message_type': (
                'WhatsApp' if event_type.startswith('whatsapp')
                else 'sms'),
        }
        if media:
            # The ledger shows one file. A file that Bird could not store has no URL.
            first = next((item for item in media if item.get('url')), media[0])
            values.update({
                'media_url': first.get('url'),
                'media_content_type': (
                    first.get('mime_type') or first.get('content_type') or ''),
                'num_media': len(media),
            })
        # Thread into the latest conversation with this correspondent.
        last_message = self.env['connect.message'].sudo().search(
            [
                ('bird_message_id', '!=', False),
                ('message_type', '=', values['message_type']),
                ('direction', '=', 'outgoing'),
                ('from_number', '=', to_number),
                ('to_number', '=', from_number),
            ],
            order='create_date desc, id desc', limit=1)
        if last_message.bird_status_only:
            # A receipt that overtook the send is a second row without the
            # record, until the cron merges it into the sent message.
            last_message = last_message.search([
                ('bird_message_id', '=', last_message.bird_message_id),
                ('bird_status_only', '=', False)], limit=1) or last_message
        Partner = self.env['res.partner']
        found = Partner._find_partners_by_number(from_number)
        # Several contacts can share the number. The one written to replies.
        partner = ((found & last_message.partner)
                   or Partner._select_partner_by_number(found, from_number))
        if partner:
            values.update({'partner': partner.id})
        target_msg = False
        valid_target = False
        # The module that owns the target model may have been uninstalled.
        if last_message.res_id and last_message.res_model in self.env:
            target_rec = self.env[last_message.res_model].sudo().browse(
                last_message.res_id)
            if target_rec.exists():
                values.update({
                    'res_model': last_message.res_model,
                    'res_id': last_message.res_id,
                    'parent_message': last_message.id,
                })
                target_msg = last_message
                valid_target = True
            else:
                logger.warning(
                    'Target record %s(%s) does not exist anymore',
                    last_message.res_model, last_message.res_id)
        message = self.env['connect.message'].sudo().create(values)
        # Message destination handling
        if not target_msg:
            target_msg = message
            valid_target = True
            config = self.env[
                'connect.bird.message_configuration'
            ].sudo().search([('number', '=', number.id)], limit=1)
            dest_model = (
                config.destination
                if config and config.destination
                else 'res.partner')
            defaults = {}
            if config and config.default_values:
                try:
                    defaults = dict(ast.literal_eval(
                        config.default_values or '{}'))
                except Exception as e:
                    logger.error(
                        'Invalid default data: %s\n%s',
                        config.default_values, e)
            if dest_model in self.env:
                try:
                    # A failed destination must not lose the message.
                    with self.env.cr.savepoint():
                        new_rec = self.env[dest_model].with_context(
                            mail_create_nosubscribe=True
                        ).sudo().create_record_from_message(
                            message, default_values=defaults)
                        target_values = {'res_model': dest_model, 'res_id': new_rec.id}
                        if dest_model == 'res.partner':
                            target_values['partner'] = new_rec.id
                        target_msg.write(target_values)
                    partner = message.partner
                except TransactionRollbackError:
                    raise
                except Exception as e:
                    logger.warning(
                        'create_record_from_message failed for %s: %s',
                        dest_model, e)
            else:
                logger.warning('Destination model %s not found', dest_model)
        # Add message to chatter
        if (valid_target and target_msg and target_msg.res_model
                and target_msg.res_id):
            obj = self.env[target_msg.res_model].with_user(
                SUPERUSER_ID).browse(target_msg.res_id)
            if obj.exists() and hasattr(obj, 'message_post'):
                body_html = Markup(
                    "<div class='d-flex flex-row px-1'>"
                    "<span class='px-1'>{}</span></div>").format(text)
                if message.media_url:
                    body_html = Markup(
                        "<div class='d-flex flex-row'>"
                        "<span class='px-1'>{}</span>"
                        "<br/>{}</div>").format(
                            text, Markup(message.media_widget))
                link = Markup(
                    '<small><a href="/web#id={}&model=connect.message&view_type=form">'
                    'Message</a></small>'.format(message.id))
                body_html = Markup(str(body_html) + str(link))
                mt_comment = self.env.ref('mail.mt_comment').id
                kwargs = {
                    'body': body_html,
                    'subtype_id': mt_comment,
                    'message_type': message.message_type,
                }
                if partner:
                    kwargs.update({'author_id': partner.id})
                try:
                    # A failed post must not lose the received message.
                    with self.env.cr.savepoint():
                        chatter = obj.with_context(
                            mail_create_nosubscribe=True).message_post(**kwargs)
                        chatter.connect_message = message
                except TransactionRollbackError:
                    raise
                except Exception:
                    logger.exception('Cannot post Bird message %s:', message.id)
                self.env['connect.settings'].connect_reload_view(
                    target_msg.res_model)
        return True

    @api.model
    def _update_bird_status(self, data, event_type):
        """Apply a message lifecycle event (sms.sent, sms.delivered,
        sms.failed, ...): the status is carried by the event name itself.
        Unknown message ids are upserted (sent outside Odoo, or the
        webhook raced our send commit).
        """
        (bird_message_id, from_number, to_number, text, _media, error) = \
            self._extract_bird_message_data(data)
        if not bird_message_id:
            return True
        raw_status = event_type.split('.')[-1]
        status = self._map_bird_message_status(raw_status)
        if status not in BIRD_STATUS_RANK:
            # Reactions, suppressions and group requests are not receipts.
            return True
        if data.get('direction') in ('inbound', 'incoming'):
            # Our read receipt for a received message. A placeholder would make
            # the message itself look like a duplicate when it arrives later.
            return True
        message = self.env['connect.message'].sudo().search(
            [('bird_message_id', '=', bird_message_id)], limit=1)
        if not message:
            number = self.env['connect.bird.number'].sudo().search(
                [('number', '=', from_number)], limit=1)
            message = self.env['connect.message'].sudo().create({
                'bird_message_id': bird_message_id,
                'bird_status_only': True,
                'bird_number': number.id,
                'from_number': from_number or '',
                'to_number': to_number or '',
                'body': text,
                'status': status,
                'message_type': (
                    'WhatsApp' if event_type.startswith('whatsapp')
                    else 'sms'),
            })
        else:
            if BIRD_STATUS_RANK[status] < BIRD_STATUS_RANK.get(message.status, 0):
                return True
            vals = {'status': status, 'has_error': False,
                    'error_code': False, 'error_message': False}
            if status in ('delivered', 'read'):
                vals['bird_template_params'] = False
            message.write(vals)
        if raw_status in BIRD_FAILED_STATUSES:
            message.write(self._bird_error_values(error, raw_status))
        return True

    @api.model
    def _apply_bird_message_object(self, message, res):
        """Apply a fetched message object (GET /v1/sms|whatsapp/messages/{id})
        to a ledger record: status plus failure details from last_error.
        """
        raw_status = res.get('status')
        if isinstance(raw_status, dict):
            raw_status = (raw_status.get('value') or raw_status.get('state')
                          or raw_status.get('status') or '')
        status = self._map_bird_message_status(raw_status or '')
        vals = {}
        if status and status != message.status:
            vals['status'] = status
            if status in ('delivered', 'read'):
                vals['bird_template_params'] = False
        if status == 'failed':
            vals.update(self._bird_error_values(res.get('last_error'), raw_status))
        if vals:
            message.write(vals)
        return bool(vals)

    @api.model
    def _merge_bird_receipts(self, limit):
        # Concurrent webhook and send transactions may not see each other's
        # inserts. Only fold unlinked receipt placeholders into a real send.
        self.flush_model(['bird_message_id', 'bird_status_only', 'sender_user', 'res_id'])
        self.env.cr.execute('''
            SELECT receipt.id, sent.id
              FROM connect_message receipt
              JOIN connect_message sent USING (bird_message_id)
             WHERE receipt.bird_status_only AND receipt.sender_user IS NULL
               AND COALESCE(receipt.res_id, 0) = 0 AND sent.sender_user IS NOT NULL
             ORDER BY receipt.id LIMIT %s
        ''', (limit,))
        for receipt_id, sent_id in self.env.cr.fetchall():
            receipt = self.sudo().browse(receipt_id).exists()
            if not receipt:
                continue
            sent = self.sudo().browse(sent_id)
            if (sent.status in BIRD_PENDING_STATUSES
                    and BIRD_STATUS_RANK.get(receipt.status, 0)
                    > BIRD_STATUS_RANK[sent.status]):
                self._apply_bird_message_object(sent, {
                    'status': receipt.status,
                    'last_error': {'code': receipt.error_code, 'message': receipt.error_message},
                })
            receipt.unlink()

    @api.model
    def _cron_poll_bird_status(self, limit=50):
        """Poll delivery statuses of recent outgoing Bird messages.

        Webhooks report the same statuses. Polling covers accounts without
        a registered endpoint and lost deliveries.
        """
        self._merge_bird_receipts(limit)
        messages = oldest_unchecked_first(self.sudo(), [
            ('bird_message_id', '!=', False),
            ('status', 'in', BIRD_PENDING_STATUSES),
            ('direction', '=', 'outgoing'),
            ('create_date', '>', fields.Datetime.now() - timedelta(days=1)),
        ], 'bird_last_poll', 'id', limit)
        settings = self.env['connect.settings']
        if not settings.sudo().get_param('bird_access_key'):
            return True
        for message in messages:
            # A webhook can finish a message while the earlier ones are polled.
            if message.exists().status not in BIRD_PENDING_STATUSES:
                continue
            if message.bird_message_id.startswith('wam_'):
                path = '/whatsapp/messages/{}'.format(message.bird_message_id)
            else:
                path = '/sms/messages/{}'.format(message.bird_message_id)
            res = settings._bird_request('GET', path, raise_exc=False)
            try:
                # A webhook can update the message during the request. That
                # conflict must not discard the other results.
                with self.env.cr.savepoint():
                    message.bird_last_poll = fields.Datetime.now()
                    if res:
                        self._apply_bird_message_object(message, res)
            except TransactionRollbackError:
                logger.info('Bird message %s changed during the status poll.',
                            message.bird_message_id)
            except Exception as e:
                logger.exception('Bird status poll failed for %s: %s',
                                 message.bird_message_id, e)
            # Keep the results when a slow poll is stopped, and do not make
            # webhooks wait for the remaining requests. The test cursor
            # forbids commit.
            if not odoo_config['test_enable']:
                self.env.cr.commit()
        return True

    def action_retry(self):
        bird = self.filtered('bird_message_id')
        for rec in bird.filtered(lambda msg: msg.status == 'failed'):
            kwargs = {
                'res_id': rec.res_id or None,
                'res_model': rec.res_model or None,
                'outgoing_callerid': rec.bird_number,
            }
            if rec.bird_template_sid:
                template = self.env['connect.bird.message_template'].search(
                    [('sid', '=', rec.bird_template_sid)], limit=1)
                if not template:
                    raise ValidationError('This Bird template is no longer available.')
                self.send_bird_template(
                    rec.to_number, template, params=rec.sudo().bird_template_params,
                    **kwargs)
            elif rec.message_type == 'WhatsApp':
                raise ValidationError('Select a WhatsApp template to resend this message.')
            else:
                self.send_bird(rec.to_number, rec.body or '', **kwargs)
        return super(ConnectMessage, self - bird).action_retry() if self - bird else True
