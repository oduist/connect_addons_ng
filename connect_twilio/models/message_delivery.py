"""Twilio send payloads and transaction ordering for private uploads."""

from odoo.addons.connect import compat
import json
import logging
from datetime import timedelta

from odoo import SUPERUSER_ID, api, fields, models
from odoo.exceptions import UserError, ValidationError
from twilio.base.exceptions import TwilioRestException

from .message_event import ERRORS, ORDER, TERMINAL, UNSUBSCRIBED
from .messaging_consent import CONSENT
from .sms_options import ENCODINGS, usage
from .service_delivery import DeliveryBlocked, PENDING, ie_sender, sender_address
from .whatsapp import is_phone
from .whatsapp_location import MARKER, outbound_location
from .twilio_api import account_sid, callback_url, paid_request, region, sms_client, valid_sid, verified_callbacks

_logger = logging.getLogger(__name__)


EXCLUDED = 'This number is on the Odoo phone blacklist. Do not send SMS, MMS or RCS.'


def excluded_number(env, number):
    # The standard SMS wizard also checks active exclusions with elevated
    # access. Expose neither the matching record nor its notes to the caller.
    return bool(compat.search_count(env['phone.blacklist'].sudo().with_context({}), [
        ('number', '=', number), ('active', '=', True)], limit=1))


def check_phone_recipient(env, number, *, staged=False):
    if not is_phone(number):
        raise DeliveryBlocked('Enter a single international phone number starting with +.')
    if excluded_number(env, number):
        # A deferred error is saved on a shared receipt. Recompute the
        # actual reason only for its owner and administrators on the form.
        raise DeliveryBlocked('Check recipient eligibility.' if staged else EXCLUDED)


