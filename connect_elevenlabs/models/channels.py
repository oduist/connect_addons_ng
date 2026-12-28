from urllib.parse import parse_qs, urlsplit

from odoo.addons.connect.compat import check_access
from odoo import fields, models
from odoo.exceptions import AccessError, ValidationError

from .conversation import display
from .settings import ADMIN, notice


class AgentChannels(models.Model):
    _inherit = 'connect.elevenlabs_agent'

    channel_inventory = fields.Text(readonly=True, copy=False, groups=ADMIN)
    channel_number_id = fields.Char(copy=False, string='Number ID', groups=ADMIN)
    channel_kind = fields.Selection([('phone', 'Phone'), ('whatsapp', 'WhatsApp')], groups=ADMIN,
                                    default='phone', string='Channel')
    channel_messaging = fields.Boolean(default=True, string='Messaging', groups=ADMIN)
    channel_voice_replies = fields.Boolean(string='Audio replies', groups=ADMIN)
    channel_typing = fields.Boolean(string='Typing indicator', groups=ADMIN)
    session_environment = fields.Char(groups=ADMIN, string='Environment')

    def _channel_client(self):
        client = self._release_client()
        check_access(self, 'read')
        if self.company_id not in self.env.companies:
            raise AccessError('Select the company that owns this agent.')
        return client

    def action_channels(self):
        client = self._channel_client()
        if self.channel_kind == 'phone':
            items = client.pages('list_phone_numbers_page_route', 'phone_numbers', query={'page_size': 100})
        else:
            items = client.request('list_whatsapp_accounts')['items']
        rows = []
        for item in items:
            uid = item['phone_number_id']
            owner = 'This Odoo database' if self.env['connect.settings']._elevenlabs_owned('phone', uid) else 'ElevenLabs'
            rows.append({'number_id': uid, 'number': item.get('phone_number'), 'label': item.get('label'),
                         'provider': item.get('provider', 'whatsapp'), 'managed_by': owner,
                         'agent': (item.get('assigned_agent') or {}).get('agent_id') or item.get('assigned_agent_id'),
                         'outbound': item.get('supports_outbound'), 'expired': item.get('is_token_expired')})
        self.channel_inventory = display(rows)
        return True

    def _assign_channel(self, detach):
        client = self._channel_client()
        if not self.channel_number_id:
            raise ValidationError('Enter the ElevenLabs number ID from the inventory.')
        path = {'phone_number_id': self.channel_number_id}
        if self.channel_kind == 'phone':
            remote = client.request('get_phone_number_route', path)
            previous = (remote.get('assigned_agent') or {}).get('agent_id')
            body = {'agent_id': None if detach else self.agent_uid}
            if self.branch_id and not detach:
                body['branch_id'] = self.branch_id
            operation = 'update_phone_number_route'
        else:
            remote = client.request('get_whatsapp_account', path)
            previous = remote.get('assigned_agent_id')
            body = {'assigned_agent_id': None if detach else self.agent_uid}
            if not detach:
                body.update(enable_messaging=self.channel_messaging,
                            enable_audio_message_response=self.channel_voice_replies,
                            enable_typing_indicator=self.channel_typing)
            operation = 'update_whatsapp_account'
        if remote.get('phone_number_id') != self.channel_number_id:
            raise ValidationError('The provider returned an unexpected phone number.')
        if previous and previous != self.agent_uid:
            raise ValidationError('This number belongs to another agent. Detach it there first.')
        if detach and not previous:
            return notice('The number is already detached.')
        client.request(operation, path, body=body)
        return notice('Channel assignment updated.')

    def action_assign_channel(self):
        return self._assign_channel(False)

    def action_detach_channel(self):
        return self._assign_channel(True)

    def action_session(self):
        self._channel_client()
        return {'type': 'ir.actions.client', 'tag': 'connect_elevenlabs.session', 'name': self.name,
                'params': {'agent': self.id, 'name': self.name, 'textOnly': self.text_only}}

    @staticmethod
    def _session_variables():
        # A browser session has no phone leg. Fill the built-in prompt
        # variables without granting access to a customer or the directory.
        return {
            'previous_topics': '', 'previous_conversation_id': '', 'available_extensions': '',
            'users_directory': '', 'greeting': 'Dear customer', 'existing_partner': 'No',
            'partner_name': 'Not registered', 'partner_id': '', 'partner_phone': '', 'partner_tz': '',
            'caller_number': '', 'called_number': '', 'call_id': '', 'channel_sid': '',
            'sip_connect_call_ref': '', 'sip_connect_channel_sid': '',
        }

    def session_voice(self):
        client = self._channel_client()
        if self.text_only:
            raise ValidationError('This agent accepts text only.')
        link = client.request('get_conversation_signed_link', query={
            'agent_id': self.agent_uid, 'branch_id': self.branch_id or None,
            'environment': self.session_environment or None,
        })['signed_url']
        try:
            parsed = urlsplit(link)
            query = parse_qs(parsed.query)
            # The provider signs links with conversation_signature. Older links carried a token.
            signatures = query.get('conversation_signature', []) + query.get('token', [])
            valid = (parsed.scheme == 'wss' and parsed.hostname and parsed.hostname.endswith('.elevenlabs.io')
                     and parsed.username is None and parsed.port in (None, 443) and not parsed.fragment
                     and parsed.path == '/v1/convai/conversation' and len(signatures) == 1
                     and query.get('agent_id', [self.agent_uid]) == [self.agent_uid])
        except (ValueError, TypeError):
            valid = False
        if not valid:
            raise ValidationError('Invalid ElevenLabs conversation endpoint.')
        return {'url': link, 'input': self.user_input_audio_format, 'output': self.output_audio_format,
                'variables': self._session_variables()}

    def session_chat(self):
        client = self._channel_client()
        body = {'agent': {'type': 'persisted', 'agent_id': self.agent_uid},
                'dynamic_variables': self._session_variables()}
        if self.branch_id:
            body['agent']['branch_id'] = self.branch_id
        if uid := self._chat_user_id():
            body['user_id'] = uid
        if self.session_environment:
            body['environment'] = self.session_environment
        if not self._history_disabled():
            self.env['connect.settings']._elevenlabs_check_conflict()
        result = client.request('create_agent_conversation_route', body=body)
        uid = result['conversation_id']
        # Session ownership is server-side, including for zero-retention chat.
        # Do not store chat content in the HTTP session.
        from odoo.http import request
        links = request.session.get('elevenlabs_chats', {})
        request.session['elevenlabs_chats'] = dict(list(links.items())[-9:] + [(uid, self.id)])
        if not self._history_disabled():
            self.env['connect.settings']._elevenlabs_owned('conversation', uid, add=True)
            self.env['connect.elevenlabs_conversation'].sudo().create({
                'uid': uid, 'company_id': self.company_id.id, 'agent': self.id, 'channel': 'chat',
                'status': 'initiated',
            })
        return uid

    def session_turn(self, conversation_id, message=None, turn_id=None, stop=False):
        from odoo.http import request
        client = self._channel_client()
        if request.session.get('elevenlabs_chats', {}).get(conversation_id) != self.id:
            raise AccessError('Open a chat with this agent first.')
        path = {'conversation_id': conversation_id}
        if stop and turn_id:
            client.request('stop_conversation_turn_route', path, body={'turn_id': turn_id})
            return {'status': 'interrupted', 'text': ''}
        if turn_id:
            data = client.request('get_conversation_turn_route', dict(path, turn_id=turn_id))
        else:
            if not isinstance(message, str) or not 1 <= len(message.strip()) <= 8000:
                raise ValidationError('Enter a message of up to 8000 characters.')
            data = client.request('send_conversation_message_route', path, body={
                'input': [{'type': 'user_message', 'content': [{'type': 'text', 'text': message}]}],
                'background': True,
            })
        return {'turn_id': data['turn_id'], 'status': data['status'],
                'text': '\n'.join(item['text'] for item in data.get('output') or [] if item.get('text'))}
