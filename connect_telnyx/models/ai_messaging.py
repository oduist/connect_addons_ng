"""Dedicated Telnyx messaging profile review and controlled attachment."""
from odoo.addons.connect import compat
from datetime import timedelta
import re

from odoo import api, fields, models, release
from odoo.exceptions import AccessError, UserError, ValidationError
if release.version_info[0] >= 19:
    from odoo.models import Constraint

from .ai_results import IDENTIFIER
from .utils import has_errors


ADMIN = 'connect.group_admin'
PROFILE = 'connect.telnyx.ai.messaging'
ASSISTANT = 'connect.telnyx.ai_assistant'
PRIVATE = {'state', 'review', 'checked_at', 'checked_by', 'optout_checked_at', 'optout_summary'}
ROUTING = {'profile_sid', 'assistant_id', 'company_id', 'whatsapp_id', 'rcs_id',
           'mms_number_id', 'vision_confirmed', 'idle_minutes'}


def identifier(value):
    if not isinstance(value, str) or not IDENTIFIER.fullmatch(value):
        raise ValidationError('Expected a Telnyx identifier.')
    return value


def resource(response, sid):
    data = response.get('data', response) if isinstance(response, dict) else None
    if not isinstance(data, dict) or has_errors(response) or data.get('id') != sid:
        raise ValidationError('Telnyx returned an unexpected resource. Review the connection.')
    return data


