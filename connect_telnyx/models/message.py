# -*- coding: utf-8 -*-
from odoo.addons.connect import compat
import ast
import logging
import re
from types import SimpleNamespace

from markupsafe import Markup
from psycopg2.errors import UniqueViolation
from psycopg2.extensions import TransactionRollbackError
from telnyx import TelnyxError

from odoo import models, api, fields, release, SUPERUSER_ID
from odoo.exceptions import AccessError, UserError, ValidationError
if release.version_info[0] >= 19:
    from odoo.models import Constraint

from .ai_results import IDENTIFIER
from .flow_graph import E164
from .settings import format_connect_response
from .sms_consent import BLOCKED, event_time
from .utils import has_errors
from .ten_dlc import REASONS, delivery_reason

logger = logging.getLogger(__name__)

MASS_SMS = object()
FAILED_STATUSES = ['sending_failed', 'delivery_failed', 'expired']
POOL_PENDING = 'Awaiting Telnyx sender'
FOREIGN_RECEIPTS = ('account_sid', 'voicetel_account_sid', 'bird_message_id', 'infobip_bulk_id')


PROFILE_FIELDS = {'telnyx_sent', 'telnyx_masked', 'telnyx_pooled', 'telnyx_sms_profile_sid', 'telnyx_received_id',
                  'telnyx_tracker_id', 'telnyx_queue_id', 'telnyx_sms_uuid', 'telnyx_exclusions', 'telnyx_received_at', 'telnyx_mailing_ref'}
RECEIPT_ROUTE = {'from_number', 'to_number', 'message_type', 'message_sid', 'sender_user', 'direction',
                 'res_model', 'res_id'}
REPEAT = 'This inbound Telnyx message is already in the ledger.'


def check_message_destination(data, channel, sender, customer, *, delivery=False):
    """Some accounts omit addressing fields. Reject an explicit mismatch or failed submission."""
    if (data.get('cc') or data.get('direction', 'outbound') != 'outbound' or data.get('record_type', 'message') != 'message'
            or data.get('type', channel) != channel):
        raise ValidationError('Unexpected message type or direction.')
    if 'from' in data:
        origin = data['from']
        field = 'agent_id' if channel == 'RCS' else 'phone_number'
        if not isinstance(origin, dict) or origin.get(field) != sender:
            raise ValidationError('Unexpected sender in the message receipt.')
    if 'to' in data:
        targets = data['to']
        if (not isinstance(targets, list) or len(targets) != 1 or not isinstance(targets[0], dict)
                or targets[0].get('phone_number') != customer):
            raise ValidationError('Unexpected recipient in the message receipt.')
        if not delivery and (has_errors(targets[0]) or targets[0].get(
                'status', 'queued') not in ('queued', 'sending', 'sent', 'delivered', 'read')):
            raise ValidationError('Unconfirmed recipient in the message receipt.')


def carrier_hint(error):
    # The SDK prints the response body. Direct requests use carrier_detail: "text (40300, /to)".
    for match in re.finditer(r"""['"]?code['"]?\s*:\s*['"]?(\d{5})\b|\((\d{5})[,)]""", str(error)):
        code = match[1] or match[2]
        hint = BLOCKED if code == '40300' else REASONS.get(code)
        if hint:
            return hint
    return False


def masked(number):
    if not isinstance(number, str) or len(number) < 8:
        return '****'
    if number.endswith('****') and number[:-4].lstrip('+').isdigit():
        return number
    return number[:-4] + '****' if E164.fullmatch(number) else '****'


def whatsapp_content(body):
    """Read the text or tapped option and the file from a native WhatsApp body."""
    kind = body.get('type')
    content = body.get(kind) if isinstance(kind, str) else None
    if not isinstance(content, dict):
        return None, []
    if kind == 'interactive':
        reply = content.get('button_reply') or content.get('list_reply')
        return reply.get('title') if isinstance(reply, dict) else None, []
    if kind == 'button':
        return content.get('text'), []
    return content.get('caption'), chat_file(content.get('url'), content.get('mime_type'))


def rcs_content(body):
    """Read the text or tapped suggestion and the file from an RCS body."""
    reply, upload = body.get('suggestion_response'), body.get('user_file')
    text = body.get('text') or (reply.get('text') if isinstance(reply, dict) else None)
    item = upload.get('payload') if isinstance(upload, dict) else None
    return text, chat_file(item.get('file_uri'), item.get('mime_type')) if isinstance(item, dict) else []


def chat_file(url, mime):
    if not isinstance(url, str) or not url:
        return []
    return [{'url': url, 'content_type': mime if isinstance(mime, str) else False}]


def whatsapp_inbound(payload):
    """Normalize native WhatsApp addresses before the assistant ownership check."""
    target = payload.get('to')
    body = payload.get('body')
    if isinstance(target, str) and E164.fullmatch(target):
        payload = dict(payload, to=[{'phone_number': target}])
    if not isinstance(body, dict):
        return payload
    # Edits and revocations are changes to earlier messages, not new enquiries.
    if body.get('type') in ('edit', 'revoke'):
        return {}
    # Native WhatsApp also exposes the Telnyx message ID inside the body.
    # Never substitute Meta's foreign_id or the webhook delivery ID.
    if 'id' not in payload and 'id' in body:
        payload = dict(payload, id=body['id'])
    source = body.get('from')
    if isinstance(source, str) and E164.fullmatch(source):
        if 'from' not in payload:
            payload = {**payload, 'from': {'phone_number': source}}
        elif not isinstance(payload['from'], dict) or payload['from'].get('phone_number') != source:
            return {}
    text = body.get('text')
    if isinstance(text, dict):
        text = text.get('body')
    label, media = whatsapp_content(body)
    text = text or label
    if not payload.get('text') and isinstance(text, str):
        payload = dict(payload, text=text)
    if not payload.get('media') and media:
        payload = dict(payload, media=media)
    return payload