class MessageDelivery(models.Model):
    _inherit = 'connect.message'

    twilio_validity_period = fields.Integer('Queue limit (seconds)', readonly=True, copy=False)
    twilio_smart_encoding = fields.Selection(ENCODINGS, 'Smart Encoding', readonly=True, copy=False)
    twilio_as_mms = fields.Boolean('Text-only MMS requested', readonly=True, copy=False)
    twilio_attempt = fields.Integer('Send attempt', readonly=True, copy=False)
    twilio_sent_at = fields.Datetime('Sent by Twilio', readonly=True, copy=False)
    twilio_num_segments = fields.Integer('SMS segments', readonly=True, copy=False)
    twilio_reported_price = fields.Char('Twilio price', readonly=True, copy=False, groups='connect.group_admin')
    twilio_upload_attempted = fields.Boolean(readonly=True, copy=False, groups='connect.group_admin')
    twilio_send_at = fields.Datetime('Send at', readonly=True, copy=False)
    twilio_feedback = fields.Selection([('pending', 'Awaiting customer action'), ('confirmed', 'Confirmed')],
                                       string='Feedback', readonly=True, copy=False)

    twilio_discard_body = fields.Boolean('Text redaction requested', readonly=True, copy=False)
    twilio_obfuscate_phone = fields.Boolean('Phone redaction requested', readonly=True, copy=False)
    twilio_exclusion_notice = fields.Char('Delivery restriction', compute='_compute_twilio_exclusion_notice')

    @api.depends_context('uid', 'company')
    @api.depends('account_sid', 'message_type', 'to_number', 'status', 'error_code',
                 'twilio_own_send', 'twilio_can_access', 'twilio_message_region', 'messaging_service_sid',
                 'from_number', 'twilio_sender_policy')
    def _compute_twilio_exclusion_notice(self):
        selected = None
        for msg in self:
            notice = False
            if (isinstance(msg.id, int) and msg.account_sid and msg.twilio_own_send
                    and msg.status in (*ERRORS, 'scheduled') and msg.twilio_can_access):
                if msg.error_code == '21610':
                    notice = UNSUBSCRIBED
                elif msg.message_type in ('sms', 'mms', 'RCS') and is_phone(msg.to_number):
                    notice = EXCLUDED if excluded_number(self.env, msg.to_number) else (
                        self.env[CONSENT].sudo().with_context({})._reason(
                            msg.account_sid, msg.twilio_message_region or 'us1', msg.to_number,
                            msg.messaging_service_sid,
                            False if msg.twilio_sender_policy in ('pool', 'rcs') else msg.from_number))
                    if notice and msg.status == 'scheduled':
                        notice += ' This message is still scheduled at Twilio. Cancel it before the send time.'
                if not notice and msg.status in ERRORS:
                    if selected is None:
                        try:
                            selected = self.env['connect.settings']._get_message_provider()
                        except UserError:
                            selected = False
                    if selected != 'twilio':
                        notice = 'Select Twilio as your messaging provider before retrying.'
            msg.twilio_exclusion_notice = notice

    @api.model
    def _twilio_send(self, recipient, sender, body, res_model, res_id, whatsapp=False,
                     content_sid=None, content_variables=None, call_request=False, composer_id=None,
                     send_at=None, feedback=False, shorten=False, rcs=False, rcs_expected=None,
                     content_expected=None, sms=None, location=None):
        compat.check_access(self, 'create')
        target = self._twilio_document(res_model, res_id)
        company = target and 'company_id' in target and target.company_id or self.env.company
        settings = self.env['connect.settings'].sudo()
        if company != self.env.company and (settings._delivery_service(whatsapp)
                                            or settings.with_company(company)._delivery_service(whatsapp)):
            raise ValidationError('Switch to the document company to review its Messaging Service before sending.')
        account = account_sid(self.env)
        selected = region(self.env)
        if selected == 'au1':
            raise ValidationError('Twilio Messaging is not available in AU1. No request was sent.')
        if selected == 'ie1':
            if whatsapp or rcs or content_sid or composer_id or send_at or shorten:
                raise ValidationError('Use immediate SMS in IE1 without attachments, templates or link shortening.')
            if not is_phone(recipient) or recipient.startswith('+1'):
                raise ValidationError('IE1 requires an international SMS recipient outside +1.')
        place = None
        if location is not None:
            if not whatsapp or rcs or content_sid or send_at or composer_id or shorten or feedback:
                raise ValidationError('Send a location as a separate WhatsApp session message.')
            place, actions = outbound_location(self.env, company, body, location)
            body = place['name']
        as_mms = bool(sms and sms.as_mms)
        route, template, media_fallback = None, {}, False
        if rcs:
            if (not is_phone(recipient) or send_at or feedback or shorten or whatsapp or call_request
                    or content_sid and composer_id or content_variables and not content_sid):
                raise ValidationError('Use RCS with one international number and immediate text, image or Content.')
            if not (content_sid or composer_id or isinstance(body, str) and body.strip()):
                raise ValidationError('Enter the message for RCS and SMS fallback.')
            if content_sid:
                template = self._rcs_content(content_sid, content_variables, res_model, content_expected)
                body, content_variables = template['primary'], template['variables']
            media_fallback = bool(composer_id or template.get('media'))
            route = self.env['connect.settings']._rcs_route(
                company, media=media_fallback, live=not composer_id, expected=rcs_expected)
            sender, service, policy, label = False, route.sid, 'rcs', route.label
        else:
            sender, service, policy, label = settings._message_route(
                company, sender, whatsapp, bool(send_at), media=bool(composer_id) or as_mms)
        if selected == 'ie1' and sender and not ie_sender(sender):
            raise ValidationError('Use a non-+1 international number, short code or alphanumeric sender in IE1.')
        if sender and not whatsapp and self.env['connect.twilio.outgoing_callerid'].sudo().search_count([
                ('number', '=', sender), ('twilio_account_sid', 'not in', [False, account])]):
            raise ValidationError('Select an SMS sender from the active Twilio account.')
        if (not sender and policy not in ('pool', 'rcs')) or not recipient or not (body or content_sid or composer_id):
            raise ValidationError('Enter sender, recipient and message content.')
        if composer_id and (send_at or content_sid):
            raise ValidationError('Use attachments only on immediate, non-template messages.')
        if feedback and (whatsapp or composer_id or send_at):
            raise ValidationError('Choose an immediate SMS to track customer actions.')
        if send_at and (call_request or (whatsapp and not content_sid)):
            raise ValidationError('Use an approved WhatsApp template for scheduling.')
        if send_at or composer_id or feedback:
            verified_callbacks(self.env)
        prefix = 'whatsapp:' if whatsapp else ''
        callback = callback_url(self.env, 'message_status') + '&rp=ct,rt,5xx&rc=2'
        payload = {'to': prefix + recipient, 'status_callback': callback}
        if sms:
            payload.update(sms.request_fields())
        if sender:
            payload['from_'] = prefix + sender
        if service:
            payload['messaging_service_sid'] = service
        if route and route.fallback:
            payload['fallback_from'] = route.fallback
        domain = False
        if shorten:
            domain = self._check_shortening(company, whatsapp, service, body, content_sid, send_at)
            payload['shorten_urls'] = True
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
        elif body:
            payload['body'] = body
        if send_at:
            send_at = fields.Datetime.to_datetime(send_at)
            delay = send_at - fields.Datetime.now()
            if delay < timedelta(minutes=15) or delay > timedelta(days=35):
                raise ValidationError('Schedule the message between 15 minutes and 35 days from now.')
            payload.update(schedule_type='fixed', send_at=send_at)
        if feedback:
            payload['provide_feedback'] = True
        partner = (self.env['res.partner'].get_partner_by_number(recipient)
                   if not whatsapp or recipient.startswith('+') else self.env['res.partner'])
        partner = partner.with_env(self.env)
        if partner and (not compat.has_access(partner, 'read') or (partner.company_id and partner.company_id != company)):
            partner = self.env['res.partner']
        values = {
            'message_type': 'WhatsApp' if whatsapp else ('mms' if composer_id or as_mms else 'sms'),
            'to_number': recipient, 'from_number': sender or PENDING, 'body': body,
            'messaging_service_sid': service, 'twilio_sender_policy': policy, 'twilio_service_name': label,
            'sender_user': self.env.uid, 'partner': partner.id,
            'res_model': res_model, 'res_id': res_id, 'twilio_company_id': company.id,
            'account_sid': account, 'twilio_message_region': selected, 'twilio_send_at': send_at or False,
            'twilio_feedback': 'pending' if feedback else False,
            'twilio_content_sid': content_sid, 'twilio_content_variables': content_variables,
            'twilio_call_request': call_request,
            'twilio_shorten_urls': bool(domain), 'twilio_link_domain_sid': domain,
        }
        if place:
            payload['persistent_action'] = actions
            values.update(twilio_has_location=True, twilio_location_data=place, body=MARKER)
        if sms:
            values.update(sms.receipt_fields())
        if route:
            values.update(message_type='RCS', twilio_rcs_route=route.digest, twilio_rcs_fallback=route.fallback,
                          twilio_rcs_senders=route.senders, twilio_rcs_media=media_fallback,
                          twilio_rcs_content=template.get('revision'), twilio_rcs_alternatives=template.get('fallback'))
        if whatsapp:
            registration = self.env['connect.whatsapp_sender']._registration(account, sender)
            values['twilio_wa_registration'] = registration.sid
        client = sms_client(settings)
        ledger = self.sudo().with_context({}, allowed_company_ids=[company.id])
        if composer_id:
            if not whatsapp:
                check_phone_recipient(self.env, recipient)
                self.env[CONSENT].sudo().with_context({})._require(account, payload)
            media = self.env['connect.twilio.message.media']
            files = media._uploads(composer_id, whatsapp, body)
            if rcs and (len(files) != 1 or files.mimetype not in ('image/jpeg', 'image/png', 'image/gif')):
                raise ValidationError('Upload one JPEG, PNG or GIF for RCS with MMS fallback.')
            message = ledger.create(dict(values, num_media=len(files), status='unconfirmed'))
            payload['media_url'] = media.sudo().with_context({})._reserve_uploads(message, files)
            message._twilio_after_commit(payload)
        else:
            def submit():
                if not whatsapp:
                    check_phone_recipient(self.env, recipient)
                if sms and (sms.discard_body or sms.obfuscate_phone):
                    selected_service = settings.with_company(company)._delivery_service(False)
                    if not selected_service:
                        raise ValidationError('Choose a US1 Messaging Service for SMS redaction.')
                    selected_service._check_sms_redaction(company, service, sms.obfuscate_phone)
                if as_mms:
                    selected_service = settings.with_company(company)._delivery_service(False)
                    if not selected_service:
                        raise ValidationError('Choose an approved SMS service for text-only MMS.')
                    selected_service._check_text_mms(company, service, sender)
                if policy == 'pool':
                    settings._check_sms_channels(company, service)
                self.env[CONSENT].sudo().with_context({})._require(account, payload)
                settings._check_quiet_hours(payload, values['message_type'])
                return self._twilio_submit(client, payload, account, route, media_fallback)

            result = paid_request(self.env, 'CreateMessage', (company.id, res_model, res_id), payload, submit)
            message = ledger.create(dict(values, **result))
            if message.error_code == '21610':
                ledger.env[CONSENT]._rejected(message)
            if message.status == 'unconfirmed':
                settings.connect_notify(message.error_message, title='Twilio', notify_uid=self.env.uid,
                                        warning=True, sticky=True)
            else:
                message._twilio_post()
        return message.with_env(self.env)

    @api.model
    def _twilio_submit(self, client, payload, account, route=None, media_fallback=False):
        unknown = {'status': 'unconfirmed', 'has_error': True,
                   'messaging_service_sid': payload.get('messaging_service_sid'),
                   'error_message': 'Send unconfirmed. Check Twilio before sending again.'}
        try:
            sent = client.messages.create(**payload)
        except TwilioRestException as exc:
            code = str(exc.code or exc.status)
            if 400 <= (exc.status or 0) < 500 and exc.status != 408:
                if code == '21610':
                    if payload.get('media_url'):
                        return {'status': 'failed', 'has_error': True, 'error_code': code,
                                'error_message': UNSUBSCRIBED}
                    self.env[CONSENT].sudo().with_context({})._refused(account, payload)
                    raise ValidationError(UNSUBSCRIBED) from None
                if payload.get('media_url'):
                    return {'status': 'failed', 'has_error': True, 'error_code': code if code.isdecimal() else False,
                            'error_message': 'Twilio rejected the media message. Review the files and destination.'}
                raise ValidationError('Twilio rejected the message (%s). Check the destination and sender.'
                                      % (code if code.isdecimal() else 'API error')) from None
            return unknown
        except Exception as exc:
            _logger.warning('Unconfirmed Twilio send (%s)', type(exc).__name__)
            return unknown
        if not sent or not valid_sid(sent.sid, '(?:SM|MM)') or sent.account_sid != account:
            return unknown
        identity = {}
        selected = payload.get('messaging_service_sid')
        to, source = getattr(sent, 'to', None), getattr(sent, 'from_', None)
        if (payload.get('address_retention') or payload.get('content_retention')) and (
                to != payload['to'] or not selected or getattr(sent, 'messaging_service_sid', None) != selected):
            # A mask in the initial response cannot establish recipient ownership.
            return unknown
        if not selected:
            # Even without a service, never pair another recipient's usage or
            # address with this document. Omitted addresses do not prove a price.
            if (isinstance(to, str) and to and to != payload['to']
                    or isinstance(source, str) and source and source != payload.get('from_')):
                return unknown
        else:
            destinations = (payload['to'], 'rcs:' + payload['to']) if route else (None, '', payload['to'])
            if (getattr(sent, 'messaging_service_sid', None) not in ((selected,) if route else (None, '', selected))
                    or to not in destinations):
                return unknown
            if source and route:
                try:
                    identity = self._rcs_submission_identity(sent, route, media_fallback)
                except ValidationError:
                    return unknown
            elif source:
                try:
                    actual = sender_address(source, payload['to'].startswith('whatsapp:'))
                except ValidationError:
                    return unknown
                if payload.get('from_') and payload['from_'] != source:
                    return unknown
                identity.update(from_number=actual, twilio_actual_sender=actual)
        status = getattr(sent, 'status', None) or 'queued'
        if status not in ORDER and status not in TERMINAL:
            status = 'queued'
        sms = not (route or payload.get('media_url') or payload.get('send_as_mms')
                   or payload['to'].startswith('whatsapp:'))
        if selected or (to == payload['to'] and source == payload.get('from_')):
            identity.update(usage(sent, sms=sms))
        return {
            **identity, 'message_sid': sent.sid, 'status': status,
            'messaging_service_sid': (getattr(sent, 'messaging_service_sid', False)
                                      or payload.get('messaging_service_sid')),
            'num_media': len(payload.get('media_url', [])) or getattr(sent, 'num_media', 0) or 0,
            'has_error': status in ERRORS or bool(getattr(sent, 'error_code', False)),
            'error_code': getattr(sent, 'error_code', False),
            'error_message': (UNSUBSCRIBED if str(getattr(sent, 'error_code', '')) == '21610' else
                              'Twilio reported a delivery error.' if getattr(sent, 'error_message', False) else False),
        }

    def _twilio_after_commit(self, payload):
        registry, msg_id = self.env.registry, self.id

        def submit():
            try:
                with registry.cursor() as cr:
                    msg = api.Environment(cr, SUPERUSER_ID, {})['connect.message'].browse(msg_id).exists()
                    if msg:
                        msg._twilio_submit_files(payload)
            except Exception as exc:
                # The committed reservation stays unconfirmed. Never replay a paid POST.
                _logger.warning('Unconfirmed Twilio send %s (%s)', msg_id, type(exc).__name__)
        self.env.cr.postcommit.add(submit)

    def _twilio_prepare_files(self, settings, payload):
        author, company = self.sender_user, self.twilio_company_id
        if not author or not company or (author.id != SUPERUSER_ID and (
                not author.active or company not in author.company_ids)):
            raise DeliveryBlocked('The sender no longer has access to this company.')
        original = self.with_user(author).with_context({}, allowed_company_ids=[company.id])
        try:
            compat.check_access(original.env['connect.message'], 'create')
            compat.check_access(original, 'read')
            original._twilio_document(self.res_model, self.res_id)
        except UserError:
            raise DeliveryBlocked('Check your access to the message and the linked document.') from None
        if (account_sid(self.env) != self.account_sid or region(self.env) != 'us1'
                or not self._twilio_same_region() or not settings.get_param('twilio_allow_uploads')):
            raise DeliveryBlocked('The upload configuration changed.')
        verified_callbacks(self.env)
        callback = callback_url(self.env, 'message_status') + '&rp=ct,rt,5xx&rc=2'
        root = callback_url(self.env, 'message_status', edge=False).removesuffix('webhook/message_status')
        links = payload.get('media_url') or []
        if (not links or len(self.twilio_media_ids) != len(links)
                or payload.get('status_callback') != callback):
            raise DeliveryBlocked('The file reservation changed.')
        for item, link in zip(self.twilio_media_ids, links):
            token = link.rsplit('/', 1)[-1]
            if link != '%smedia/fetch/%d/%s' % (root, item.id, token) or not item._fetch_allowed(token):
                raise DeliveryBlocked('The file reservation expired or changed.')

        whatsapp = self.message_type == 'WhatsApp'
        if whatsapp:
            registration = self.env['connect.whatsapp_sender']._registration(self.account_sid, self.from_number)
            if (not registration or registration.sid != self.twilio_wa_registration
                    or registration.no_sync or registration.status != 'ONLINE'):
                raise DeliveryBlocked('The WhatsApp sender changed.')
            compat.check_access(registration.with_user(author), 'read')
            try:
                registration._check_service_window(self.account_sid, self.to_number, fields.Datetime.now())
            except ValidationError:
                raise DeliveryBlocked('The 24-hour WhatsApp window closed before submission.') from None
        elif original.env['connect.settings']._get_message_provider() != 'twilio':
            raise DeliveryBlocked('The messaging provider changed.')
        if not whatsapp:
            check_phone_recipient(self.env, self.to_number, staged=True)
        prefix = 'whatsapp:' if whatsapp else ''
        sid = self.messaging_service_sid
        if (payload.get('to') != prefix + self.to_number or payload.get('messaging_service_sid', False) != sid
                or bool(payload.get('shorten_urls')) != self.twilio_shorten_urls):
            raise DeliveryBlocked('The file delivery route changed.')
        if self.twilio_sender_policy == 'rcs':
            route = settings.with_company(self.twilio_company_id)._rcs_route(
                self.twilio_company_id, media=True, live=True, expected=self.twilio_rcs_route)
            if (route.sid != sid or payload.get('fallback_from', False) != route.fallback
                    or 'from_' in payload or self.twilio_shorten_urls):
                raise DeliveryBlocked('The RCS route changed.')
            return route

        sender, selected, policy, _name = settings._message_route(
            self.twilio_company_id, self.from_number, whatsapp, False, media=True)
        if (selected != sid or policy != self.twilio_sender_policy or sender and sender != self.from_number
                or payload.get('from_', False) != (prefix + sender if sender else False)):
            raise DeliveryBlocked('The sender changed.')
        if self.twilio_shorten_urls:
            domain = self._check_shortening(self.twilio_company_id, whatsapp, sid, self.body, False)
            if domain != self.twilio_link_domain_sid:
                raise DeliveryBlocked('The short link domain changed.')
        if policy == 'pool':
            settings._check_sms_channels(self.twilio_company_id, sid)
        return None

    def _twilio_submit_files(self, payload):
        self._twilio_lock()
        if (self.message_sid or self.twilio_upload_attempted or self.status != 'unconfirmed'
                or self.twilio_deleted or not self.twilio_media_ids):
            return
        settings = self.env['connect.settings'].sudo()
        try:
            route = self._twilio_prepare_files(settings, payload)
            self.env[CONSENT].sudo().with_context({})._require(self.account_sid, payload, staged=True)
            settings._check_quiet_hours(payload, self.message_type)
            client = settings.get_client()
        except UserError as exc:
            # No create request has started. Invalidate the tokens and leave
            # the local copy available to the operator under its normal ACL.
            reason = str(exc) if isinstance(exc, DeliveryBlocked) else 'Check the service and upload settings.'
            self.write({'status': 'failed', 'has_error': True,
                        'error_message': 'Files were not sent. ' + reason})
            self.twilio_media_ids.write({'fetch_digest': False})
            settings.connect_notify(self.error_message, title='Twilio', notify_uid=self.sender_user.id,
                                    warning=True, sticky=True)
            settings.connect_reload_view('connect.message')
            return
        self.twilio_upload_attempted = True
        try:
            values = self._twilio_submit(client, payload, self.account_sid, route, bool(route))
        except ValidationError:
            self.write({'has_error': True, 'error_message': 'Send unconfirmed. Check Twilio before resending.'})
        else:
            self.write(values)
            if self.error_code == '21610':
                self.env[CONSENT].sudo().with_context({})._rejected(self)
            if self.status == 'failed':
                self.twilio_media_ids.write({'fetch_digest': False})
            if self.status != 'unconfirmed':
                self._twilio_post()
        if self.status == 'unconfirmed':
            settings.connect_notify(self.error_message, title='Twilio', notify_uid=self.sender_user.id,
                                    warning=True, sticky=True)
        settings.connect_reload_view('connect.message')
