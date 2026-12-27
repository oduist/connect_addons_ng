"""Route one signed step of a published call flow at a time."""
import logging
import re
import secrets

from markupsafe import Markup

from odoo.addons.connect.compat import filtered_access
from odoo import api, fields, models, tools

from .utils import callback_url
from odoo.addons.connect.models.call import CALL_END_STATUSES
from .ai_gather import answer_card, gather_port, gather_texml, gather_values
from .flow_graph import RESOURCES, spoken_choice
from .flow_version import ADMIN, VERSION
from .queue_agent import SIGNED_DOMAIN
from .ring_group import hangup
from .schedule import check_schedule
from .texml_response import Dial, Gather, VoiceResponse

_logger = logging.getLogger(__name__)


def _origin_stamp(parent, request, keys):
    values = tuple((name, request.get(name)) for name in keys)
    return tools.hmac(parent.sudo().env, 'connect.telnyx.flow.origin', (parent.id, values))


def _gather_origin_matches(parent, request, cursor):
    # SIP callers may be mapped to an extension on the ledger. Compare
    # against the signed form that entered the graph, never a display name.
    origin = cursor.get('origin')
    if not origin or request.get('ParentCallSid'):
        return False
    if any(alias in request and request[alias] != request.get(name)
           for alias, name in (('Caller', 'From'), ('Called', 'To'))):
        return False
    return secrets.compare_digest(origin['stamp'], _origin_stamp(parent, request, origin['keys']))


def menu_port(node, request):
    digits = (request.get('Digits') or '').strip()
    speech = (request.get('SpeechResult') or '').strip().casefold()
    listen = node.get('input', 'dtmf')
    if not digits and not speech:
        return 'silence'
    spoken = spoken_choice(speech) if 'speech' in listen else ''
    matches = []
    for choice in node['choices']:
        phrase = choice.get('speech', '').strip().casefold()
        if (('dtmf' in listen and digits == choice['key'])
                or (spoken and phrase == spoken)):
            return 'key:' + choice['key']
        if spoken and spoken_choice(phrase) == spoken:
            matches.append(choice['key'])
    # Older publications could contain both "Support" and "Support!".
    # Preserve the original match and only fall back to a unique phrase.
    return 'key:' + matches[0] if len(matches) == 1 else 'invalid'


class RoutedCall(models.Model):
    _inherit = 'connect.call'

    telnyx_flow_version = fields.Many2one(VERSION, readonly=True, copy=False,
                                          ondelete='set null', groups=ADMIN, index=True)
    telnyx_flow_cursor = fields.Json(groups=ADMIN, readonly=True, copy=False)

    telnyx_gather_data = fields.Json(groups=ADMIN, readonly=True, copy=False)
    telnyx_gather_summary = fields.Html('AI Gather answers', groups=ADMIN, compute='_gather_summary')

    @api.depends('telnyx_gather_data', 'telnyx_flow_version')
    @api.depends_context('uid', 'allowed_company_ids', 'lang')
    def _gather_summary(self):
        for call in self:
            answers = call.telnyx_gather_data
            if not isinstance(answers, dict) or not answers:
                call.telnyx_gather_summary = False
                continue
            version = filtered_access(call.telnyx_flow_version, 'read')
            nodes = {n['id']: n for n in version.graph or [] if n['type'] == 'ai_gather'}
            positions = {n['id']: i for i, n in enumerate(version.graph or [], 1)}
            call.telnyx_gather_summary = Markup('').join(
                answer_card(key, values, nodes.get(key), version, positions)
                for key, values in answers.items() if isinstance(values, dict) and values)

    def _flow_lock(self):
        self.ensure_one()
        self.flush_recordset()
        self.env.cr.execute('SELECT id FROM connect_call WHERE id=%s FOR UPDATE', [self.id])
        self.invalidate_recordset(['telnyx_flow_version', 'telnyx_flow_cursor', 'answered_user'])

    @api.model
    def _signed_flow_parent(self, request):
        if (self.env.context.get('telnyx_signed_domain') is not SIGNED_DOMAIN
                or self.env.uid != self.env.ref('connect.user_connect_webhook').id
                or not self.env['connect.settings'].sudo().get_param('telnyx_verify_requests')
                or request.get('CallStatus') in CALL_END_STATUSES or not request.get('CallSid')):
            return self.env['connect.channel']
        parent = self.env['connect.channel'].sudo().search([
            ('sid', '=', request['CallSid']), ('parent_channel', '=', False)], limit=1)
        if not parent.call or parent.status in CALL_END_STATUSES:
            return self.env['connect.channel']
        parent.call._flow_lock()
        if parent.call._telnyx_dial_ended(parent.sid):
            return self.env['connect.channel']
        return parent

    @api.model
    def _flow_step(self, token, request):
        parent = self._signed_flow_parent(request)
        if not parent:
            return hangup()
        call = parent.call
        cursor = call.telnyx_flow_cursor or {}
        version = call.telnyx_flow_version
        if (not version or version.state != 'published' or cursor.get('parent') != parent.id
                or not cursor.get('token') or not token.isascii()
                or not secrets.compare_digest(cursor['token'], token)):
            return hangup()
        nodes = {n['id']: n for n in version.graph}
        node = nodes.get(cursor['node'])
        if not node or node['type'] not in ('menu', 'sound', 'ai_gather'):
            return hangup()
        attempt = cursor['attempt']
        if node['type'] == 'ai_gather':
            if not _gather_origin_matches(parent, request, cursor):
                return hangup()
            values = (gather_values(node, request.get('Base64Result'), encoded=True)
                      if request.get('Status') == 'valid' else {})
            port = gather_port(node, values)
            if values and node.get('retain'):
                call.telnyx_gather_data = {**(call.telnyx_gather_data or {}), node['id']: values}
        elif node['type'] == 'menu':
            port = menu_port(node, request)
            if port in ('silence', 'invalid') and attempt < node.get('attempts', 1):
                return version._run(parent, request, node['id'], attempt=attempt + 1, retry=port)
        else:
            port = 'next'
        return version._run(parent, request, node['exits'][port])

    def _flow_queue_exit(self, queue, state, request, *, replay=False):
        self.ensure_one()
        field = 'queue_exit' if replay else 'queue'
        if not self.telnyx_flow_version or not (self.telnyx_flow_cursor or {}).get(field):
            return hangup() if replay else None
        parent = self._signed_flow_parent(request)
        cursor = self.telnyx_flow_cursor
        if (not parent or parent.call != self or parent.id != cursor.get('parent')
                or cursor.get(field) != queue.id or self.telnyx_queue_id != queue
                or state not in ('timeout', 'overflow') or self.telnyx_queue_state != state):
            return hangup()
        version = self.telnyx_flow_version
        if replay:
            # Reuse the current prompt token and cursor, never rewind a
            # caller who has already responded to the next node.
            return version._run(parent, request, cursor['node'], replay=True)
        node = next((n for n in version.graph if n['id'] == cursor['node']), None)
        if not node or node['type'] != 'queue' or node['ref'] != queue.id:
            return hangup()
        return version._run(parent, request, node['exits'][state])