def text_target(data):
    """Some accounts send one object instead of a one-item recipient list."""
    target = data.get('to')
    if isinstance(target, list) and len(target) == 1:
        target = target[0]
    return target if isinstance(target, dict) else {}


def matches_text_receipt(data, channel, sender, recipient, profile, *, private=False, delivery=False):
    """Validate all supplied addresses without requiring a full carrier response."""
    if (data.get('cc') or data.get('type', channel) != channel or data.get('direction', 'outbound') != 'outbound'
            or data.get('record_type', 'message') != 'message'
            or (profile and data.get('messaging_profile_id', profile) != profile)):
        return False
    if 'from' in data:
        origin = data['from']
        if not isinstance(origin, dict) or origin.get('phone_number') != sender:
            return False
    if 'to' not in data:
        return not delivery
    target = text_target(data)
    if not target or (not delivery and (has_errors(target) or target.get(
            'status', 'queued') not in ('queued', 'deferred', 'sending', 'sent', 'delivered', 'delivery_unconfirmed'))):
        return False
    if 'phone_number' not in target:
        return True
    phone = target['phone_number']
    if not isinstance(phone, str) or not phone:
        return False
    return masked(phone) == recipient if private else phone == recipient


def sdk_receipt(message, channel, sender, recipient, profile=None):
    """Use the SDK's API field names (notably from_) and preserve omitted fields."""
    data = message.to_dict() if hasattr(type(message), 'to_dict') else vars(message)
    sid = message.id
    reported = data.get('messaging_profile_id')
    if (not isinstance(sid, str) or not IDENTIFIER.fullmatch(sid) or has_errors(data)
            or (reported is not None and (not isinstance(reported, str) or not IDENTIFIER.fullmatch(reported)))
            or data.get('cc') or (profile and data.get('messaging_profile_id', profile) != profile)):
        raise ValidationError('Unconfirmed message. Check the Telnyx message log before retrying.')
    if channel == 'SMS':
        if not matches_text_receipt(data, channel, sender, recipient, profile):
            raise ValidationError('Unconfirmed SMS. Check the Telnyx message log before retrying.')
    else:
        kind = data.get('type', channel)
        if not isinstance(kind, str) or not kind.isascii():
            raise ValidationError('Unexpected message type.')
        check_message_destination(dict(data, type=kind.upper()), channel, sender, recipient)
    return {
        'status': text_target(data).get('status', 'sent'),
        'telnyx_sms_profile_sid': reported or profile or False,
    }


