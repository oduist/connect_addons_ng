"""Profile-wide Telnyx SMS/MMS subscription events."""
from datetime import datetime, timezone

from psycopg2.errors import UniqueViolation

from odoo import api, fields, models, release
from odoo.exceptions import AccessError, ValidationError
if release.version_info[0] >= 19:
    from odoo.models import Constraint

from .ai_results import IDENTIFIER
from .flow_graph import E164


MODEL = 'connect.telnyx.sms.consent'
STOP = {'STOP', 'STOPALL', 'STOP ALL', 'UNSUBSCRIBE', 'CANCEL', 'END', 'QUIT',
        'REVOKE', 'OPT OUT', 'OPTOUT', 'OPT-OUT'}
START = {'START', 'UNSTOP'}
REPEAT = 'This subscription event has already been processed.'
BLOCKED = 'This recipient opted out of SMS and MMS on this messaging profile. Wait for them to opt in again.'


def event_time(value):
    try:
        when = datetime.fromisoformat(value.replace('Z', '+00:00'))
        if when.tzinfo:
            return when.astimezone(timezone.utc).replace(tzinfo=None)
    except (ValueError, TypeError, AttributeError, OverflowError):
        pass
    return None


class SmsConsent(models.Model):
    _name = MODEL
    _description = 'Telnyx SMS subscription event'
    _order = 'occurred_at desc, microsecond desc, blocked desc, id desc'
    _rec_name = 'recipient'

    profile_sid = fields.Char('Messaging profile', readonly=True, required=True, index=True)
    recipient = fields.Char(readonly=True, required=True, index=True)
    sender = fields.Char('Received on', readonly=True, required=True)
    message_sid = fields.Char('Message ID', readonly=True, required=True)
    occurred_at = fields.Datetime('Event time', readonly=True, required=True)
    microsecond = fields.Integer(readonly=True)
    blocked = fields.Boolean('Opted out', readonly=True)
    operation = fields.Selection([('stop', 'Opted out'), ('start', 'Opted back in')],
                                 readonly=True, required=True)

    if release.version_info[0] >= 19:
        _message_unique = Constraint('UNIQUE(message_sid)', REPEAT)
    else:
        _sql_constraints = [('message_unique', 'UNIQUE(message_sid)', REPEAT)]

    @api.model_create_multi
    def create(self, vals_list):
        raise AccessError('Subscription changes require a signed Telnyx event.')

    def write(self, vals):
        raise AccessError('Subscription history is read-only.')

    @api.ondelete(at_uninstall=False)
    def _keep_history(self):
        raise AccessError('Subscription history is read-only.')

    @api.model
    def _profile_for(self, sender):
        dedicated = self.env['connect.telnyx.ai.messaging'].sudo().search([
            ('mms_number_id.phone_number', '=', sender), ('state', '=', 'active')], limit=2)
        if len(dedicated) > 1:
            raise ValidationError('The SMS sender belongs to more than one profile.')
        return (dedicated.profile_sid if dedicated else
                self.env['connect.settings'].sudo().get_param('telnyx_messaging_profile_id'))

    @api.model
    def _latest(self, recipient, profile):
        return self.sudo().search([('recipient', '=', recipient),
                                   ('profile_sid', '=', profile)], limit=1)

    @api.model
    def _check_send(self, recipient, sender, profile=None):
        if not isinstance(recipient, str) or not E164.fullmatch(recipient):
            raise ValidationError('Use the full recipient number in E.164 format with a leading +.')
        profile = profile or self._profile_for(sender)
        if not profile:
            if self.sudo().search_count([('recipient', '=', recipient), ('blocked', '=', True)], limit=1):
                raise ValidationError('Confirm the messaging profile before sending to this recipient.')
        elif self._latest(recipient, profile).blocked:
            raise ValidationError(BLOCKED)
        return profile

    @api.model
    def _receive(self, data):
        """Consume control messages even in legacy unsigned mode, without changing consent."""
        payload = data.get('payload')
        if (data.get('event_type') != 'message.received' or not isinstance(payload, dict)
                or str(payload.get('type') or 'sms').lower() not in ('sms', 'mms')):
            return False
        keyword = str(payload.get('text') or '').strip().upper()
        operation = str(payload.get('autoresponse_type') or '').upper()
        if operation == 'STOP' or keyword in STOP:
            blocked = True
        elif operation == 'START' or (not operation and keyword in START):
            blocked = False
        else:
            return operation == 'HELP' or keyword == 'HELP'
        if not self.env['connect.call']._telnyx_signed_event():
            return True
        source, target = payload.get('from'), payload.get('to')
        if isinstance(target, list) and len(target) == 1:
            target = target[0]
        if not isinstance(source, dict) or not isinstance(target, dict):
            return True
        recipient, sender = source.get('phone_number'), target.get('phone_number')
        sid, profile = payload.get('id'), payload.get('messaging_profile_id')
        at = event_time(data.get('occurred_at') or payload.get('received_at'))
        if (not at or not all(isinstance(s, str) and E164.fullmatch(s) for s in (recipient, sender))
                or not all(isinstance(s, str) and IDENTIFIER.fullmatch(s) for s in (profile, sid))
                or profile != self._profile_for(sender)):
            return True
        log = self.with_context({}).sudo()
        if log.search_count([('message_sid', '=', sid)], limit=1):
            return True
        try:
            with self.env.cr.savepoint():
                event = super(SmsConsent, log).create([{
                    'sender': sender, 'recipient': recipient, 'profile_sid': profile,
                    'occurred_at': at.replace(microsecond=0), 'microsecond': at.microsecond,
                    'blocked': blocked, 'operation': 'stop' if blocked else 'start',
                    'message_sid': sid,
                }])
        except UniqueViolation:
            return True
        if blocked and log._latest(recipient, profile) == event:
            event._stop_sending()
        return True

    def _stop_sending(self):
        self.ensure_one()
        self.env['connect.telnyx.scheduled_call']._revoke_sms(self)
