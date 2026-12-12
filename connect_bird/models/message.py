# -*- coding: utf-8 -*-
import ast
import logging
from datetime import timedelta

from markupsafe import Markup

from odoo import models, fields, api, SUPERUSER_ID, release
from odoo.exceptions import AccessError, ValidationError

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
BIRD_FAILED_STATUSES = ('undelivered', 'failed', 'rejected', 'expired')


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
            target = self.env[res_model].browse(res_id).exists()
            if not target:
                raise ValidationError('The target record no longer exists.')
            target.ensure_one()
            operation = getattr(target, '_mail_post_access', 'write')
            if release.version_info[0] >= 18:
                target.check_access(operation)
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
    def _get_bird_sender_number(self, outgoing_callerid=None):
        """Resolve the sender number, or None: the platform assigns a
        shared sender (e.g. a short code) when ``from`` is omitted, so a
        configured number is optional for sending.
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
        if user_number:
            return user_number
        return Number.search(
            [('is_default', '=', True)], limit=1) or None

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
        self.env['oduist.license'].check_license('connect', silent=False)
        settings = self.env['connect.settings']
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
        logger.info('Bird sms message to %s is sent.', recipient)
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
        ``params`` a {key: value} dict for the template variables
        (positional '1', '2', ... keys for WhatsApp).
        """
        self._check_bird_send(res_model, res_id)
        self.env['oduist.license'].check_license('connect', silent=False)
        if not isinstance(template, models.BaseModel):
            template = self.env['connect.bird.message_template'].browse(template)
        template.ensure_one()
        settings = self.env['connect.settings']
        number = self._get_bird_sender_number(outgoing_callerid)
        params = {str(key): str(value) for key, value in (params or {}).items()}
        if template.product == 'whatsapp':
            if number and not number.has_capability('whatsapp'):
                if outgoing_callerid:
                    raise ValidationError('Choose a WhatsApp-capable Bird number.')
                number = None
            if set(params) != {str(i + 1) for i in range(len(params))}:
                raise ValidationError('WhatsApp variable positions must start at 1 without gaps.')
            parameters = [
                {'type': 'text', 'text': params[str(i + 1)]}
                for i in range(len(params))
            ]
            payload = {
                'to': recipient,
                'template': {
                    'name': template.name,
                    'components': [{
                        'type': 'body',
                        'parameters': parameters,
                    }] if parameters else [],
                },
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
        partner = self.env['res.partner'].get_partner_by_number(recipient)
        from_number = (res.get('from')
                       or (res.get('business') or {}).get('phone_number')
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
        if vals['status'] in ('delivered', 'read'):
            vals['bird_template_params'] = False
        if message:
            message.write(vals)
        else:
            message = ledger.create(vals)
        # Add message to chatter
        if res_model and res_id:
            mt_note = self.env.ref('mail.mt_note').id
            obj = self.env[res_model].browse(res_id)
            if hasattr(obj, 'message_post'):
                link = Markup(
                    '<small><a href="/web#id={}&model=connect.message&view_type=form">'
                    'Message</a></small>'.format(message.id))
                chat_body = Markup(str(Markup.escape(body)) + '<br/>' + str(link))
                kwargs = {
                    'body': chat_body,
                    'subtype_id': mt_note,
                    'message_type': message.message_type,
                    'author_id': sender_user.partner_id.id,
                }
                chatter = obj.with_context(
                    mail_create_nosubscribe=True).message_post(**kwargs)
                mail_notification_values = [{
                    'author_id': chatter.author_id.id,
                    'mail_message_id': chatter.id,
                    'res_partner_id': chatter.author_id.id,
                    'sms_number': from_number,
                    'notification_type': message.message_type,
                    'is_read': True,
                    'notification_status': 'ready',
                }]
                self.env['mail.notification'].sudo().create(
                    mail_notification_values)
                self.env['connect.settings'].connect_reload_view(res_model)
        return message

    @api.model
    def _extract_bird_message_data(self, data):
        """(message_id, from_number, to_number, text, media_url,
        media_content_type, error) from a message object or webhook
        event ``data``.

        Handles both product shapes: SMS objects carry plain ``from`` /
        ``to`` / ``sms_id`` / ``last_error``; WhatsApp objects carry
        ``business.phone_number`` / ``contact.phone_number`` /
        ``wam_...`` ids. All payload-shape assumptions are centralized
        here so live-traffic fixes touch one place.
        """
        message_id = (data.get('sms_id') or data.get('whatsapp_id')
                      or data.get('message_id') or data.get('id'))
        business = (data.get('business') or {}).get('phone_number')
        contact = (data.get('contact') or {}).get('phone_number')
        direction = data.get('direction') or ''
        if direction in ('inbound', 'incoming'):
            from_number = data.get('from') or contact
            to_number = data.get('to') or business
        else:
            from_number = data.get('from') or business
            to_number = data.get('to') or contact
        text = data.get('text') or data.get('body') or ''
        media = data.get('media') or []
        media_url = None
        media_content_type = None
        if isinstance(media, list) and media:
            first = media[0] if isinstance(media[0], dict) else {}
            media_url = first.get('url')
            media_content_type = first.get('content_type')
        error = data.get('error') or data.get('last_error') or {}
        return (message_id, from_number, to_number, text,
                media_url, media_content_type, error)

    @api.model
    def _receive_bird(self, data, event_type):
        """Create a ledger record from an inbound Bird message event."""
        if not self.env['oduist.license'].check_license('connect', silent=True):
            return True
        try:
            (bird_message_id, from_number, to_number, text,
             media_url, media_content_type, _error) = \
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
            if media_url:
                values.update({
                    'media_url': media_url,
                    'media_content_type': media_content_type or '',
                    'num_media': 1,
                })
            partner = self.env['res.partner'].get_partner_by_number(from_number)
            if partner:
                values.update({'partner': partner.id})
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
            target_msg = False
            valid_target = False
            if last_message and last_message.res_model and last_message.res_id:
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
                        new_rec = self.env[dest_model].with_context(
                            mail_create_nosubscribe=True
                        ).sudo().create_record_from_message(
                            message, default_values=defaults)
                        target_values = {'res_model': dest_model, 'res_id': new_rec.id}
                        if dest_model == 'res.partner':
                            partner = new_rec
                            target_values['partner'] = partner.id
                        target_msg.write(target_values)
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
                    chatter = obj.with_context(
                        mail_create_nosubscribe=True).message_post(**kwargs)
                    chatter.connect_message = message
                    self.env['connect.settings'].connect_reload_view(
                        target_msg.res_model)
        except Exception as e:
            logger.exception('Error handling incoming Bird message: %s', e)
        return True

    @api.model
    def _update_bird_status(self, data, event_type):
        """Apply a message lifecycle event (sms.sent, sms.delivered,
        sms.failed, ...): the status is carried by the event name itself.
        Unknown message ids are upserted (sent outside Odoo, or the
        webhook raced our send commit).
        """
        if not self.env['oduist.license'].check_license('connect', silent=True):
            return True
        try:
            (bird_message_id, from_number, to_number, text,
             _media_url, _media_content_type, error) = \
                self._extract_bird_message_data(data)
            if not bird_message_id:
                return True
            raw_status = event_type.split('.')[-1]
            status = self._map_bird_message_status(raw_status)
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
                if message.status in ('delivered', 'read', 'failed') and status == 'sent':
                    return True
                vals = {'status': status}
                if status in ('delivered', 'read'):
                    vals['bird_template_params'] = False
                message.write(vals)
            if raw_status in BIRD_FAILED_STATUSES:
                message.write({
                    'has_error': True,
                    'error_code': str(error.get('code', '') or ''),
                    'error_message': (
                        error.get('description') or error.get('message')
                        or raw_status),
                })
        except Exception as e:
            logger.exception('Error handling Bird message status: %s', e)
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
        error = res.get('last_error') or {}
        if error and (raw_status in BIRD_FAILED_STATUSES
                      or status == 'failed'):
            vals.update({
                'has_error': True,
                'error_code': str(error.get('code', '') or ''),
                'error_message': (error.get('description')
                                  or error.get('message') or raw_status),
            })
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
            if sent.status in ('queued', 'sent', 'scheduled'):
                self._apply_bird_message_object(sent, {
                    'status': receipt.status,
                    'last_error': {'code': receipt.error_code, 'message': receipt.error_message},
                })
            receipt.unlink()

    @api.model
    def _cron_poll_bird_status(self, limit=50):
        """Poll delivery statuses of recent outgoing Bird messages.

        The platform currently delivers webhook events for the email
        product only (no sms.*/whatsapp.* subscriptions yet — confirmed
        against a live dashboard-registered endpoint), so message
        lifecycle updates are pulled until push events become available.
        """
        self._merge_bird_receipts(limit)
        messages = self.sudo().search([
            ('bird_message_id', '!=', False),
            ('status', 'in', ('sent', 'queued', 'scheduled')),
            ('direction', '=', 'outgoing'),
            ('create_date', '>', fields.Datetime.now() - timedelta(days=1)),
        ], limit=limit, order='bird_last_poll asc nulls first, id')
        settings = self.env['connect.settings']
        if not settings.sudo().get_param('bird_access_key'):
            return True
        for message in messages:
            if message.bird_message_id.startswith('wam_'):
                path = '/whatsapp/messages/{}'.format(message.bird_message_id)
            else:
                path = '/sms/messages/{}'.format(message.bird_message_id)
            res = settings._bird_request('GET', path, raise_exc=False)
            message.bird_last_poll = fields.Datetime.now()
            if not res:
                continue
            try:
                self._apply_bird_message_object(message, res)
            except Exception as e:
                logger.exception('Bird status poll failed for %s: %s',
                                 message.bird_message_id, e)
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
