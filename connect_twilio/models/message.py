import ast
import logging

from markupsafe import Markup
from twilio.twiml.messaging_response import MessagingResponse

from odoo import api, fields, models
from odoo.exceptions import AccessError, ValidationError

from .message_event import ERRORS, ORDER, TERMINAL, UNSUBSCRIBED
from .message_media import MAX_FILES
from .service_delivery import ie_sender
from .sms_options import segments, sms_options
from .twilio_api import region, require_us1
from .whatsapp import address, is_bsuid, is_phone
from .whatsapp_location import inbound_location

_logger = logging.getLogger(__name__)


class ConnectMessage(models.Model):
    _inherit = 'connect.message'

    # Every delivery callback looks its message up by SID.
    message_sid = fields.Char('Message SID', index=True)
    account_sid = fields.Char('Account SID', readonly=True)
    twilio_message_region = fields.Selection(
        [('us1', 'US1'), ('ie1', 'IE1'), ('au1', 'AU1')], 'Messaging region', readonly=True, copy=False)
    messaging_service_sid = fields.Char('Messaging Service SID', readonly=True)
    twilio_opt_out_type = fields.Selection([('START', 'START'), ('STOP', 'STOP'), ('HELP', 'HELP')],
                                             'Opt-out keyword', readonly=True, copy=False)
    twilio_content_sid = fields.Char('Content SID', readonly=True)
    twilio_content_variables = fields.Text('Content variables', readonly=True)
    twilio_external_user_id = fields.Char('External user ID', readonly=True)
    twilio_parent_external_user_id = fields.Char('Parent external user ID', readonly=True)
    twilio_call_request = fields.Boolean(readonly=True)
    twilio_wa_registration = fields.Char(readonly=True, copy=False, groups='connect.group_admin')
    twilio_identity_verified = fields.Boolean(readonly=True, copy=False)
    twilio_retried = fields.Boolean('Retried', readonly=True, copy=False)
    twilio_wa_hidden = fields.Boolean('WhatsApp number hidden', compute='_compute_call_permission')
    twilio_call_permission = fields.Selection([
        ('unknown', 'Not requested'), ('accepted', 'Allowed'),
        ('rejected', 'Declined'), ('expired', 'Expired'),
    ], string='WhatsApp calling', compute='_compute_call_permission')

    @api.depends('account_sid', 'direction', 'from_number', 'to_number', 'message_type')
    def _compute_call_permission(self):
        for msg in self:
            state = False
            msg.twilio_wa_hidden = False
            if msg.account_sid and msg.message_type == 'WhatsApp':
                pair = (msg.from_number, msg.to_number)
                if msg.direction == 'incoming':
                    pair = pair[::-1]
                msg.twilio_wa_hidden = not is_phone(pair[1])
                if not msg.twilio_wa_hidden:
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
    def _receive_twilio(self, params, verified=False, recovered_at=None):
        response = str(MessagingResponse())
        account = params.get('AccountSid')
        sid = params.get('MessageSid') or params.get('SmsSid')
        if not account or account != self.env['connect.settings'].get_param('account_sid') or not sid:
            return response
        events = self.env['connect.twilio.message.event'].sudo()
        if (params.get('MessageStatus') or params.get('SmsStatus')) != 'received':
            events._ingest(params, verified=verified)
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
        rcs = sender.startswith('rcs:') or recipient.startswith('rcs:')
        service_sid = params.get('MessagingServiceSid')
        route = False
        if verified or recovered_at:
            if rcs:
                route = messages._incoming_rcs_service(account, service_sid, recipient)
            else:
                route = messages._incoming_service(account, service_sid)
        if route:
            messages = messages.with_company(route.company_id)
        whatsapp = not rcs and sender.startswith('whatsapp:')
        count = str(params.get('NumMedia', 0))
        count = min(int(count), MAX_FILES) if count.isdecimal() and len(count) <= 3 else 0
        values = self.get_receive_message_values(dict(params, NumMedia=count))
        # Never render an untrusted callback URL or retain a signed CDN link.
        values.update(media_url=False, media_content_type=False, twilio_company_id=messages.env.company.id,
                      twilio_service_name=route.friendly_name if route else False,
                      twilio_verified_arrival=bool(verified and not recovered_at),
                      twilio_received_at=recovered_at or fields.Datetime.now())
        values.update(message_sid=sid, account_sid=account, twilio_message_region=region(self.env), status='received',
                      messaging_service_sid=service_sid)
        if rcs:
            sender = sender.removeprefix('rcs:')
            values.update(message_type='RCS', from_number=sender, to_number=recipient,
                          twilio_delivery_channel='rcs' if route else False,
                          messaging_service_sid=route.sid if route else False)
        if verified and not (rcs or whatsapp or count):
            values['twilio_num_segments'] = segments(params.get('NumSegments'))
        selected = values['twilio_message_region']
        if selected == 'au1' or selected == 'ie1' and (
                rcs or whatsapp or count or not ie_sender(sender) or not ie_sender(recipient)):
            # An old route may still deliver callbacks after a region change.
            # Only an admin may see these. Never infer a customer, consent or a region.
            values.update(twilio_unmatched=True, twilio_verified_arrival=False, twilio_message_region=False)
            if whatsapp:
                values['message_type'] = 'WhatsApp'
                inbound_location(messages.env, values, params, False)
            messages.create(values)
            return response
        if (rcs and route or whatsapp) and verified and not recovered_at:
            values.update(messages._twilio_buttons(params))
            if not values.get('body') and values.get('twilio_button_text'):
                values['body'] = values['twilio_button_text']
        if whatsapp:
            sender, recipient = address(sender), address(recipient)
            registration = self.env['connect.whatsapp_sender']._registration(account, recipient)
            values.update(message_type='WhatsApp', from_number=sender, to_number=recipient,
                          twilio_wa_registration=registration.sid,
                          twilio_external_user_id=address(params.get('ExternalUserId')) or False,
                          twilio_parent_external_user_id=address(params.get('ParentExternalUserId')) or False)
        # Only a trusted pairing may connect a BSUID and a phone, never their digits.
        opaque = whatsapp and not is_phone(sender)
        original_sid = next((v for k, v in params.items() if k.lower() == 'originalrepliedmessagesid'), None)
        kinds = ['WhatsApp'] if whatsapp else ['RCS'] if rcs else ['sms', 'mms', 'RCS']
        domain = [('account_sid', '=', account), ('direction', '=', 'outgoing'),
                  ('from_number', '=', recipient), ('message_type', 'in', kinds)]
        # Signed SIDs can reconcile old receipts, but a new conversation
        # must not inherit another region's phone-number history.
        domain.append(('twilio_message_region', 'in', [False, 'us1'] if selected == 'us1' else [selected]))
        addresses, previous = ({sender}, [])
        if rcs and (not route or not is_phone(sender) or params['From'] != 'rcs:' + sender):
            addresses = set()
        if whatsapp:
            domain.append(('twilio_wa_registration', '=', registration.sid))
            if registration.status == 'REMOVED':
                addresses = set()
            else:
                addresses, previous = messages._twilio_identity_scope(values, verified and not recovered_at)
        if route:
            scope = [('twilio_company_id', 'in', [False, route.company_id.id]),
                     ('messaging_service_sid', 'in', [False, route.sid])]
            domain += scope
            if previous:
                previous += scope
        domain.append(('to_number', 'in', list(addresses)))
        matched = addresses and messages._twilio_conversation(values, domain, original_sid, opaque, previous)
        if not matched:
            values.update(twilio_unmatched=True, parent_message=False, partner=False)
        if whatsapp:
            known = (registration and not registration.no_sync and registration.status == 'ONLINE'
                     and (not service_sid or route))
            inbound_location(messages.env, values, params, verified and not recovered_at and known)
        message = messages.create(values)
        if verified and not recovered_at and not whatsapp:
            keyword = self.env['connect.twilio.messaging.consent'].sudo().with_context({})._inbound(message, params)
            if keyword:
                event.keep_decision = keyword != 'HELP'
                message.twilio_opt_out_type = keyword
        if count:
            self.env['connect.twilio.message.media'].sudo()._receive(message, params, verified or bool(recovered_at))
        if verified and whatsapp and not recovered_at and addresses:
            self.env['connect.twilio.whatsapp.permission'].sudo()._record_reply(message, params)
        if matched and not message.res_id and not opaque:
            message._twilio_route_inbound()
        message._twilio_post()
        return response

    def _twilio_route_inbound(self):
        config = self.env['connect.twilio.message_configuration'].search(
            [('number.phone_number', '=', self.to_number),
             ('number.twilio_account_sid', 'in', [False, self.account_sid])], limit=2)
        if len(config) > 1:
            self.twilio_unmatched = True
            return
        model = config.destination or 'res.partner'
        if model not in self.env:
            return
        try:
            with self.env.cr.savepoint():
                defaults = dict(ast.literal_eval(config.default_values or '{}'))
                if not self._twilio_route_safe(model, defaults):
                    self.twilio_unmatched = True
                    return
                target = self.env[model].with_context(mail_create_nosubscribe=True).create_record_from_message(
                    self, default_values=defaults)
                if 'company_id' in target and target.company_id and target.company_id != self.twilio_company_id:
                    raise ValidationError('Review the destination company.')
                links = {'res_model': model, 'res_id': target.id}
                if model == 'res.partner' and not self.partner:
                    links['partner'] = target.id
                self.write(links)
        except Exception:
            self.twilio_unmatched = True
            _logger.warning('Could not route Twilio message %s to %s', self.id, model)

    def _twilio_route_safe(self, model, defaults):
        return not defaults.get('company_id') or defaults['company_id'] == self.twilio_company_id.id

    def _twilio_post(self, note=None):
        """A missing discussion thread must not roll back an accepted send."""
        if self.twilio_unmatched or not self.res_model or not self.res_id or self.res_model not in self.env:
            return
        try:
            with self.env.cr.savepoint():
                obj = self.env[self.res_model].browse(self.res_id).exists()
                if not obj or not hasattr(obj, 'message_post'):
                    return
                incoming = self.direction == 'incoming'
                author = self.partner if incoming else self.sender_user.partner_id
                # An unknown number has no partner, and a post needs an author.
                webhook = self.env.ref('connect.user_connect_webhook').partner_id
                body = Markup('<div>%s</div>') % (note or self.body or '')
                body += Markup('<small><a href="/web#id=%s&amp;model=connect.message&amp;view_type=form">'
                               'Message</a></small>') % self.id
                kind = self.message_type if self.message_type in ('RCS', 'WhatsApp') else 'sms'
                chatter = obj.with_context(mail_create_nosubscribe=True).message_post(
                    body=body, subtype_xmlid='mail.mt_comment' if incoming else 'mail.mt_note',
                    message_type=kind, author_id=(webhook if note or not author else author).id)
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

    def _apply_twilio_status(self, status, code, detail, *, verified=False):
        self.ensure_one()
        current = self.status
        if (current in TERMINAL or (current == 'delivered' and status != 'read')
                or (status in ORDER and ORDER[status] <= ORDER.get(current, 0))):
            return
        failed = status in ERRORS
        if failed and str(code) == '21610':
            detail = UNSUBSCRIBED
        self.write({'status': status, 'has_error': failed,
                    'error_code': code if failed else False, 'error_message': detail if failed else False})
        if verified and failed and str(code) == '21610':
            self.env['connect.twilio.messaging.consent'].sudo().with_context({})._rejected(self)
        if self.message_type == 'WhatsApp' and (failed or status == 'read'):
            self._twilio_post('WhatsApp delivery failed.' if failed else 'WhatsApp message read.')
        self.env['connect.settings'].connect_reload_view('connect.message')

    def send(self, recipient, body, res_id=None, res_model=None, outgoing_callerid=None, **kwargs):
        provider = self.env['connect.settings']._get_message_provider()
        if 'twilio_location' in kwargs and (provider != 'twilio' or kwargs.get('whatsapp') is not True):
            raise ValidationError('Location sharing requires Twilio WhatsApp.')
        if provider != 'twilio':
            if kwargs.get('twilio_discard_body') or kwargs.get('twilio_obfuscate_phone'):
                raise ValidationError('Reopen the SMS composer to check the provider and privacy choices.')
            return super().send(recipient, body, res_id=res_id, res_model=res_model,
                                outgoing_callerid=outgoing_callerid, **kwargs)
        options = sms_options(self, recipient, kwargs)
        if kwargs.get('twilio_rcs'):
            if kwargs.get('whatsapp') or kwargs.get('twilio_rcs') is not True:
                raise ValidationError('Choose a single delivery channel.')
            return self._twilio_send(
                recipient, False, body, res_model, res_id, rcs=True, content_sid=kwargs.get('content_sid'),
                content_variables=kwargs.get('content_variables'), composer_id=kwargs.get('twilio_composer_id'),
                send_at=kwargs.get('twilio_send_at'), feedback=kwargs.get('twilio_feedback', False),
                shorten=kwargs.get('twilio_shorten_urls', False), rcs_expected=kwargs.get('twilio_rcs_expected'),
                content_expected=kwargs.get('twilio_rcs_content'))
        if kwargs.get('whatsapp'):
            senders = self.env['connect.whatsapp_sender']
            sender = (senders.search([('number', '=', outgoing_callerid)], limit=1)
                      if outgoing_callerid else senders.get_default_sender())
            if not sender:
                raise ValidationError('The WhatsApp sender is unavailable.')
            return sender.send_whatsapp(recipient, body, res_model=res_model, res_id=res_id,
                                        content_sid=kwargs.get('content_sid'),
                                        content_variables=kwargs.get('content_variables'),
                                        composer_id=kwargs.get('twilio_composer_id'), send_at=kwargs.get('twilio_send_at'),
                                        shorten=kwargs.get('twilio_shorten_urls', False),
                                        location=kwargs.get('twilio_location'))
        # Only the Connect groups can read caller IDs. Take the number, not the record.
        sender = (outgoing_callerid or self.env.user.connect_user.twilio_outgoing_callerid.number
                  or self.env['connect.twilio.outgoing_callerid'].sudo()._active().number)
        return self._twilio_send(
            recipient, sender, body, res_model, res_id, composer_id=kwargs.get('twilio_composer_id'),
            sms=options,
            send_at=kwargs.get('twilio_send_at'), feedback=kwargs.get('twilio_feedback', False),
            shorten=kwargs.get('twilio_shorten_urls', False))

    def _twilio_same_region(self):
        self.ensure_one()
        selected = region(self.env)
        if selected == 'au1' or self.twilio_message_region and self.twilio_message_region != selected:
            return False
        if selected == 'ie1':
            return (self.message_type == 'sms' and not self.num_media and not self.twilio_send_at
                    and (self.twilio_message_region == 'ie1'
                         or ie_sender(self.from_number) and ie_sender(self.to_number)))
        return True

    def _twilio_reply_sender(self):
        self.ensure_one()
        require_us1(self.env, 'WhatsApp')
        if not self._twilio_same_region():
            raise ValidationError('Select the original Twilio region to reply.')
        if not self._twilio_can_read_files() or self.twilio_unmatched:
            raise AccessError('Check access to the message and its linked document before replying.')
        if not (is_phone(self.from_number) or is_bsuid(self.from_number)):
            raise ValidationError('The WhatsApp address is invalid.')
        if (self.twilio_deleted or self.message_type != 'WhatsApp' or self.direction != 'incoming' or not self.account_sid
                or self.account_sid != self.env['connect.settings'].get_param('account_sid')):
            raise ValidationError('Open an incoming WhatsApp message from the current Twilio account.')
        sender = self.env['connect.whatsapp_sender'].search([
            ('number', '=', self.to_number), ('twilio_account_sid', 'in', [False, self.account_sid]),
            ('no_sync', '=', False), ('status', '=', 'ONLINE')], limit=1)
        if not sender or self.sudo().twilio_wa_registration != sender.sid:
            raise ValidationError('The original WhatsApp sender is unavailable.')
        return sender

    def action_twilio_reply(self):
        sender = self._twilio_reply_sender()
        return {
            'type': 'ir.actions.act_window', 'name': 'Reply via WhatsApp',
            'res_model': 'connect.whatsapp_composer', 'view_mode': 'form', 'target': 'new',
            'context': {'default_phone': self.from_number, 'default_whatsapp_sender_id': sender.id,
                        'default_res_model': self.res_model, 'default_res_id': self.res_id},
        }

    def _twilio_unbound_numbers(self):
        """Older releases stored incoming SMS without an account. Our own number identifies them."""
        self.ensure_one()
        self.check_access('read')
        customer, own = self.from_number, self.to_number
        if self.direction == 'outgoing':
            customer, own = own, customer
        settings = self.env['connect.settings'].sudo()
        if not is_phone(customer) or not self.env['connect.twilio.number'].sudo().search_count([
                ('phone_number', '=', own),
                ('twilio_account_sid', 'in', [False, settings.get_param('account_sid')])], limit=1):
            raise ValidationError('This message does not belong to a current Twilio number. Open a new message.')
        if settings._delivery_service(False) and settings.get_param('twilio_sms_policy') != 'caller':
            own = False
        return {'from_number': customer, 'to_number': own}

    @api.model
    def action_twilio_chatter_reply(self, mail_id):
        mail = self.env['mail.message'].browse(mail_id).exists()
        mail.ensure_one()
        mail.check_access('read')
        message = mail.connect_message
        if not message or message.res_model != mail.model or message.res_id != mail.res_id:
            raise ValidationError('Open the original incoming Twilio message to reply.')
        if message.message_type in ('sms', 'mms'):
            numbers = (mail.get_message_numbers(mail.id) if message.account_sid
                       else message._twilio_unbound_numbers())
            return {
                'type': 'ir.actions.act_window', 'name': 'Reply via SMS',
                'res_model': 'sms.composer', 'view_mode': 'form', 'target': 'new',
                'context': {'default_res_model': message.res_model, 'default_res_id': message.res_id,
                            'default_composition_mode': 'comment',
                            'default_recipient_single_number_itf': numbers['from_number'],
                            'default_outgoing_callerid': numbers['to_number'],
                            'default_twilio_sms_expected': self.env['sms.composer']._sms_route_revision()},
            }
        if message.message_type == 'RCS':
            return message.action_twilio_rcs_reply()
        return message.action_twilio_reply()

    def action_twilio_request_contact(self):
        action = self.action_twilio_reply()
        if not self.twilio_wa_hidden:
            raise ValidationError('This customer already shared a phone number.')
        return self._twilio_request_action(action, contact=True)

    def action_twilio_request_permission(self):
        action = self.action_twilio_reply()
        if self.twilio_wa_hidden:
            raise ValidationError('Ask for the phone number before requesting calling permission.')
        return self._twilio_request_action(action, contact=False)

    def _twilio_request_action(self, action, contact):
        kind = 'is_contact_request' if contact else 'is_call_request'
        ctx = action['context']
        choices = self.env['connect.message_content_template'].search([
            (kind, '=', True), ('twilio_account_sid', 'in', [False, self.account_sid]), ('sid', '!=', False), ('status', 'in', ['unsubmitted', 'approved']),
            ('sender_id', 'in', [False, ctx['default_whatsapp_sender_id']]),
            ('model_name', 'in', [False, self.res_model])], order='id')
        name = 'request_contact_info' if contact else 'voice_call_request'
        preferred = self.env.ref('connect_twilio.' + name, raise_if_not_found=False)
        # A descending SQL order would put templates without a sender first.
        template = (preferred if preferred and preferred in choices
                    else choices.filtered('sender_id')[:1] or choices[:1])
        if template:
            ctx.update(default_content_template_id=template.id, default_body=template.body)
        elif contact:
            ctx['default_body'] = 'Please share your phone number, including the country code.'
        else:
            raise ValidationError('Ask an administrator to create the voice_call_request template in Twilio.')
        action['name'] = 'Request contact info' if contact else 'Request calling permission'
        return action

    def action_twilio_whatsapp_call(self):
        self._twilio_reply_sender()
        settings = self.env['connect.settings']
        if settings._get_originate_provider() != 'twilio':
            raise ValidationError('Select Twilio as your calling provider before calling via WhatsApp.')
        settings.originate_call(self.from_number, res_model=self.res_model, res_id=self.res_id,
                                whatsapp_call=True, twilio_message_id=self.id)
        return True

    @api.model
    def _check_composer_provider(self, wizard, provider):
        super()._check_composer_provider(wizard, provider)
        wizard._check_twilio_draft(provider)

    def _check_retry_provider(self, provider):
        super()._check_retry_provider(provider)
        if provider and provider != 'twilio' and any(rec.account_sid or rec.messaging_service_sid for rec in self):
            raise ValidationError('Select the original messaging provider before retrying.')

    def action_retry(self):
        if not any(rec.status in ERRORS for rec in self):
            return super().action_retry()
        provider = self.env['connect.settings']._get_message_provider()
        if provider != 'twilio':
            if any(rec.account_sid or rec.messaging_service_sid for rec in self):
                self._check_retry_provider(provider)
            return super().action_retry()
        self.ensure_one()
        self._check_retry_provider('twilio')
        account = self.env['connect.settings'].get_param('account_sid')
        if self.account_sid and self.account_sid != account:
            raise ValidationError('Select the original Twilio account before retrying.')
        if not self._twilio_same_region():
            raise ValidationError('Select the original Twilio region before retrying.')
        if self.account_sid and not self.twilio_message_region and region(self.env) == 'ie1':
            raise ValidationError('Refresh the original message in IE1 before retrying.')
        if self.twilio_deleted or (self.account_sid and not self._twilio_can_read_files()):
            raise ValidationError('Check the message and its linked document before retrying.')
        if self.error_code == '21610':
            raise ValidationError(UNSUBSCRIBED)
        if self.twilio_has_location:
            raise ValidationError('Open a new WhatsApp message and confirm the location again.')
        if self.direction != 'outgoing' or (self.num_media and not self.twilio_content_sid):
            raise ValidationError('Only outgoing text and template messages can be retried here.')
        if self.account_sid:
            if not self.twilio_own_send:
                raise AccessError('Only the sender or a Connect administrator can retry this message.')
            if self.twilio_send_at:
                raise ValidationError('Open a new composer and choose a new time for this scheduled message.')
            if self.message_type == 'WhatsApp':
                registration = self.env['connect.whatsapp_sender']._registration(account, self.from_number)
                if self.sudo().twilio_wa_registration != registration.sid:
                    raise ValidationError('The WhatsApp sender registration changed. Open a new message.')
            self._check_retry_service()
            # A second RPC must see the retry marker before it can submit.
            # A concurrent update restarts the transaction in Odoo.
            self._twilio_lock()
            if self.twilio_retried:
                raise ValidationError('This message was retried. Check the latest receipt before sending again.')
        # The checks above use the company of the receipt. Send on the same route.
        self.with_company(self.twilio_company_id).env['connect.message'].send(
            recipient=self.to_number, body=self.body or '', res_id=self.res_id or None,
            res_model=self.res_model or None, outgoing_callerid=self.from_number,
            whatsapp=self.message_type == 'WhatsApp', content_sid=self.twilio_content_sid,
            content_variables=self.twilio_content_variables, twilio_feedback=bool(self.twilio_feedback),
            twilio_shorten_urls=bool(self.twilio_shorten_urls), twilio_rcs=self.message_type == 'RCS',
            twilio_validity_period=self.twilio_validity_period, twilio_smart_encoding=self.twilio_smart_encoding,
            twilio_as_mms=self.twilio_as_mms, _twilio_previous_sms=self,
            twilio_discard_body=self.twilio_discard_body, twilio_obfuscate_phone=self.twilio_obfuscate_phone,
            twilio_rcs_expected=self.sudo().twilio_rcs_route, twilio_rcs_content=self.sudo().twilio_rcs_content)
        if self.account_sid:
            self.sudo().twilio_retried = True
        return True