class Messaging(models.Model):
    _name = PROFILE
    _description = 'Assistant Messaging Profile'
    _order = 'name, id'

    name = fields.Char(required=True)
    company_id = fields.Many2one('res.company', required=True, default=lambda self: self.env.company,
                                 ondelete='restrict', index=True)
    assistant_id = fields.Many2one(ASSISTANT, required=True, ondelete='restrict', index=True)
    profile_sid = fields.Char('Dedicated profile ID', required=True, copy=False)
    whatsapp_id = fields.Many2one('connect.telnyx.whatsapp_sender', 'WhatsApp sender', ondelete='restrict')
    rcs_id = fields.Many2one('connect.telnyx.rcs_agent', 'RCS agent', ondelete='restrict')
    mms_number_id = fields.Many2one('connect.telnyx.number', 'MMS phone number', ondelete='restrict')
    vision_confirmed = fields.Boolean('I verified that the voice model supports images', copy=False)
    idle_minutes = fields.Integer('Start a new chat after (minutes)', required=True, default=60)
    state = fields.Selection([('draft', 'Draft'), ('reviewed', 'Reviewed'), ('prepared', 'Prepared'),
                              ('active', 'Connected')], required=True, readonly=True, copy=False, default='draft')
    checked_at = fields.Datetime(readonly=True, copy=False)
    checked_by = fields.Many2one('res.users', readonly=True, copy=False)
    review = compat.Json(readonly=True, copy=False)
    overview = fields.Text(compute='_compute_overview', string='Last profile check')
    optout_checked_at = fields.Datetime('Opt-outs checked', readonly=True, copy=False)
    optout_summary = fields.Text('Opt-out reconciliation', readonly=True, copy=False)

    if release.version_info[0] >= 19:
        _single_profile = Constraint('UNIQUE(profile_sid)', 'This messaging profile is already configured.')
        _single_agent = Constraint('UNIQUE(assistant_id)', 'An assistant can have one default messaging profile.')
        _single_whatsapp = Constraint('UNIQUE(whatsapp_id)', 'This WhatsApp number already has an AI profile.')
        _single_rcs = Constraint('UNIQUE(rcs_id)', 'This RCS agent already has an AI profile.')
        _single_mms = Constraint('UNIQUE(mms_number_id)', 'This MMS number already has an AI profile.')
    else:
        _sql_constraints = [
            ('single_profile', 'UNIQUE(profile_sid)', 'This messaging profile is already configured.'),
            ('single_agent', 'UNIQUE(assistant_id)', 'An assistant can have one default messaging profile.'),
            ('single_whatsapp', 'UNIQUE(whatsapp_id)', 'This WhatsApp number already has an AI profile.'),
            ('single_rcs', 'UNIQUE(rcs_id)', 'This RCS agent already has an AI profile.'),
            ('single_mms', 'UNIQUE(mms_number_id)', 'This MMS number already has an AI profile.'),
        ]

    @api.depends('review')
    def _compute_overview(self):
        for rec in self:
            plan = rec.review
            if not plan:
                rec.overview = False
                continue
            lines = [
                'Profile — %s' % plan['name'],
                'Assistant version — %s' % plan['version'],
                'Phone numbers — %s' % (', '.join(plan['numbers']) or 'none'),
                'RCS — %s' % (plan['rcs'] or 'none'),
                'Existing default profile — %s' % (plan['default'] or 'none'),
                'AI replies — %s' % ('enabled' if plan['connected'] else 'disconnected'),
            ]
            if rec.whatsapp_id:
                lines.append('WhatsApp template tool — %s' % ('available' if plan['template'] else 'missing'))
            rec.overview = '\n'.join(lines)

    @api.constrains(*ROUTING)
    def _check_routing(self):
        for rec in self:
            if rec.assistant_id.receptionist_mode == 'employee':
                raise ValidationError('Choose a customer assistant. Employee assistants require a dedicated voice route.')
            identifier(rec.profile_sid)
            if not (rec.whatsapp_id or rec.rcs_id or rec.mms_number_id):
                raise ValidationError('Choose a WhatsApp sender, RCS agent or MMS number.')
            if not 1 <= rec.idle_minutes <= 1440:
                raise ValidationError('Choose a conversation timeout between 1 and 1440 minutes.')
            if rec.mms_number_id and (not rec.vision_confirmed
                    or rec.mms_number_id.routing_company_id != rec.company_id):
                raise ValidationError('Confirm image support and choose an MMS number routed to this company.')
            if rec.whatsapp_id.number_id.routing_company_id and (
                    rec.whatsapp_id.number_id.routing_company_id != rec.company_id):
                raise ValidationError('Use a WhatsApp sender belonging to this company.')

    @api.model_create_multi
    def create(self, vals_list):
        return super().create([dict(vals, state='draft', review=False, checked_at=False, checked_by=False,
                                    optout_summary=False, optout_checked_at=False)
                               for vals in vals_list])

    def write(self, vals):
        if PRIVATE.intersection(vals):
            raise AccessError('Use the profile review and connection actions.')
        if ROUTING.intersection(vals):
            if any(rec.state == 'active' for rec in self):
                raise UserError('Disconnect this profile before changing its routing.')
            vals = dict(vals, state='draft', review=False, checked_at=False, checked_by=False,
                        optout_summary=False, optout_checked_at=False)
        return super().write(vals)

    @api.ondelete(at_uninstall=False)
    def _prevent_active_unlink(self):
        if any(rec.state == 'active' for rec in self):
            raise UserError('Disconnect the profile before deleting its configuration.')

    def _admin(self):
        self.ensure_one()
        compat.check_access(self, 'write')
        if not self.env.su and not self.env.user.has_group(ADMIN):
            raise AccessError('Only a Connect administrator can manage AI messaging.')
        settings = self.env['connect.settings'].sudo().with_company(self.company_id)
        settings._telnyx_check_binding()
        return settings

    @api.model
    def _dedicated_numbers(self):
        profiles = self.sudo().search([])
        return set(profiles.mapped('whatsapp_id.number') + profiles.mapped('mms_number_id.phone_number'))

    @api.model
    def _owns_inbound_chat(self, payload):
        """Keep private assistant conversations out of the shared contact ledger."""
        if not isinstance(payload, dict):
            return False
        channel = str(payload.get('type') or '').lower()
        if channel not in ('whatsapp', 'rcs'):
            return False
        active = self.sudo().search([('state', '=', 'active')])
        if not active:
            return False
        if payload.get('messaging_profile_id') in active.mapped('profile_sid'):
            return True
        recipients = payload.get('to')
        if isinstance(recipients, dict):
            recipients = [recipients]
        if not isinstance(recipients, list):
            return False
        if channel == 'whatsapp':
            key, senders = 'phone_number', active.mapped('whatsapp_id.number')
        else:
            key, senders = 'agent_id', active.mapped('rcs_id.agent_id')
        return any(isinstance(item, dict) and item.get(key) and item[key] in senders
                   for item in recipients)

    @api.model
    def _check_manual_sender(self, channel, sender):
        if compat.search_count(self.sudo(), [
                ('state', '=', 'active'), (channel + '_id', '=', sender.id)], limit=1):
            raise UserError('This sender is reserved for an AI assistant. Ask a Connect administrator '
                            'to take over the conversation or choose another sender.')

    def _profile(self, settings):
        sid = identifier(self.profile_sid)
        if settings.get_param('telnyx_messaging_profile_id') == sid:
            raise UserError('Create a dedicated profile. The shared Connect SMS profile cannot run an assistant.')
        return resource(settings._telnyx_api_request('GET', 'messaging_profiles/' + sid, timeout=8), sid)

    def _inspect_endpoints(self, settings):
        numbers = settings._telnyx_inventory('messaging_profiles/%s/phone_numbers' % identifier(self.profile_sid))
        phones = {item.get('phone_number'): item for item in numbers.values()}
        expected = set(self.whatsapp_id.mapped('number') + self.mms_number_id.mapped('phone_number'))
        if (len(phones) != len(numbers) or set(phones) != expected
                or any(row.get('messaging_profile_id') != self.profile_sid for row in phones.values())):
            raise UserError('The dedicated profile must contain exactly the selected phone numbers.')
        if self.whatsapp_id:
            sender = self.whatsapp_id
            if (not re.fullmatch(r'\+[1-9][0-9]{7,14}', sender.number or '')
                    or not sender.phone_number_id or not sender.waba_id):
                raise UserError('Synchronize the WhatsApp sender and its business account first.')
            reply = settings._telnyx_api_request('GET', 'whatsapp/phone_numbers/' + sender.number, timeout=8)
            details = reply.get('data') if isinstance(reply, dict) else None
            if (not isinstance(details, dict) or has_errors(reply)
                    or details.get('phone_number') != sender.number
                    or details.get('phone_number_id') != sender.phone_number_id
                    or details.get('waba_id') != sender.waba_id or details.get('enabled') is not True):
                raise UserError('The selected WhatsApp sender is unavailable or its account has changed.')
        if self.mms_number_id:
            item = phones[self.mms_number_id.phone_number]
            capability = (item.get('features') or {}).get('mms')
            if (not self.mms_number_id.active or self.mms_number_id.released_at
                    or self.mms_number_id._release_pending()
                    or not isinstance(capability, dict) or capability.get('domestic_two_way') is not True):
                raise UserError('Use an active number with two-way MMS service.')
        agents = settings._telnyx_inventory('messaging/rcs/agents', key='agent_id')
        attached = {key for key, agent in agents.items() if agent.get('profile_id') == self.profile_sid}
        if attached != set(self.rcs_id.mapped('agent_id')):
            raise UserError('The RCS agents attached to this profile differ from the selected agent.')
        if self.rcs_id and (not self.rcs_id.enabled or self.rcs_id.profile_id != self.profile_sid
                            or agents[self.rcs_id.agent_id].get('enabled') is not True):
            raise UserError('Enable this RCS agent on the same messaging profile and sync it first.')
        return sorted(phones)

    def _inspect(self, settings):
        self.ensure_one()
        self._check_routing()
        agent = self.assistant_id
        if agent._redaction():
            raise UserError('A protected voice assistant cannot manage text conversations.')
        sid = identifier(agent.sid)
        profile = self._profile(settings)
        if (not agent.active or not settings.get_param('telnyx_verify_requests')
                or profile.get('enabled') is not True or profile.get('redaction_enabled')):
            raise UserError('Check assistant availability, signed webhooks and messaging profile privacy.')
        current = profile.get('ai_assistant_id')
        if current and current != sid:
            raise UserError('Another assistant owns this profile. No changes were made.')
        path = 'ai/assistants/' + sid
        remote = resource(settings._telnyx_api_request(
            'GET', path, params={'fetch_dynamic_variables_from_webhook': 'false'}, timeout=8), sid)
        version = identifier(remote.get('version_id'))
        if settings._telnyx_api_request('GET', path + '/canary-deploys', allow_missing=True, timeout=8) is not None:
            raise UserError('Finish the assistant version rollout before connecting messaging.')
        privacy = remote.get('privacy_settings') or {}
        if privacy.get('data_retention') is not True or privacy.get('pii_redaction', 'disabled') != 'disabled':
            raise UserError('This assistant privacy policy is incompatible with messaging. It was left unchanged.')
        features = remote.get('enabled_features')
        if not isinstance(features, list) or 'telephony' not in features:
            raise UserError('Select a synchronized voice assistant with telephony enabled.')
        messaging = remote.get('messaging_settings') or {}
        default = messaging.get('default_messaging_profile_id')
        if 'messaging' in features and default and default != self.profile_sid:
            raise UserError('This assistant already uses another messaging profile.')
        template = self._template_info(remote)
        return {
            'name': profile.get('name') or self.profile_sid, 'profile': self.profile_sid, 'assistant': sid,
            'version': version, 'model': remote.get('model'), 'numbers': self._inspect_endpoints(settings),
            'rcs': self.rcs_id.agent_id, 'template': template, 'connected': current == sid,
            'whatsapp': self.whatsapp_id.phone_number_id, 'waba': self.whatsapp_id.waba_id,
            'default': default, 'messaging': 'messaging' in features,
            'idle': messaging.get('conversation_inactivity_minutes'),
        }

    @staticmethod
    def _template_info(remote):
        tools = [tool for tool in remote.get('tools') or [] if isinstance(tool, dict)
                 and tool.get('type') == 'whatsapp_template']
        if not tools:
            return False
        key = tools[0].get('id') or tools[0].get('tool_id')
        if len(tools) == 1 and tools[0].get('shared') is True and key and IDENTIFIER.fullmatch(str(key)):
            return str(key)
        return 'portal'

    def _prepared(self, plan):
        return plan['messaging'] and plan['default'] == self.profile_sid and plan['idle'] == self.idle_minutes

    def _remember(self, plan):
        state = 'active' if plan['connected'] else 'prepared' if self._prepared(plan) else 'reviewed'
        if self.state == 'active' and state != 'active':
            self._clear_chat_assignments()
        super().write({'review': plan, 'state': state, 'checked_by': self.env.uid,
                       'checked_at': fields.Datetime.now()})

    def _checked_plan(self, settings):
        if (not self.review or self.checked_by != self.env.user
                or self.checked_at < fields.Datetime.now() - timedelta(minutes=15)):
            raise UserError('Run a fresh review under your own account.')
        plan = self._inspect(settings)
        if plan != self.review:
            raise UserError('The profile or assistant changed. Review the current configuration again.')
        return plan

    def action_review(self):
        settings = self._admin()
        self._remember(self._inspect(settings))
        return True

    def action_import_optouts(self):
        settings = self._admin()
        self.flush()
        self.env.cr.execute('SELECT id FROM connect_telnyx_ai_messaging WHERE id=%s FOR UPDATE', [self.id])
        compat.invalidate_recordset(self)
        if (self.state != 'active' or not self.mms_number_id or not self.assistant_id.sid
                or self.company_id not in self.env.companies):
            raise UserError('Select a connected assistant MMS profile in your active company.')
        profile = self._profile(settings)
        if profile.get('ai_assistant_id') != self.assistant_id.sid:
            raise UserError('Review the assistant connection in Telnyx before importing opt-outs.')
        summary = self.env['connect.telnyx.sms.consent']._import_profile_blocks(settings, profile)
        super().write({'optout_summary': summary, 'optout_checked_at': fields.Datetime.now()})
        return True

    def _assistant_options(self):
        return {'enabled_features': ['telephony', 'messaging'],
                'messaging_settings': {'default_messaging_profile_id': self.profile_sid,
                                       'conversation_inactivity_minutes': self.idle_minutes}}

    def action_prepare(self):
        settings = self._admin()
        self.assistant_id._lock_release()
        plan = self._checked_plan(settings)
        if plan['connected'] or self._prepared(plan):
            raise UserError('This profile is already connected or prepared.')
        settings._telnyx_api_request('POST', 'ai/assistants/' + plan['assistant'],
                                     payload=self._assistant_options())
        actual = self._inspect(settings)
        if not self._prepared(actual) or actual['connected'] or actual['template'] != plan['template']:
            raise UserError('Review the remote assistant. Telnyx did not confirm these settings.')
        self._remember(actual)
        self.assistant_id.with_context(skip_telnyx_ai_sync=True).write({'version_id': actual['version']})
        return True

    def action_connect(self):
        settings = self._admin()
        self.assistant_id._lock_release()
        plan = self._checked_plan(settings)
        if plan['connected'] or not self._prepared(plan):
            raise UserError('Prepare this assistant on a disconnected profile first.')
        settings._telnyx_api_request('PATCH', 'messaging_profiles/' + self.profile_sid,
                                     payload={'ai_assistant_id': plan['assistant']})
        actual = self._inspect(settings)
        if actual != dict(plan, connected=True):
            raise UserError('Review this profile in Telnyx. The expected connection could not be confirmed.')
        self._remember(actual)
        return True

    def action_disconnect(self):
        settings = self._admin()
        self.assistant_id._lock_release()
        sid = identifier(self.assistant_id.sid)
        current = self._profile(settings).get('ai_assistant_id')
        if current != sid:
            raise UserError('The profile no longer belongs to this assistant. Review it again.')
        settings._telnyx_api_request('PATCH', 'messaging_profiles/' + self.profile_sid,
                                     payload={'ai_assistant_id': None})
        if self._profile(settings).get('ai_assistant_id', 'unknown') not in (False, None, ''):
            raise UserError('Disconnection is unconfirmed. Check the Telnyx profile before retrying.')
        self._clear_chat_assignments()
        super().write({'state': 'draft', 'review': False, 'checked_at': False, 'checked_by': False})
        return True


