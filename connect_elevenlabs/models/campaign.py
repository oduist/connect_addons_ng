"""Outbound phone and messaging actions with a durable pre-send claim."""
import uuid
from datetime import timedelta, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import phonenumbers

from odoo.addons.connect.compat import check_access
from odoo import Command, api, fields, models, release
from odoo.exceptions import ValidationError

from ..api.changes import digest, parse_object
from ..api.client import ProviderError, prepare
from .conversation import display
from .settings import ADMIN, notice, scheduled

CHANNELS = [('phone', 'Phone'), ('wa_voice', 'WhatsApp call'), ('wa_message', 'WhatsApp message')]
DRAFT_FIELDS = {'name', 'agent', 'partner_ids', 'sender_id', 'mode', 'channel', 'provider',
                'template_name', 'template_language', 'template_params', 'scheduled_at', 'tz',
                'weekdays', 'start_hour', 'end_hour', 'max_calls', 'delay_minutes', 'concurrency', 'limit'}


class Partner(models.Model):
    _inherit = 'res.partner'

    elevenlabs_consent = fields.Selection(
        [('blocked', 'Do not contact')] + CHANNELS, default='blocked', groups=ADMIN, copy=False,
        string='Permitted ElevenLabs contact')
    elevenlabs_consent_evidence = fields.Char(groups=ADMIN, copy=False, string='Consent reference')
    elevenlabs_consent_until = fields.Datetime(groups=ADMIN, copy=False, string='Consent expires')

    def _elevenlabs_recipient(self, channel, when, company):
        self.ensure_one()
        if not self.active or (self.company_id and self.company_id != company):
            raise ValidationError('The recipient is inactive or belongs to another company.')
        if (self.elevenlabs_consent != channel or not (self.elevenlabs_consent_evidence or '').strip()
                or (self.elevenlabs_consent_until and self.elevenlabs_consent_until <= when)
                or ('phone_blacklisted' in self._fields and self.phone_blacklisted)):
            raise ValidationError('Check consent, expiry and do-not-contact status for %s.' % self.display_name)
        try:
            number = phonenumbers.parse(self.phone or '', self.country_id.code or None)
        except phonenumbers.NumberParseException:
            raise ValidationError('Enter an international phone number for %s.' % self.display_name) from None
        if not phonenumbers.is_possible_number(number):
            raise ValidationError('Invalid phone number for %s.' % self.display_name)
        return phonenumbers.format_number(number, phonenumbers.PhoneNumberFormat.E164)