class ConnectMessage(models.Model):
    _inherit = 'connect.message'

    telnyx_sent = fields.Boolean(readonly=True, copy=False, groups='base.group_no_one')
    telnyx_pooled = fields.Boolean('Sender pool', readonly=True, copy=False)
    telnyx_masked = fields.Boolean('Content hidden', readonly=True, copy=False)
    telnyx_sms_profile_sid = fields.Char('Sender profile', readonly=True, copy=False, groups='connect.group_admin')
    # A native campaign retry can remove both the queue row and its tracker.
    telnyx_mailing_ref = fields.Integer(readonly=True, copy=False, groups='base.group_no_one')
    telnyx_exclusions = fields.Selection(
        [('check', 'Use exclusion list'), ('skip', 'Exclusion list disabled')],
        readonly=True, copy=False, groups='base.group_no_one')
    telnyx_queue_id = fields.Integer(readonly=True, copy=False, groups='base.group_no_one')
    telnyx_sms_uuid = fields.Char(readonly=True, copy=False, groups='base.group_no_one')
    telnyx_tracker_id = fields.Many2one('mail.notification', readonly=True, copy=False, ondelete='set null',
                                        groups='base.group_no_one')
    telnyx_received_at = fields.Datetime(readonly=True, copy=False, groups='base.group_no_one')
    telnyx_received_id = fields.Char('Inbound Telnyx ID', readonly=True, copy=False, groups='base.group_no_one')

    if release.version_info[0] >= 19:
        _telnyx_inbound_unique = Constraint('UNIQUE(telnyx_received_id)', REPEAT)
    else:
        _sql_constraints = [('telnyx_inbound_unique', 'UNIQUE(telnyx_received_id)', REPEAT)]

    def copy_data(self, default=None):
        compat.check_access(self, 'read')
        if any(row.telnyx_exclusions or row.telnyx_tracker_id or row.telnyx_mailing_ref for row in self.sudo()):
            raise UserError('Queue receipts cannot be duplicated. Open the original message or campaign.')
        if any(row.telnyx_service_call_id or row.telnyx_operator_request or row.telnyx_whatsapp_request
               or row.telnyx_mms_state or row.telnyx_received_id or (row.message_sid and not any(
                   row[key] for key in FOREIGN_RECEIPTS if key in row._fields)) for row in self.sudo()):
            raise UserError('Telnyx receipts cannot be duplicated. Open a new message instead.')
        return super().copy_data(default=default)

    @api.model_create_multi
    def create(self, vals_list):
        if not self.env.su and any(
                any(vals.get(k) or self.env.context.get('default_' + k) for k in PROFILE_FIELDS)
                for vals in vals_list):
            raise AccessError('Only the messaging adapter can create profile receipts.')
        return super().create(vals_list)

    def write(self, vals):
        if not self.env.su and (PROFILE_FIELDS.intersection(vals)
                                or any(row.telnyx_masked or row.telnyx_pooled for row in self)):
            raise AccessError('Telnyx profile receipts are read-only.')
        if not self.env.su and RECEIPT_ROUTE.intersection(vals):
            compat.check_access(self, 'write')
            webhook = self.env.ref('connect.user_connect_webhook')
            if any(row.telnyx_sent or row.telnyx_received_id or row.telnyx_exclusions or row.telnyx_tracker_id or row.telnyx_mailing_ref or (
                    row.create_uid == webhook and row.message_type == 'WhatsApp' and row.message_sid)
                   for row in self.sudo()):
                raise AccessError('The routing of a received message cannot be edited.')
        return super().write(vals)

    @api.model
    def _telnyx_message_document(self, model, record_id, *, post=True, require_write=False):
        """Check the target as the operator before submitting any outbound message."""
        if not record_id:
            return False
        if (not isinstance(model, str) or model not in self.env or self.env[model]._abstract
                or type(record_id) is not int or record_id <= 0):
            raise AccessError('Select an accessible document for this message.')
        document = self.env[model].browse(record_id).exists()
        if not document or not compat.has_access(document, 'read'):
            raise AccessError('Select an accessible document for this message.')
        if require_write or (post and hasattr(document, 'message_post')):
            compat.check_access(document, 'write' if require_write else getattr(document, '_mail_post_access', 'write'))
        return document

    @api.model
    def _telnyx_document_issue(self, model, record_id, **access):
        """Explain a refusal of _telnyx_message_document before the employee writes a message."""
        try:
            self._telnyx_message_document(model, record_id, **access)
        except AccessError:
            label = self.env[model]._description if isinstance(model, str) and model in self.env else 'record'
            return ('The message is saved in the history of this record ({}), and your account cannot edit it. '
                    'Ask an administrator for permission before you write a message here.').format(label)
        return False

    @api.model
    def _telnyx_sms_issue(self, model, record_id):
        # A private profile leaves no copy in the chatter.
        return self._telnyx_document_issue(
            model, record_id, post=not self.env['connect.telnyx.sms.profile']._current()._private())

    @api.depends('status', 'message_type')
    def _compute_status_display(self):
        super()._compute_status_display()
        for row in self:
            # MMS and assistant sends stay unconfirmed when Telnyx has not acknowledged them.
            if row.status in ('delivery_unconfirmed', 'unconfirmed') and row.message_type in ('sms', 'mms', 'WhatsApp', 'RCS'):
                row.status_display = (
                    '<span class="fa fa-question-circle text-warning" role="img" '
                    'aria-label="Delivery unconfirmed" title="Delivery unconfirmed"></span>')

    @api.model
    def _create_telnyx_inbound(self, values):
        """Claim this message before creating a contact or posting in chatter (ADR-032)."""
        ledger = self.with_context({}).sudo()
        try:
            with self.env.cr.savepoint():
                row = ledger.create(values)
                # Only this key can collide. Keep private content out of the
                # conflicting statement and the PostgreSQL error log.
                row.flush(['telnyx_received_id'])
                self.env.cr.execute(
                    'UPDATE connect_message SET telnyx_received_id = %s WHERE id = %s',
                    [values['message_sid'], row.id], log_exceptions=False)
                compat.invalidate_recordset(row, ['telnyx_received_id'])
                return row
        except UniqueViolation as exc:
            if not (exc.diag.constraint_name or '').endswith('telnyx_inbound_unique'):
                raise
            return ledger.browse()

    @api.model
    def _masked_receipt(self, values, payload):
        if values.get('message_type') not in ('sms', 'mms'):
            return False
        phone = values.get('from_number')
        profiles = self.env['connect.telnyx.sms.profile']
        profile = profiles._current()
        if not profile._private() and not (isinstance(phone, str) and '*' in phone):
            # A delayed webhook can still belong to a previously masked profile.
            sid = payload.get('messaging_profile_id')
            if (not isinstance(sid, str) or not sid or sid == profile.profile_sid
                    or not profiles.sudo().search([('profile_sid', '=', sid)], limit=1)._private()):
                return False
        if values.get('message_sid') and values.get('to_number'):
            self._create_telnyx_inbound({
                'from_number': masked(phone), 'to_number': values['to_number'],
                'message_sid': values['message_sid'], 'message_type': values['message_type'], 'status': 'received',
                'telnyx_masked': True, 'telnyx_sms_profile_sid': payload.get('messaging_profile_id'),
            })
        return True

    @api.model
    def _send_from_pool(self, profile, recipient, body):
        if not profile:
            raise ValidationError('Review the Telnyx messaging profile first.')
        self.env['connect.telnyx.sms.consent']._check_send(recipient, False, profile.profile_sid)
        profile._check_pool()
        key = self.env['connect.telnyx.sms.dispatch']._reserve(recipient, profile.profile_sid)
        try:
            response = self.env['connect.settings'].sudo()._telnyx_api_request(
                'POST', 'messages/number_pool', **({'idempotency_key': key} if key else {}),
                payload={'messaging_profile_id': profile.profile_sid,
                         'to': recipient, 'text': body, 'type': 'SMS'})
        except UserError as exc:
            hint = carrier_hint(exc)
            if hint:
                raise ValidationError(hint) from None
            raise ValidationError('Check the Telnyx message log before trying this pool message again.') from None
        item = response.get('data') if isinstance(response, dict) else None
        if (not isinstance(item, dict) or not isinstance(item.get('id'), str)
                or not IDENTIFIER.fullmatch(item['id']) or has_errors(response)
                or item.get('messaging_profile_id', profile.profile_sid) != profile.profile_sid):
            raise ValidationError('Unconfirmed sender pool message. Check the Telnyx message log before retrying.')
        origin = item.get('from')
        actual = origin.get('phone_number') if isinstance(origin, dict) else None
        if (not matches_text_receipt(item, 'SMS', actual, recipient, profile.profile_sid)
                or ('from' in item and (not isinstance(actual, str)
                    or actual not in {line['number'] for line in profile.snapshot['attached']}))):
            raise ValidationError('Unconfirmed sender pool message. Check the Telnyx message log before retrying.')
        return SimpleNamespace(id=item['id'], status=text_target(item).get('status', 'sent')), actual or POOL_PENDING

    def _text_delivery(self, event_type, payload, status):
        """Return validated SMS/MMS changes. The caller selected exactly one ledger row."""
        self.ensure_one()
        pending = self.telnyx_pooled and self.from_number == POOL_PENDING and 'from' in payload
        if self.status in ('received', 'failed', *FAILED_STATUSES):
            return {}
        if self.status == 'delivered' and not (pending and status in ('sent', 'delivered')):
            return {}
        if event_type == 'message.sent':
            if status != 'sent' or (self.status == 'delivery_unconfirmed' and not pending):
                return {}
        elif status not in ('delivered', 'delivery_unconfirmed', *FAILED_STATUSES):
            return {}
        profile_id = self.telnyx_sms_profile_sid
        if self.telnyx_pooled or self.telnyx_mms_state:
            if not profile_id or payload.get('messaging_profile_id') != profile_id:
                return {}
        values = {'status': 'failed' if status in FAILED_STATUSES else status}
        sender = self.from_number
        if pending:
            # Finalization can precede the signed event naming the pool member.
            if self.status == 'delivered' or (self.status == 'delivery_unconfirmed' and status == 'sent'):
                values.clear()
            origin = payload['from']
            sender = origin.get('phone_number') if isinstance(origin, dict) else None
            profile = self.env['connect.telnyx.sms.profile'].search([('profile_sid', '=', profile_id)], limit=1)
            pool = (profile.snapshot or {}).get('attached', [])
            if not isinstance(sender, str) or not E164.fullmatch(sender) or not any(
                    line['number'] == sender and line['company'] for line in pool):
                return {}
            values['from_number'] = sender
        if not matches_text_receipt(payload, self.message_type.upper(), sender, self.to_number, profile_id,
                                    private=self.telnyx_masked, delivery=True):
            return {}
        if values == {'status': self.status}:
            return {}
        return values

    def _chat_delivery(self, event_type, payload, status):
        """Only advance an outbound WhatsApp or RCS receipt for this conversation."""
        self.ensure_one()
        if (self.message_type not in ('WhatsApp', 'RCS') or self.status in ('received', 'read', 'failed', *FAILED_STATUSES)
                or (self.status == 'delivered' and status != 'read')
                or (self.status == 'delivery_unconfirmed' and status == 'sent')
                or (self.telnyx_sms_profile_sid and payload.get(
                    'messaging_profile_id', self.telnyx_sms_profile_sid) != self.telnyx_sms_profile_sid)):
            return {}
        if event_type == 'message.sent':
            if status != 'sent':
                return {}
        elif status not in ('delivered', 'read', 'delivery_unconfirmed', *FAILED_STATUSES):
            return {}
        # A status-only target is valid. Check every address that was supplied.
        target = text_target(payload)
        if not target or self.status == status:
            return {}
        channel = payload.get('type', self.message_type)
        if not isinstance(channel, str) or not channel.isascii():
            return {}
        receipt = dict(payload, type=channel.upper(), to=[{'phone_number': self.to_number, **target}])
        try:
            check_message_destination(receipt, self.message_type.upper(), self.from_number,
                                      self.to_number, delivery=True)
        except ValidationError:
            return {}
        return {'status': 'failed' if status in FAILED_STATUSES else status}

    @api.model
    def _owned_message_addresses(self):
        numbers = self.env['connect.telnyx.number'].sudo().with_context(active_test=False)
        senders = self.env['connect.telnyx.whatsapp_sender'].sudo().with_context(active_test=False)
        return (super()._owned_message_addresses()
                | set(numbers.search([]).mapped('phone_number'))
                | set(senders.search([]).mapped('number')))

    @api.model
    def _telnyx_message_type(self, payload):
        """Map the Telnyx payload type to the connect.message type."""
        payload_type = (payload.get('type') or '').lower()
        if payload_type == 'whatsapp':
            return 'WhatsApp'
        if payload_type == 'rcs':
            return 'RCS'
        return 'mms' if payload_type == 'mms' or payload.get('media') else 'sms'

    @api.model
    def _telnyx_message_values(self, payload):
        """Map a Telnyx v2 message payload to connect.message values."""
        from_info = payload.get('from', {}) or {}
        to_info = text_target(payload)
        media = payload.get('media', []) or []
        is_rcs = self._telnyx_message_type(payload) == 'RCS'
        body = payload.get('body')
        text = payload.get('text')
        if is_rcs and isinstance(body, dict):
            text, files = rcs_content(body)
            media = media or files
        values = {
            'message_sid': payload.get('id'),
            'from_number': from_info.get('phone_number'),
            'to_number': to_info.get('agent_id') if is_rcs and to_info.get('agent_id')
                         else to_info.get('phone_number'),
            'body': text,
            'num_media': len(media),
            'status': 'received',
        }
        if media and self._telnyx_message_type(payload) == 'mms':
            values.update(self._mms_incoming_values(payload))
        elif media:
            values.update({
                'media_url': media[0].get('url'),
                'media_content_type': media[0].get('content_type'),
            })
        return values

    def _telnyx_document_exists(self):
        self.ensure_one()
        return (self.res_id and self.res_model and self.res_model in self.env
                and self.env[self.res_model].browse(self.res_id).exists())

    def _telnyx_allow_reply_fallback(self):
        return True

    @api.model
    def _telnyx_history_domain(self):
        # Ported numbers can retain other providers' documents at the same address.
        # Legacy Telnyx messages have neither a profile nor an inbound key.
        return [(field, '=', False) for field in FOREIGN_RECEIPTS if field in self._fields]

    @api.model
    def _check_new_receipt(self, sid):
        if self._pending_delivery_target(sid) or compat.search_count(self.sudo(), [('message_sid', '=', sid)], limit=1):
            raise ValidationError('Unconfirmed message. Message ID already used. Check delivery in Telnyx.')

    def _track_chat_notification(self, chatter):
        self.ensure_one()
        notification = self.env['mail.notification'].with_context({}).sudo().create({
            'mail_message_id': chatter.id,
            'res_partner_id': self.partner.id, 'sms_number': self.to_number,
            'notification_type': self.message_type, 'is_read': True,
            'notification_status': 'sent' if self.status in ('delivered', 'read') else 'ready',
        })
        self.telnyx_tracker_id = notification

    @api.model
    def _pending_delivery_target(self, sid):
        row = self.sudo().search([('message_sid', '=', sid)], limit=2)
        if len(row) == 1:
            return row.to_number, row.telnyx_masked

    def _mark_campaign_failed(self):
        # Native Retry selects error rows by mailing_id and drops their traces.
        # If vacuum already ran, restore only an unsendable failure marker.
        if not self.telnyx_queue_id or not self.telnyx_mailing_ref or 'mailing.trace' not in self.env:
            return
        trace = self.env['mailing.trace'].sudo().search([
            ('sms_sms_id_int', '=', self.telnyx_queue_id),
            ('mass_mailing_id', '=', self.telnyx_mailing_ref)], limit=1)
        if not trace:
            return
        trace.set_failed(failure_type='sms_server')
        queue = self.env['sms.sms'].sudo()
        row = trace.sms_sms_id
        failure = {'state': 'error', 'failure_type': 'sms_server', 'telnyx_route': {'excluded': True}}
        if row:
            row.write(failure)
        else:
            row = queue.with_context({}).create(dict(failure, telnyx_uuid=self.telnyx_sms_uuid,
                                                     mailing_id=self.telnyx_mailing_ref, number=trace.sms_number))
            trace.write({'sms_sms_id_int': row.id, 'sms_sms_id': row.id})

    @api.model
    def _telnyx_receive(self, event):
        """Process a Telnyx messaging webhook (v2 JSON envelope)."""
        try:
            data = event.get('data', {}) or {}
            event_type = data.get('event_type')
            payload = data.get('payload', {}) or {}
            if event_type == 'message.received':
                if self._telnyx_message_type(payload) == 'WhatsApp':
                    payload = whatsapp_inbound(payload)
                if self.env['connect.telnyx.ai.messaging']._owns_inbound_chat(payload):
                    return ''
                sid = payload.get('id')
                if (not isinstance(sid, str) or not 1 <= len(sid) <= 255 or not sid.isprintable()
                        or sid.strip() != sid or payload.get('direction', 'inbound') != 'inbound'
                        or payload.get('record_type', 'message') != 'message'
                        or not isinstance(payload.get('from'), dict) or not text_target(payload)
                        or compat.search_count(self.sudo(), [('message_sid', '=', sid)], limit=1)):
                    return ''
                logger.info("Received Telnyx inbound message")
                values = self._telnyx_message_values(payload)
                values['message_type'] = self._telnyx_message_type(payload)
                if values['message_type'] == 'WhatsApp':
                    received = event_time(payload.get('received_at')) or event_time(data.get('occurred_at'))
                    if received:
                        values['telnyx_received_at'] = min(received, fields.Datetime.now())
                if not all(isinstance(values[k], str) and values[k] for k in ('from_number', 'to_number')):
                    return ''
                if self._masked_receipt(values, payload):
                    return ''
                from_number = values.get('from_number')
                to_number = values.get('to_number')
                partner = self.env['res.partner'].get_partner_by_number(
                    from_number)
                if partner:
                    values.update({'partner': partner.id})
                # A queued or unconfirmed send cannot have prompted this reply.
                profile = payload.get('messaging_profile_id')
                if profile is not None and (not isinstance(profile, str) or not IDENTIFIER.fullmatch(profile)):
                    return ''
                last_message = self.sudo().search(
                    [
                        ('from_number', '=', to_number),
                        ('to_number', '=', from_number),
                        ('direction', '=', 'outgoing'),
                        ('status', 'in', ('sent', 'delivered', 'read', 'delivery_unconfirmed')),
                        ('has_error', '=', False),
                        ('message_type', 'in', ('sms', 'mms') if values['message_type'] in ('sms', 'mms')
                         else (values['message_type'],)),
                    ] + self._telnyx_history_domain() + ([('telnyx_sms_profile_sid', '=', profile)] if profile else []),
                    order='create_date desc, id desc',
                    limit=1,
                )
                # Vonage and 8x8 also store plain SMS IDs without an adapter
                # field. An unmarked SMS cannot establish a document thread.
                # Fall back to the receiving line, never an older document.
                if (last_message.message_type == 'sms' and not (
                        last_message.telnyx_sent or last_message.telnyx_sms_profile_sid
                        or last_message.telnyx_tracker_id or last_message.telnyx_exclusions)):
                    last_message = self.browse()
                # A keypad send has no document. Never skip it to find an older thread.
                target_msg = last_message if last_message and last_message._telnyx_document_exists() else False
                if target_msg:
                    values.update(res_model=target_msg.res_model, res_id=target_msg.res_id)
                message = self._create_telnyx_inbound(values)
                if not message:
                    return ''
                # Message destination handling
                if not target_msg and (not last_message or last_message._telnyx_allow_reply_fallback()):
                    target_msg = message
                    config = self.env[
                        'connect.telnyx.message_configuration'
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
                            # A database error here must not discard the inbound receipt.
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
                                links = {'res_model': dest_model, 'res_id': new_rec.id}
                                if dest_model == 'res.partner':
                                    links['partner'] = new_rec.id
                                target_msg.write(links)
                            if dest_model == 'res.partner':
                                partner = new_rec
                        except TransactionRollbackError:
                            raise
                        except Exception as e:
                            # Database errors can quote the customer's number.
                            logger.warning(
                                'create_record_from_message failed for %s: %s',
                                dest_model,
                                type(e).__name__,
                            )
                    else:
                        logger.warning(
                            'Destination model %s not found', dest_model
                        )
                # Add message to chatter
                if (
                    target_msg
                    and target_msg.res_model
                    and target_msg.res_id
                ):
                    obj = (
                        self.env[target_msg.res_model]
                        .with_user(SUPERUSER_ID)
                        .browse(target_msg.res_id)
                    )
                    if obj.exists() and hasattr(obj, 'message_post'):
                        body = Markup(
                            "<div class='d-flex flex-row px-1'>"
                            "<span class='px-1'>{}</span></div>"
                        ).format(values.get('body') or '')
                        if message.media_url:
                            body = Markup(
                                "<div class='d-flex flex-row'>"
                                "<span class='px-1'>{}</span>"
                                "<br/>{}</div>"
                            ).format(values.get('body') or '', message.media_widget)
                        link = Markup(
                            '<small><a href="/web#id={}&model=connect.message&view_type=form">'
                            'Message</a></small>'.format(message.id)
                        )
                        body = Markup(str(body) + str(link))
                        mt_comment = self.env.ref('mail.mt_comment').id
                        kwargs = {
                            'body': body,
                            'subtype_id': mt_comment,
                            'message_type': 'sms' if message.message_type == 'mms' else message.message_type,
                        }
                        if partner:
                            kwargs.update({'author_id': partner.id})
                        # A database error in chatter must not discard the inbound receipt.
                        with self.env.cr.savepoint():
                            chatter = obj.with_context(
                                mail_create_nosubscribe=True
                            ).message_post(**kwargs)
                            chatter.connect_message = message
                            self.env[
                                'connect.settings'
                            ].connect_reload_view(target_msg.res_model)
            elif event_type in ['message.sent', 'message.finalized', 'message.read']:
                # Update message status
                logger.info("Received Telnyx delivery status")
                status = text_target(payload).get('status')
                if not isinstance(payload.get('id'), str) or not payload['id'] or not isinstance(status, str) or not status:
                    return ''
                message = (
                    self.env['connect.message']
                    .sudo()
                    .search([('message_sid', '=', payload['id'])], limit=2)
                )
                if event_type == 'message.read' and status != 'read':
                    return ''
                if status not in FAILED_STATUSES and (has_errors(payload) or has_errors(text_target(payload))):
                    return ''
                if not message:
                    self.env['connect.telnyx.delivery']._defer(event_type, payload)
                    return ''
                if len(message) != 1 or message.telnyx_received_id:
                    return ''
                if message.message_type in ('sms', 'mms'):
                    if ((message.telnyx_pooled or message.telnyx_mms_state or message.telnyx_tracker_id)
                            and not self.env['connect.call']._telnyx_signed_event()):
                        return ''
                    updates = message._text_delivery(event_type, payload, status)
                    if not updates:
                        return ''
                else:
                    updates = message._chat_delivery(event_type, payload, status)
                    if not updates:
                        return ''
                if status in FAILED_STATUSES:
                    errors = payload.get('errors') or text_target(payload).get('errors') or []
                    error = errors[0] if isinstance(errors, list) and errors and isinstance(errors[0], dict) else {}
                    updates.update(
                        {
                            'error_code': error.get('code'),
                            'error_message': delivery_reason(error.get('code')) or (
                                False if message.telnyx_masked else error.get('title')),
                            'has_error': True,
                        }
                    )
                previous = message.status
                message.write(updates)
                # Odoo retains the tracker after garbage-collecting the SMS queue row.
                if (message.telnyx_tracker_id or message.telnyx_queue_id) and previous != message.status:
                    if message.status in ('delivered', 'read'):
                        message.telnyx_tracker_id.write({'notification_status': 'sent'})
                    elif message.status == 'failed':
                        # Only an authenticated delivery failure releases the campaign
                        # retry. A timeout with unknown acceptance must stay reserved.
                        self.env['connect.telnyx.sms.dispatch'].sudo().search([
                            ('sms_uuid', '=', message.telnyx_sms_uuid),
                            ('mailing_ref', '!=', False)]).write({'intent_key': False})
                        message._mark_campaign_failed()
                        message.telnyx_tracker_id.write({'notification_status': 'exception', 'failure_type': 'sms_server'})
                    message.telnyx_tracker_id.mail_message_id._notify_message_notification_update()
                if status in FAILED_STATUSES:
                    # Mirror the Twilio status-callback UX: surface the
                    # failure in the chatter of the related record.
                    if (not message.telnyx_tracker_id and message.message_type in ['WhatsApp', 'RCS']
                            and message._telnyx_document_exists()):
                        connect_partner = self.env.ref(
                            "connect.user_connect_webhook").partner_id
                        sender_model = (
                            'connect.telnyx.whatsapp_sender'
                            if message.message_type == 'WhatsApp'
                            else 'connect.telnyx.rcs_agent')
                        address = 'number' if message.message_type == 'WhatsApp' else 'agent_id'
                        sender = self.env[sender_model].sudo().search([(address, '=', message.from_number)], limit=1)
                        if sender:
                            sender._chatter_post(
                                message.res_model, message.res_id,
                                connect_partner.id,
                                'Failed to send this {} message'.format(
                                    message.message_type))
        except TransactionRollbackError:
            # A concurrent receipt may already have finalized this message.
            # Let Odoo re-read the row in a fresh transaction.
            raise
        except Exception as e:
            # Exception text can include customer numbers and message content.
            logger.error('Error handling a Telnyx message event: %s', type(e).__name__)
        return ''

    def _telnyx_default_sms_sender(self):
        number = self.env.user.connect_user.telnyx_outgoing_callerid
        if not number:
            number = self.env['connect.telnyx.outgoing_callerid'].search(
                [('is_default', '=', True)], limit=1)
        if not number or not number.active:
            raise ValidationError('Choose an active outgoing caller ID before sending.')
        return number.number

    def send(
        self,
        recipient,
        body,
        res_id=None,
        res_model=None,
        outgoing_callerid=None,
        **kwargs,
    ):
        if self.env['connect.settings']._get_message_provider() != 'telnyx':
            return super().send(
                recipient, body, res_id=res_id, res_model=res_model,
                outgoing_callerid=outgoing_callerid, **kwargs)
        compat.check_access(self, 'create')
        sender_user = self.env.user
        profile = self.env['connect.telnyx.sms.profile']._current()
        pooled = kwargs.get('telnyx_pool') is True
        private = profile._private()
        batch = self.env.context.get('telnyx_batch') is MASS_SMS
        document = self._telnyx_message_document(res_model, res_id, post=not private and not batch)
        message_data = {
            'telnyx_sent': True, 'message_type': 'sms',
            'to_number': recipient,
            'body': body,
            'sender_user': sender_user.id,
            'res_id': res_id,
            'res_model': res_model,
        }
        if pooled:
            if outgoing_callerid:
                raise ValidationError('Choose a specific number or the sender pool.')
            message, sender = self._send_from_pool(profile, recipient, body)
            message_data.update(status=message.status, telnyx_sms_profile_sid=profile.profile_sid)
        elif outgoing_callerid:
            sender = outgoing_callerid
        else:
            sender = self._telnyx_default_sms_sender()
        if not pooled:
            message = self._telnyx_client_send(recipient, sender, body)
            message_data.update(sdk_receipt(message, 'SMS', sender, recipient, profile._sid()))
        self._check_new_receipt(message.id)
        if private:
            message_data.update(to_number=masked(recipient), res_id=False, res_model=False, body=False)
        partner = self.env['res.partner'] if private else self.env['res.partner'].get_partner_by_number(recipient)
        message_data.update(
            {
                'from_number': sender,
                'telnyx_pooled': pooled,
                'telnyx_masked': private,
                'partner': partner.id,
                'num_media': len(getattr(message, 'media', None) or []),
                'message_sid': message.id,
            }
        )
        if batch:
            route = self.env.context['telnyx_exclusions']
            message_data['telnyx_exclusions'] = 'check' if route.get('use_exclusion_list', True) else 'skip'
            message_data['telnyx_mailing_ref'] = self.env.context.get('telnyx_mailing')
            queue_id = self.env.context['telnyx_queue_id']
            message_data['telnyx_queue_id'] = queue_id
            message_data['telnyx_sms_uuid'] = self.env.context['telnyx_sms_uuid']
            message_data['telnyx_tracker_id'] = self.env['mail.notification'].sudo().search(
                [('sms_id', '=', queue_id)], limit=1).id
        elif isinstance(self.env.context.get('telnyx_retry'), models.BaseModel):
            message_data['telnyx_exclusions'] = self.env.context['telnyx_retry']._retry_exclusions()
        message = self.env['connect.message'].with_context({}).sudo().create(message_data)
        if batch:
            return message.status
        # Telnyx has accepted the SMS. A chatter failure must not discard its receipt.
        if document and not private:
            try:
                with self.env.cr.savepoint():
                    self._post_sms_note(document, message, recipient, body, partner)
            except Exception as e:
                logger.warning('Cannot post SMS message %d in chatter: %s', message.id, type(e).__name__)

    def _post_sms_note(self, document, message, recipient, body, partner):
        if not hasattr(document, 'message_post'):
            return
        link = Markup(
            '<small><a href="/web#id={}&model=connect.message&view_type=form">'
            'Message</a></small>'.format(message.id)
        )
        chatter = document.with_context(mail_create_nosubscribe=True).message_post(
            body=Markup('{}<br/>{}').format(str(body), link),
            subtype_id=self.env.ref('mail.mt_note').id,
            message_type=message.message_type,
            author_id=self.env.user.partner_id.id,
        )
        notification = self.env['mail.notification'].with_context({}).sudo().create([{
            'mail_message_id': chatter.id,
            'res_partner_id': partner.id,
            'sms_number': recipient,
            'notification_type': message.message_type,
            'is_read': True,
            'notification_status': 'sent' if message.status == 'delivered' else 'ready',
        }])
        message.telnyx_tracker_id = notification
        self.env['connect.settings'].connect_reload_view(document._name)

    def _check_sms_route(self, recipient, sender):
        if not isinstance(sender, str) or not E164.fullmatch(sender):
            raise ValidationError('Choose a valid outgoing SMS number.')
        # Retries and default caller IDs bypass the composer's active number list.
        # A caller ID may predate the local DID inventory.
        lines = self.env['connect.telnyx.number'].sudo().with_context(active_test=False).search([
            ('phone_number', '=', sender)])
        if lines and not any(line.active and not line.released_at and not line._release_pending() for line in lines):
            raise ValidationError('Select an active Telnyx number before sending SMS.')
        if sender in self.env['connect.telnyx.ai.messaging']._dedicated_numbers():
            raise ValidationError('This number is reserved for an assistant.')
        return self.env['connect.telnyx.sms.consent']._check_send(recipient, sender)

    def _telnyx_client_send(self, recipient, sender, body):
        compat.check_access(self, 'create')
        profile = self._check_sms_route(recipient, sender)
        private = self.env['connect.telnyx.sms.profile']._current()._private()
        try:
            # A lost response can follow acceptance. Do not replay a billable POST.
            client = self.env['connect.settings']._get_telnyx_client().with_options(max_retries=0)
            key = self.env['connect.telnyx.sms.dispatch']._reserve(recipient, profile)
            response = client.messages.send(
                to=recipient,
                **({'extra_headers': {'Idempotency-Key': key}} if key else {}),
                from_=sender,
                text=body,
                **({'messaging_profile_id': profile} if profile else {}),
            )
            message = response.data
            logger.info('Telnyx message submitted.')
        except TelnyxError as e:
            # Surface the provider error: "invalid from address",
            # "number not in the messaging profile" and friends are
            # actionable, "unexpected error" is not.
            hint = carrier_hint(e)
            if hint:
                raise ValidationError(hint) from None
            if private:
                raise ValidationError('Check delivery in Telnyx before trying again.') from None
            logger.warning('Cannot send a Telnyx message.')
            raise ValidationError(
                'Unable to send the message: {}'.format(
                    format_connect_response(e)))
        if not message or not message.id:
            raise ValidationError(
                'The Telnyx API did not return a message ID.')
        return message

    def _telnyx_mailing(self):
        self.ensure_one()
        receipt = self.sudo()
        if receipt.telnyx_mailing_ref:
            return receipt.telnyx_mailing_ref
        return False

    def _retry_exclusions(self):
        self.ensure_one()
        receipt = self.sudo()
        # Pre-upgrade queue receipts only carry a tracker. Err on the side of exclusion.
        return receipt.telnyx_exclusions or ('check' if receipt.telnyx_tracker_id else False)

    def _check_retry_provider(self, provider):
        super()._check_retry_provider(provider)
        # Check restricted receipt markers only after the ledger ACL check.
        for rec in self.sudo():
            if rec._telnyx_mailing():
                raise ValidationError('Review and retry campaign messages in SMS Marketing.')
            if rec.telnyx_masked or rec.telnyx_pooled or rec.telnyx_mms_state:
                raise ValidationError('Start a new message using the SMS composer.')
            if rec.telnyx_operator_request or rec.telnyx_service_call_id:
                raise ValidationError('Review the original conversation before sending another message.')
            if (provider and rec.status in ['failed'] + FAILED_STATUSES
                    and rec.message_type in ('WhatsApp', 'RCS')
                    and not any(rec[name] for name in FOREIGN_RECEIPTS if name in rec._fields)):
                raise ValidationError('Resend this message from its original channel composer.')
            if provider and provider != 'telnyx' and (rec.telnyx_sent or rec.telnyx_sms_profile_sid):
                raise ValidationError('Select the original messaging provider before retrying.')
            if provider == 'telnyx' and rec.status in ['failed'] + FAILED_STATUSES:
                if any(getattr(rec, field) for field in FOREIGN_RECEIPTS if field in rec._fields):
                    raise ValidationError('Select the original messaging provider before retrying.')
                if rec.message_type != 'sms' or rec.num_media or rec.media_url:
                    raise ValidationError('Resend this message from its original channel composer.')

    def action_retry(self):
        compat.check_access(self, 'read')
        campaigns = {rec._telnyx_mailing() for rec in self}
        if any(campaigns):
            if len(campaigns) != 1 or 'mailing.mailing' not in self.env:
                raise ValidationError('Review and retry each campaign in SMS Marketing.')
            mailing = self.env['mailing.mailing'].browse(campaigns.pop()).exists()
            if not mailing:
                raise ValidationError('The original SMS campaign is no longer available.')
            compat.check_access(mailing, 'read')
            return mailing.get_formview_action()
        if not any(rec.status in ['failed'] + FAILED_STATUSES for rec in self):
            self._check_retry_provider(False)
            return super().action_retry()
        if self.env['connect.settings']._get_message_provider() != 'telnyx':
            return super().action_retry()
        self._check_retry_provider('telnyx')
        # A later opt-out must not roll back the ledger after the first SMS has left Odoo.
        for rec in self:
            if rec.status in ['failed'] + FAILED_STATUSES:
                if rec._retry_exclusions() == 'check':
                    self.env['connect.telnyx.sms.dispatch'].sudo()._check_exclusions(rec.to_number, {})
                original = rec.sudo().telnyx_sms_profile_sid
                current = self._check_sms_route(rec.to_number, rec.from_number)
                if original and current != original:
                    raise ValidationError('Select the original messaging profile before retrying.')
                self._telnyx_message_document(rec.res_model, rec.res_id)
        submitted = 0
        for rec in self:
            if rec.status not in ['failed'] + FAILED_STATUSES:
                continue
            try:
                with self.env.cr.savepoint():
                    self.env['connect.message'].with_context(telnyx_retry=rec).send(
                        recipient=rec.to_number,
                        body=rec.body or '',
                        res_id=rec.res_id or None,
                        res_model=rec.res_model or None,
                        outgoing_callerid=rec.from_number or None,
                    )
            except UserError:
                if not submitted:
                    raise
                # Raising out of the RPC would discard earlier paid receipts (ADR-032).
                return {'type': 'ir.actions.client', 'tag': 'display_notification', 'params': {
                    'title': 'SMS retries stopped', 'type': 'warning', 'sticky': True,
                    'message': (
                        f'Successfully submitted {submitted} SMS. Submission for original message #{rec.id} '
                        'is uncertain. Check the Telnyx message log before retrying. '
                        'No remaining messages were sent.'
                    ),
                }}
            submitted += 1
        return True