class Assistant(models.Model):
    _inherit = ASSISTANT

    messaging_profile_ids = fields.One2many(
        PROFILE, 'assistant_id', string='Messaging profiles', groups=ADMIN, copy=False)

    def _messaging_profile(self):
        self.ensure_one()
        return self.sudo().messaging_profile_ids[:1]

    def _messaging_call_allowed(self, call):
        profile = self._messaging_profile()
        return not profile or bool(call and call._telnyx_route_company() == profile.company_id
                                   and call.telnyx_ai_assistant == self)

    def _messaging_variables(self):
        self.ensure_one()
        variables = self._partner_values(self.env['res.partner'])
        variables.update({'transfer_targets': [], 'unavailable_transfer_targets': [],
                          'transfer_available': False})
        return {'dynamic_variables': variables}

    def _before_assistant_sync(self):
        super()._before_assistant_sync()
        profile = self._messaging_profile()
        # A draft configuration has nothing published yet. It must not block
        # the first push, which supplies the assistant ID for its review.
        if not profile or (not self.sid and profile.state == 'draft'):
            return
        if not self.env.su and profile.company_id not in self.env.companies:
            raise AccessError('Select the company that owns the messaging profile.')
        settings = self.env['connect.settings'].sudo().with_company(profile.company_id)
        settings._telnyx_check_binding()
        plan = profile._inspect(settings)
        if plan['template'] == 'portal':
            raise UserError('Keep the WhatsApp template in the Telnyx tool library before pushing this assistant.')
        if plan['connected'] != (profile.state == 'active') or (
                plan['messaging'] and profile.state not in ('active', 'prepared')) or (
                profile.state in ('active', 'prepared') and (not profile._prepared(plan)
                or plan['template'] != profile.review.get('template'))):
            raise UserError('Review the messaging profile and template before pushing this assistant.')

    def _remote_payload(self):
        payload = super()._remote_payload()
        profile = self._messaging_profile()
        if profile and profile.state in ('active', 'prepared'):
            payload.update(profile._assistant_options())
            template = profile.review.get('template')
            if template and template != 'portal' and template not in payload['tool_ids']:
                payload['tool_ids'].append(template)
            payload['instructions'] += (
                '\nOn text channels answer briefly in the customer’s language. '
                'Never disclose caller history, transfer a voice call or use Odoo business tools in chat.'
            )
            if profile.mms_number_id:
                payload['instructions'] += (
                    '\nDuring a voice call discuss a photo only once it has arrived. '
                    'Describe the visible issue, ask what happened and confirm the details '
                    'before saving them in the request. Never ask for private documents.'
                )
        return payload

    def unlink(self):
        if self.sudo().mapped('messaging_profile_ids'):
            raise UserError('Disconnect and remove the messaging configuration before deleting the assistant.')
        return super().unlink()

    def action_messaging_profile(self):
        self.ensure_one()
        compat.check_access(self, 'write')
        if not self.env.su and not self.env.user.has_group(ADMIN):
            raise AccessError('Only a Connect administrator can manage AI messaging.')
        profile = self.env[PROFILE].search([('assistant_id', '=', self.id)], limit=1)
        return {'type': 'ir.actions.act_window', 'name': 'Assistant Messaging',
                'res_model': PROFILE, 'view_mode': 'form', 'res_id': profile.id,
                'context': {'default_assistant_id': self.id}}