class Campaign(models.Model):
    _name = 'connect.elevenlabs_campaign'
    _description = 'ElevenLabs outbound campaign'
    _order = 'id desc'

    name = fields.Char(required=True)
    agent = fields.Many2one('connect.elevenlabs_agent', required=True, ondelete='restrict')
    company_id = fields.Many2one(related='agent.company_id', store=True, index=True)
    mode = fields.Selection([
        ('campaign', 'Campaign Manager'), ('single', 'Single contact'), ('batch', 'Existing batch'),
    ], required=True, default='campaign')
    channel = fields.Selection(CHANNELS, required=True, default='phone')
    provider = fields.Selection([
        ('sip', 'SIP trunk'), ('twilio', 'Twilio'), ('exotel', 'Exotel'),
    ], default='sip')
    sender_id = fields.Char(string='ElevenLabs phone number ID')
    # Keep archived contacts visible. A live campaign may still call them.
    partner_ids = fields.Many2many('res.partner', string='Recipients', context={'active_test': False})
    template_name = fields.Char()
    template_language = fields.Char(default='en_US')
    template_params = fields.Text(string='Message parameters (JSON)')
    scheduled_at = fields.Datetime(string='Scheduled start')
    tz = fields.Selection(selection='_timezones', default=lambda self: self.env.user.tz or 'UTC',
                          required=True, string='Time zone')
    weekdays = fields.Char(default='0,1,2,3,4', required=True, help='Monday is 0 and Sunday is 6.')
    start_hour = fields.Integer(default=9, required=True, string='First hour')
    end_hour = fields.Integer(default=18, required=True, string='End hour (exclusive)')
    max_calls = fields.Integer(default=1, required=True, string='Attempts per recipient')
    delay_minutes = fields.Integer(default=60, required=True)
    concurrency = fields.Integer(default=1, required=True)
    limit = fields.Integer(default=100, required=True, string='Recipient limit')
    remote_uid = fields.Char(readonly=True, index=True, copy=False)
    idempotency_key = fields.Char(readonly=True, copy=False, default=lambda self: uuid.uuid4().hex)
    reviewed = fields.Char(readonly=True, copy=False)
    preview = fields.Text(readonly=True, copy=False)
    remote_status = fields.Char(readonly=True, copy=False)
    results = fields.Text(readonly=True, copy=False)
    dispatch_at = fields.Datetime(readonly=True, copy=False, index=True)
    sent_at = fields.Datetime(readonly=True, copy=False)
    error = fields.Char(readonly=True, copy=False)
    state = fields.Selection([
        ('draft', 'Draft'), ('review', 'Reviewed'), ('queued', 'Queued'), ('sending', 'Submitting'),
        ('unknown', 'Check provider'), ('active', 'Active'), ('paused', 'Paused'),
        ('stopped', 'Stopped'), ('done', 'Completed'), ('failed', 'Failed'),
    ], required=True, readonly=True, index=True, default='draft', copy=False)
    suppress_partner = fields.Many2one('res.partner', copy=False, string='Recipient to suppress')

    @api.model
    def _timezones(self):
        return self.env['res.partner']._fields['tz']._description_selection(self.env)

    @api.model_create_multi
    def create(self, vals_list):
        self.env['connect.settings']._check_elevenlabs_admin()
        if not self.env.su:
            protected = self._fields.keys() - DRAFT_FIELDS - {'suppress_partner'}
            if any('default_' + key in self.env.context for key in protected) or any(
                protected.intersection(values) or values.get('mode', self.env.context.get('default_mode')) == 'batch'
                for values in vals_list
            ):
                raise ValidationError('Create campaigns as local drafts. Use Import existing batches for Batch Calling.')
        return super().create(vals_list)

    def write(self, vals):
        if not self.env.su:
            if vals.keys() - DRAFT_FIELDS - {'suppress_partner'} or vals.get('mode') == 'batch':
                raise ValidationError('Use the campaign actions to update delivery status.')
            if DRAFT_FIELDS & vals.keys():
                if any(c.state not in ('draft', 'review') for c in self):
                    raise ValidationError('Copy a submitted campaign to start a new draft.')
                vals = dict(vals, reviewed=False, preview=False, state='draft')
        return super().write(vals)

    def copy_data(self, default=None):
        copies = super().copy_data(default)
        for values in copies:
            if values.get('mode') == 'batch':
                values['mode'] = 'campaign'
        return copies

    def _lock(self):
        self.ensure_one()
        self.env['connect.settings']._check_elevenlabs_admin()
        check_access(self, 'write')
        self.env.cr.execute('SELECT id FROM connect_elevenlabs_campaign WHERE id = %s FOR UPDATE', (self.id,))

    def _window(self, when):
        try:
            days = sorted(set(int(x.strip()) for x in self.weekdays.split(',')))
            zone = ZoneInfo(self.tz)
        except (ValueError, ZoneInfoNotFoundError):
            raise ValidationError('Use a valid time zone and weekdays from 0 to 6.') from None
        if not days or days[0] < 0 or days[-1] > 6 or not 0 <= self.start_hour < self.end_hour <= 24:
            raise ValidationError('Use weekdays 0–6 and increasing hours between 0 and 24.')
        local = when.replace(tzinfo=timezone.utc).astimezone(zone)
        if local.weekday() not in days or not self.start_hour <= local.hour < self.end_hour:
            raise ValidationError('Schedule the start inside the permitted local calling window.')
        return [{'weekdays': days, 'intervals': [{'start': '%02d:00' % self.start_hour,
                                                'end': '%02d:00' % self.end_hour}]}]

    def _recipients(self, when):
        partners = self.with_context(active_test=False).partner_ids.sorted('id')
        if not 0 < len(partners) <= self.limit <= 10000 or (self.mode == 'single' and len(partners) != 1):
            raise ValidationError('Check the number of recipients and the campaign limit.')
        recipients, numbers = [], set()
        for partner in partners:
            number = partner._elevenlabs_recipient(self.channel, when, self.company_id)
            if number in numbers:
                raise ValidationError('Multiple contacts use the same phone number.')
            numbers.add(number)
            if not partner.tz or partner.tz != self.tz:
                raise ValidationError('Group contacts by time zone before placing a call.')
            row = {'id': str(partner.id), 'conversation_initiation_client_data': {
                'dynamic_variables': {'greeting': partner.name or '', 'partner_name': partner.name or ''},
            }}
            if self.channel == 'phone':
                row['phone_number'] = number
            else:
                row['whatsapp_user_id'] = number.lstrip('+')
            recipients.append(row)
        return recipients

    def _submission(self, now=None):
        self.ensure_one()
        now = now or fields.Datetime.now()
        when = max(self.scheduled_at or now, now)
        if not self.agent.agent_uid or not self.sender_id or self.mode == 'batch':
            raise ValidationError('Select a linked agent and an ElevenLabs sender. New batches use Campaign Manager.')
        if self.channel != 'wa_message' and self.agent.text_only:
            raise ValidationError('This agent accepts text only.')
        if not 1 <= self.concurrency <= self.limit or not 1 <= self.max_calls <= 30 or self.delay_minutes < 1:
            raise ValidationError('Check concurrency, retry interval and the 1–30 attempt limit.')
        if self.channel != 'phone' and not (self.template_name and self.template_language):
            raise ValidationError('Select an approved WhatsApp template and language.')
        periods = self._window(when)
        recipients = self._recipients(when)
        if self.mode == 'single':
            row = recipients[0]
            body = {'agent_id': self.agent.agent_uid,
                    'conversation_initiation_client_data': row['conversation_initiation_client_data']}
            if self.channel == 'phone':
                operation = {'sip': 'handle_sip_trunk_outbound_call', 'twilio': 'handle_twilio_outbound_call',
                             'exotel': 'handle_exotel_outbound_call'}.get(self.provider)
                if not operation:
                    raise ValidationError('Select the phone provider.')
                body.update(agent_phone_number_id=self.sender_id, to_number=row['phone_number'])
            else:
                body.update(whatsapp_phone_number_id=self.sender_id, whatsapp_user_id=row['whatsapp_user_id'])
                if self.channel == 'wa_voice':
                    operation = 'whatsapp_outbound_call'
                    body.update(whatsapp_call_permission_request_template_name=self.template_name,
                                whatsapp_call_permission_request_template_language_code=self.template_language)
                else:
                    operation = 'whatsapp_outbound_message'
                    body.update(template_name=self.template_name, template_language_code=self.template_language,
                                template_params=parse_object(self.template_params).get('components', []))
            return operation, body
        body = {
            'call_name': self.name, 'agent_id': self.agent.agent_uid, 'recipients': recipients,
            'target_concurrency_limit': self.concurrency, 'timezone': self.tz,
            'idempotency_key': self.idempotency_key,
        }
        if self.agent.branch_id:
            body['branch_id'] = self.agent.branch_id
        if self.agent.session_environment:
            body['environment'] = self.agent.session_environment
        if self.channel == 'phone':
            body['channel_config'] = {'channel': 'phone', 'agent_phone_number_id': self.sender_id}
        else:
            body['channel_config'] = {'channel': 'whatsapp', 'whatsapp_phone_number_id': self.sender_id}
            if self.channel == 'wa_message':
                body['channel_config']['mode_config'] = {'mode': 'message', 'template': {
                    'name': self.template_name, 'language': self.template_language}}
            else:
                body['channel_config']['mode_config'] = {
                    'mode': 'voice', 'whatsapp_call_permission_request_template_name': self.template_name,
                    'whatsapp_call_permission_request_template_language_code': self.template_language,
                }
        if self.channel != 'wa_message':
            body.update(variant='advanced', policy={
                'timezone': self.tz, 'calling_periods': periods, 'retry': {
                    'max_total_calls': self.max_calls, 'max_short_retries': self.max_calls - 1,
                    'max_redirects': 0, 'max_callbacks': 0, 'retry_delay_seconds': self.delay_minutes * 60,
                },
            })
        return 'submit_campaign', body

    def _request_body(self, operation, body):
        """Complete and validate the reviewed request without contacting the provider.

        An outbound call has no initiation webhook. Prompt variables without a
        value would otherwise fall back to the published placeholder text.
        """
        neutral = dict(self.agent._session_variables(), existing_partner='Yes', partner_tz=self.tz)

        def fill(row):
            data = row['conversation_initiation_client_data']
            return dict(row, conversation_initiation_client_data=dict(
                data, dynamic_variables=dict(neutral, **data['dynamic_variables'])))

        if 'recipients' in body:
            body = dict(body, recipients=[fill(row) for row in body['recipients']])
        else:
            body = fill(body)
        prepare(operation, body=body)
        return body

    def _fingerprint(self, operation, body):
        return digest([operation, body, str(self.scheduled_at), self.tz, self.weekdays, self.start_hour, self.end_hour,
                       self.agent.agent_uid, self.agent.version_id, self.company_id.id,
                       [(p.id, p.elevenlabs_consent_evidence, str(p.elevenlabs_consent_until))
                        for p in self.with_context(active_test=False).partner_ids.sorted('id')]])

    def _check_sender(self, client):
        path = {'phone_number_id': self.sender_id}
        if self.channel == 'phone':
            data = client.request('get_phone_number_route', path)
            assigned = (data.get('assigned_agent') or {}).get('agent_id')
            provider = data.get('provider')
            expected = 'sip_trunk' if self.provider == 'sip' else self.provider
            if self.mode == 'single' and provider != expected:
                raise ValidationError('The selected provider does not match the outbound number.')
            if data.get('supports_outbound') is False or (
                provider == 'sip_trunk' and not (
                    data.get('outbound_trunk') or data.get('provider_config') or {}
                ).get('has_outbound_trunk')
            ):
                raise ValidationError('Configure outbound calling for this number first.')
        else:
            data = client.request('get_whatsapp_account', path)
            assigned = data.get('assigned_agent_id')
            if data.get('is_token_expired') or (self.channel == 'wa_message' and not data.get('enable_messaging', True)):
                raise ValidationError('Check the WhatsApp token and messaging settings.')
        if data.get('phone_number_id') != self.sender_id or assigned and assigned != self.agent.agent_uid:
            raise ValidationError('The returned number or its assigned agent does not match this campaign.')

    def action_preview(self):
        self._lock()
        if self.state not in ('draft', 'review'):
            raise ValidationError('Only drafts can be previewed.')
        operation, body = self._submission()
        self.sudo().write({'reviewed': self._fingerprint(operation, body), 'state': 'review',
                           'preview': display({'operation': operation, 'scheduled_utc': str(self.scheduled_at or 'now'),
                                               'body': self._request_body(operation, body)}), 'error': False})
        return notice('Review the recipients, schedule and limits. Nothing has been sent.')

    def action_queue(self):
        self._lock()
        if self.state != 'review' or not self.reviewed or self._fingerprint(*self._submission()) != self.reviewed:
            raise ValidationError('Review the current recipients, consent and schedule before launch.')
        self.env['connect.settings']._elevenlabs_key()
        self.sudo().write({'state': 'queued', 'dispatch_at': self.scheduled_at or fields.Datetime.now()})
        return notice('Submission queued.')

    def action_reschedule(self):
        self._lock()
        if self.state not in ('queued', 'review') or self.sent_at:
            raise ValidationError('Only unsubmitted work can be rescheduled. Stop a live campaign first.')
        self.sudo().write({'state': 'draft', 'dispatch_at': False, 'reviewed': False, 'preview': False})
        return notice('Edit the schedule and review it again.')

    def _status(self, result):
        # An attention item holds back some calls. The others still go ahead.
        state = {
            'active': 'active', 'draft': 'active', 'pending': 'active', 'in_progress': 'active',
            'attention': 'active', 'paused': 'paused', 'stopping': 'stopped', 'stopped': 'stopped',
            'cancelled': 'stopped', 'completed': 'done', 'failed': 'failed',
        }.get(result.get('status'), 'active')
        self.sudo().write({'remote_status': result.get('status'), 'state': state,
                           'results': display({k: result[k] for k in (
                               'counts', 'status', 'total_calls_scheduled', 'total_calls_finished', 'retry_count',
                           ) if k in result})})

    def _dispatch(self, repeated=False):
        """A failed repeat says nothing about whether the first submission was accepted."""
        self.ensure_one()
        if self.state != 'sending':
            return
        submitted = False
        if self.mode == 'campaign':
            self.env['connect.settings']._elevenlabs_lock_receipts()
        try:
            operation, body = self._submission()
            if self._fingerprint(operation, body) != self.reviewed:
                raise ValidationError('Recipients or configuration changed. Review a new draft.')
            body = self._request_body(operation, body)
            client = self.env['connect.settings']._elevenlabs_api()
            self._check_sender(client)
            submitted = True
            result = client.request(operation, body=body)
            if self.mode == 'campaign':
                campaign = result['campaign']
                if campaign.get('agent_id') != self.agent.agent_uid or not campaign.get('campaign_id'):
                    raise ValueError('Unexpected campaign')
                self.remote_uid = campaign['campaign_id']
                self.env['connect.settings']._elevenlabs_owned('campaign', self.remote_uid, add=True)
                self._status(campaign)
            elif result.get('success') is False:
                self.write({'state': 'failed', 'error': 'The provider declined the call.'})
            elif result.get('success') is True or result.get('conversation_id'):
                self.write({'state': 'done', 'remote_uid': result.get('conversation_id'), 'remote_status': 'submitted'})
                self._link_conversation(self.remote_uid, self.partner_ids)
            else:
                raise ValueError('Missing submission status')
        except ProviderError as error:
            self.write({'state': 'unknown' if repeated or submitted and error.uncertain else 'failed', 'error': str(error)})
        except ValidationError as error:
            self.write({'state': 'unknown' if repeated or submitted else 'failed', 'error': str(error)})
        except (KeyError, TypeError, ValueError, AttributeError):
            if repeated or submitted:
                self.write({'state': 'unknown',
                            'error': 'Incomplete provider response. Reconcile before resubmitting.'})
            else:
                self.write({'state': 'failed', 'error': 'Incomplete sender details. Nothing was submitted.'})

    @api.model
    def _cron_dispatch(self, limit=10):
        if not self.env['connect.settings'].sudo().get_param('elevenlabs_enabled'):
            return
        now = fields.Datetime.now()
        self.sudo().search([('state', '=', 'sending'), ('sent_at', '<', now - timedelta(minutes=10))]).write({
            'state': 'unknown', 'error': 'Submission interrupted. Check provider status.'})
        for _ in range(limit):
            self.flush_model(['state', 'dispatch_at'])
            self.env.cr.execute("""
                SELECT id FROM connect_elevenlabs_campaign
                 WHERE state='queued' AND dispatch_at <= %s
                 ORDER BY dispatch_at, id LIMIT 1 FOR UPDATE SKIP LOCKED
            """, (now,))
            row = self.env.cr.fetchone()
            if not row:
                break
            rec = self.sudo().browse(row[0])
            repeated = bool(rec.sent_at)
            rec.write({'state': 'sending', 'sent_at': now})
            # A worker crash after submission must leave a durable claim.
            # Only the scheduled job owns the transaction boundary.
            if scheduled(self.env):
                if release.version_info[0] >= 19:
                    self.env['ir.cron']._commit_progress()
                else:
                    self.env.cr.commit()
            rec._dispatch(repeated=repeated)
            if scheduled(self.env):
                if release.version_info[0] >= 19:
                    if not self.env['ir.cron']._commit_progress(1):
                        break
                else:
                    self.env.cr.commit()

    def action_reconcile(self):
        self._lock()
        if (self.mode != 'campaign' or self.state != 'unknown' or self.remote_uid
                or self._fingerprint(*self._submission()) != self.reviewed):
            raise ValidationError('Only an unchanged Campaign Manager request can reuse its original key.')
        self.sudo().write({'state': 'queued', 'dispatch_at': fields.Datetime.now(), 'error': False})
        return notice('Queued with the same provider idempotency key.')

    def _link_conversation(self, uid, partner):
        if not uid or not partner or self.agent._history_disabled():
            return
        sessions = self.env['connect.elevenlabs_conversation'].sudo()
        rec = sessions.search([('uid', '=', uid)], limit=1)
        if not rec:
            rec = sessions.create({'uid': uid, 'company_id': self.company_id.id, 'agent': self.agent.id,
                                   'status': 'initiated', 'channel': 'phone' if self.channel == 'phone' else 'whatsapp'})
        if not rec.purged and rec.agent == self.agent and rec.company_id == self.company_id:
            rec.write({'partner': partner.id, 'campaign_uid': self.remote_uid if self.mode == 'campaign' else False})

    def _remote(self, client):
        if not self.remote_uid or not self.agent.agent_uid:
            raise ValidationError('Choose a submitted campaign with a linked agent.')
        if self.mode == 'batch':
            data = client.request('get_batch_call', {'batch_id': self.remote_uid})
            uid = data.get('id')
        elif self.mode == 'campaign':
            if not self.env['connect.settings']._elevenlabs_owned('campaign', self.remote_uid):
                raise ValidationError('This database does not manage the campaign.')
            data = client.request('get_campaign', {'campaign_id': self.remote_uid})
            uid = data.get('campaign_id')
        else:
            raise ValidationError('Track individual conversations in the conversation journal.')
        if uid != self.remote_uid or data.get('agent_id') != self.agent.agent_uid:
            raise ValidationError('Unexpected campaign or agent.')
        return data

    def action_refresh(self):
        self._lock()
        client = self.env['connect.settings']._elevenlabs_api()
        data = self._remote(client)
        self._status(data)
        if self.mode == 'campaign':
            path = {'campaign_id': self.remote_uid}
            partners = {str(p.id): p for p in self.partner_ids}
            leads = {row['lead_id']: partners.get(row.get('recipient_id'))
                     for row in client.pages('list_campaign_leads', 'leads', path=path)}
            for row in client.pages('list_campaign_calls', 'calls', path=path):
                self._link_conversation(row.get('conversation_id'), leads.get(row.get('lead_id')))
        return notice('Delivery status updated.')

    def _control(self, action):
        self._lock()
        client = self.env['connect.settings']._elevenlabs_api()
        remote = self._remote(client)
        if self.mode == 'batch':
            if action != 'stop':
                raise ValidationError('Batch Calling supports cancellation only.')
            result = client.request('cancel_batch_call', {'batch_id': self.remote_uid})
        else:
            if action == 'resume':
                if remote.get('status') not in ('paused', 'attention') or (
                    self._fingerprint(*self._submission()) != self.reviewed
                ):
                    raise ValidationError('Check the paused campaign. Its reviewed recipients and settings must match.')
                self._check_sender(client)
            result = client.request(action + '_campaign', {'campaign_id': self.remote_uid})
        self._status(result)
        return notice('Campaign status updated.')

    def action_pause(self):
        return self._control('pause')

    def action_resume(self):
        return self._control('resume')

    def action_stop(self):
        self._lock()
        if self.state == 'queued' and not self.sent_at:
            self.sudo().state = 'stopped'
            return notice('Local submission cancelled.')
        return self._control('stop')

    def action_suppress(self):
        self._lock()
        if self.mode != 'campaign' or not self.suppress_partner or self.suppress_partner not in self.partner_ids:
            raise ValidationError('Select a recipient of this campaign.')
        client = self.env['connect.settings']._elevenlabs_api()
        self._remote(client)
        path = {'campaign_id': self.remote_uid}
        for row in client.pages('list_campaign_leads', 'leads', path=path):
            if row.get('recipient_id') == str(self.suppress_partner.id):
                response = client.request('suppress_lead', dict(path, lead_id=row['lead_id']))
                # The provider already removed this lead. Record the opt-out even
                # when the administrator cannot edit contacts.
                self.suppress_partner.sudo().elevenlabs_consent = 'blocked'
                if response.get('has_calls_in_flight'):
                    return notice('Further contact blocked. This recipient already has a call in progress.', 'warning')
                return notice('Recipient suppressed and future contact blocked in Odoo.')
        raise ValidationError('No matching campaign lead.')

    def action_batch_retry_draft(self):
        """Rebuild eligible recipients because retry_batch_call cannot exclude an opt-out."""
        self._lock()
        if self.mode != 'batch':
            raise ValidationError('Choose a completed Batch Calling job.')
        remote = self._remote(self.env['connect.settings']._elevenlabs_api())
        if remote.get('status') not in ('failed', 'completed'):
            raise ValidationError('Wait for a final batch result before preparing retries.')
        wa = remote.get('whatsapp_params') or {}
        channel = 'wa_voice' if wa else 'phone'
        eligible, excluded = {}, set()
        now = fields.Datetime.now()
        for item in remote.get('recipients') or []:
            phone = ('+' + (item.get('whatsapp_user_id') or '').lstrip('+') if wa else item.get('phone_number'))
            if not phone or phone == '+':
                continue
            if item.get('status') != 'failed':
                excluded.add(phone)
                continue
            partner = self.env['connect.call']._elevenlabs_partner(phone, self.company_id)
            if not partner:
                continue
            try:
                number = partner._elevenlabs_recipient(channel, now, self.company_id)
            except ValidationError:
                continue
            if number == phone:
                eligible[phone] = partner.id
        recipients = [value for phone, value in eligible.items() if phone not in excluded]
        if not recipients:
            raise ValidationError('No failed recipients with a unique matching contact and active consent.')
        values = {
            'name': self.name + ' (retry)', 'agent': self.agent.id, 'channel': channel, 'mode': 'campaign',
            'sender_id': wa.get('whatsapp_phone_number_id') or remote.get('phone_number_id'),
            'template_name': wa.get('whatsapp_call_permission_request_template_name'),
            'template_language': wa.get('whatsapp_call_permission_request_template_language_code') or 'en_US',
            'partner_ids': [Command.set(recipients)], 'tz': remote.get('timezone') or self.tz,
        }
        draft = self.create(values)
        return {'type': 'ir.actions.act_window', 'name': 'Review failed recipients', 'res_model': self._name,
                'res_id': draft.id, 'view_mode': 'form', 'target': 'current'}

    # The list button passes the selected IDs, which @api.model would reject.
    def action_import_batches(self):
        client = self.env['connect.settings']._elevenlabs_api()
        for row in client.pages('get_workspace_batch_calls', 'batch_calls', cursor='last_doc', token='next_doc'):
            if not row.get('agent_id') or not row.get('id'):
                continue
            agent = self.env['connect.elevenlabs_agent']._linked_agent(row['agent_id'])
            if not agent or agent.company_id not in self.env.companies:
                continue
            rec = self.search([('mode', '=', 'batch'), ('remote_uid', '=', row['id'])], limit=1)
            if not rec:
                rec = self.sudo().create({'name': row.get('name') or row['id'], 'mode': 'batch',
                                          'remote_uid': row['id'], 'agent': agent.id})
            rec._status(row)
        return notice('Existing batches imported.')