class FlowRouting(models.Model):
    _inherit = VERSION

    def _enter_flow(self, request, params):
        self.ensure_one()
        if self.state != 'published':
            return hangup()
        parent = self.env['connect.call']._signed_flow_parent(request)
        company = parent.call._telnyx_route_company()
        if not parent or (company and self.company_id != company):
            return hangup()
        if parent.call.telnyx_flow_version:
            call = parent.call
            if (call.telnyx_flow_version == self and call.telnyx_queue_state == 'overflow'
                    and (call.telnyx_flow_cursor or {}).get('queue_exit') and call.telnyx_queue_id):
                return call.telnyx_queue_id._replay_exit(call, 'overflow', request)
            return hangup()
        parent.call.telnyx_flow_version = self
        return self._run(parent, request, 'start')

    def _run(self, parent, request, key, attempt=1, retry=None, *, replay=False):
        self.ensure_one()
        nodes = {n['id']: n for n in self.graph}
        flow = self.flow_id
        call = parent.call
        if (call.telnyx_flow_version != self or call._telnyx_route_company() != self.company_id
                or call._telnyx_dial_ended(parent.sid)):
            return hangup()
        clean = {k: v for k, v in request.items() if not k.startswith('Dial')
                 and k not in ('Digits', 'SpeechResult', 'step', 'attempt', 'silence',
                               'Base64Result', 'Base64MessageHistory', 'Status')}
        clean.setdefault('From', parent.caller)
        previous = call.telnyx_flow_cursor or {}
        path = list(previous.get('path', []))
        origin = previous.get('origin')
        if not previous and any(node['type'] == 'ai_gather' for node in self.graph):
            entry = dict(From=request.get('From') or request.get('Caller') or parent.caller,
                         To=request.get('To') or request.get('Called') or parent.called,
                         AccountSid=request.get('AccountSid'), ConnectionId=request.get('ConnectionId'))
            # A Dial action reports the dialed phone as To. The next request names
            # the original line again, so bind only what the call itself confirms.
            direct = entry['To'] in (parent.to, parent.called)
            trusted = {'To': direct, 'From': direct or entry['From'] == parent.caller}
            keys = [name for name, value in entry.items() if value and trusted.get(name, True)]
            origin = {'keys': keys, 'stamp': _origin_stamp(parent, entry, keys)}
        for _ in range(len(nodes)):
            node = nodes.get(key)
            if not node or (not replay and len(path) >= 800):
                return hangup()
            kind, exits = node['type'], node['exits']
            if not replay:
                path.append(key)
            if kind == 'start':
                key = exits['next']
                continue
            target = self._resolve(node, flow)
            if kind in RESOURCES and not target and (kind != 'menu' or node.get('ref')):
                _logger.warning('Missing resource in Telnyx flow version %s, node %s', self.id, key)
                call.telnyx_flow_cursor = {'node': key, 'parent': parent.id, 'path': path}
                return hangup()
            if kind == 'schedule':
                opened, _prompt = check_schedule(target, node, fields.Datetime.now(), call, 'node')
                key = exits['open' if opened else 'closed']
                continue

            if replay:
                cursor = previous
            else:
                cursor = {'node': key, 'parent': parent.id, 'attempt': attempt, 'path': path}
                if origin and kind in ('menu', 'sound', 'ai_gather', 'queue'):
                    cursor['origin'] = origin
                if kind in ('menu', 'sound', 'ai_gather'):
                    cursor['token'] = secrets.token_urlsafe(20)
                elif kind == 'queue':
                    cursor['queue'] = target.id
                if previous.get('queue'):
                    cursor['queue_exit'] = previous['queue']
                call.telnyx_flow_cursor = cursor

            if kind in ('menu', 'sound', 'ai_gather'):
                return self._prompt(node, target, cursor['token'], retry)
            if kind == 'form':
                return flow._render_form(clean)
            if kind == 'employee':
                return target.telnyx_render(request=clean)
            if kind in ('contact', 'number'):
                number = target.phone_sanitized if target else node.get('number')
                return self._dial_number(number, parent)
            if kind in ('group', 'queue', 'extension', 'mailbox', 'ai', 'texml'):
                return target.render(request=clean)
            return hangup()
        return hangup()

    def _prompt(self, node, sound, token, retry):
        flow = self.flow_id
        base = self.env['connect.settings'].get_param('api_url')
        url = callback_url(base, 'telnyx/webhook/flow/' + token)
        if node['type'] == 'ai_gather':
            return gather_texml(node, url)
        voice = flow._get_say_voice()
        response = VoiceResponse()
        if retry:
            message = flow.silence_message if retry == 'silence' else flow.invalid_input_message
            if message:
                response.say(message, voice=voice, language=flow.language)
        if node['type'] == 'sound' and not node.get('skip'):
            sound._play(response)
        else:
            speech = 'speech' in node.get('input', 'dtmf')
            options = {}
            if speech:
                options.update(language=flow.language,
                               hints=', '.join(choice['speech'] for choice in node['choices']))
            timeout = 1 if node['type'] == 'sound' else node.get('timeout', 5)
            gather = Gather(action=url, method='POST', timeout=timeout, input=node.get('input', 'dtmf'),
                            numDigits=node.get('digits', 1), finishOnKey='', **options)
            if sound:
                sound._play(gather)
            else:
                gather.say(node['prompt'], voice=voice, language=flow.language)
            response.append(gather)
        response.redirect(url, method='POST')
        return response

    def _dial_number(self, number, parent):
        cid = self._outgoing(number)
        if not cid or number in (parent.caller, parent.called):
            return hangup()
        settings = self.env['connect.settings']
        base = settings.get_param('api_url')
        attrs = settings._telnyx_dial_recording(self.flow_id.record_calls, parent=parent)
        response = VoiceResponse()
        dial = Dial(callerId=cid, timeout=30, timeLimit=settings.get_param('call_duration_limit'), **attrs)
        dial.number(number, statusCallbackEvent='initiated answered completed',
                    statusCallback=callback_url(base, 'telnyx/webhook/callstatus'))
        response.append(dial)
        response.hangup()
        return response