class WhatsAppInitiation(models.Model):
    _inherit = PROFILE

    def _active_channel(self, settings, channel):
        self.ensure_one()
        if self.state != 'active' or not self[channel + '_id']:
            raise UserError('Connect the selected channel first.')
        plan = self._inspect(settings)
        if (not self._prepared(plan) or not plan['connected']
                or any(plan.get(key) != self.review.get(key) for key in
                       ('profile', 'assistant', 'version', 'numbers', 'rcs', 'whatsapp', 'waba', 'template'))):
            raise UserError('Review the current profile, assistant and senders before continuing.')
        return plan

    def action_open_whatsapp(self):
        self._admin()
        if self.state != 'active' or not self.whatsapp_id:
            raise UserError('Connect a WhatsApp profile first.')
        return {'type': 'ir.actions.act_window', 'name': 'Start WhatsApp with AI',
                'res_model': 'connect.telnyx.whatsapp_composer', 'view_mode': 'form', 'target': 'new',
                'views': [(self.env.ref('connect_telnyx.view_ai_whatsapp_start').id, 'form')],
                'context': {'default_ai_profile_id': self.id, 'default_whatsapp_sender_id': self.whatsapp_id.id}}


class WhatsAppReceipt(models.Model):
    _inherit = 'connect.message'

    telnyx_whatsapp_request = fields.Char(copy=False, readonly=True, index='btree_not_null', groups=ADMIN)
    telnyx_whatsapp_conversation = fields.Char(
        'Assistant conversation ID', copy=False, readonly=True, index='btree_not_null', groups=ADMIN)
    telnyx_whatsapp_company = fields.Many2one('res.company', copy=False, readonly=True,
                                             ondelete='restrict', groups=ADMIN)
    telnyx_whatsapp_assistant = fields.Char('Messaging assistant ID', copy=False, readonly=True, groups=ADMIN)

    @api.model_create_multi
    def create(self, vals_list):
        if not self.env.su and any(any(key.startswith('telnyx_whatsapp_') for key in vals) for vals in vals_list):
            raise AccessError('Only Telnyx can create a WhatsApp initiation receipt.')
        return super().create(vals_list)

    def write(self, vals):
        if not self.env.su and (any(key.startswith('telnyx_whatsapp_') for key in vals)
                                or any(self.sudo().mapped('telnyx_whatsapp_request'))):
            raise AccessError('WhatsApp initiation receipts are read-only.')
        return super().write(vals)