class DesignerPreview(models.Model):
    _inherit = 'connect.telnyx.callflow'

    def designer_preview(self, graph, layout, inputs, at_dt=False):
        """Trace a path without invoking resource renderers or changing the call ledger."""
        issues = self.designer_validate(graph, layout)
        if issues:
            return {'issues': issues, 'path': []}
        if not isinstance(inputs, dict):
            return {'issues': [{'node': 'start', 'message': 'Invalid preview parameters.'}], 'path': []}
        now = fields.Datetime.to_datetime(at_dt) if at_dt else fields.Datetime.now()
        nodes = {n['id']: n for n in graph}
        path, key = [], 'start'
        for _ in range(len(nodes)):
            node = nodes[key]
            kind = node['type']
            port = ''
            if kind in ('start', 'sound'):
                port = 'next'
            elif kind == 'schedule':
                target = self.env[VERSION]._resolve(node, self)
                opened, _prompt = check_schedule(target, node, now)
                port = 'open' if opened else 'closed'
            elif kind == 'ai_gather':
                port = gather_port(node, gather_values(node, inputs.get(key)))
            elif kind == 'menu':
                value = str(inputs.get(key) or '')
                # Numeric speech can overlap a different DTMF choice.
                if value.startswith('speech:'):
                    sample = {'SpeechResult': value[7:]}
                elif 'dtmf' in node.get('input', 'dtmf') and re.fullmatch(r'[0-9*#]+', value.strip()):
                    sample = {'Digits': value}
                else:
                    sample = {'SpeechResult': value}
                port = menu_port(node, sample)
            elif kind == 'queue':
                port = 'overflow' if inputs.get(key) == 'overflow' else 'timeout'
            path.append({'node': key, 'port': port})
            if not port:
                break
            key = node['exits'][port]
        return {'issues': [], 'path': path}
