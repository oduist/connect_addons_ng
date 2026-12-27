"""Per-leg Voice diagnostics and deliberate remote log removal (ADR-107)."""

from odoo.addons.connect.compat import check_access
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from urllib.parse import urlsplit

from odoo import api, fields, models
from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.addons.connect.models.channel import CALL_END_STATUSES

from .twilio_api import account_sid, reload_form, request, require_admin, valid_sid

ADMIN = 'connect.group_admin'
ROUTES = frozenset({
    'amd', 'callaction', 'callflow', 'callstatus', 'domain', 'number', 'queue', 'conference',
    'recordingstatus', 'twiml', 'vm_recordingstatus', 'connect.user', 'connect.twilio.callflow',
    'message', 'message_status', 'voice_message', 'usage', 'batch_transcription', 'link_event',
    'live', 'outgoing_callerid',
})


def _utc(value):
    """Only display recognized timestamps, never arbitrary webhook data."""
    if isinstance(value, str):
        try:
            value = parsedate_to_datetime(value)
        except (ValueError, TypeError, OverflowError):
            try:
                value = datetime.fromisoformat(value.replace('Z', '+00:00'))
            except ValueError:
                return None
    if isinstance(value, datetime):
        return value.astimezone(timezone.utc).replace(tzinfo=None) if value.tzinfo else value
    return None


def _digits(value):
    value = str(value)
    return value if value.isascii() and value.isdigit() and len(value) <= 9 else '—'


def _route(url):
    try:
        start = urlsplit(url or '').path.partition('/twilio/webhook/')[2].split('/')[0]
    except (TypeError, ValueError):
        return 'Other'
    return start if start in ROUTES else 'Other'


class Settings(models.Model):
    _inherit = 'connect.settings'

    twilio_legacy_notifications = fields.Boolean('Legacy Call Notifications', groups=ADMIN,
        help='Enable the deprecated per-call list. Use Monitor Alerts when available.')
    twilio_allow_log_deletion = fields.Boolean('Allow remote call log deletion', groups=ADMIN,
        help='Expose irreversible Twilio log and archive removal on ended channels for administrators.')


class Channel(models.Model):
    _inherit = 'connect.channel'

    twilio_event_report = fields.Text('Call events', readonly=True, copy=False, groups=ADMIN)
    twilio_events_at = fields.Datetime('Events checked', readonly=True, copy=False, groups=ADMIN)
    twilio_notification_report = fields.Text('Legacy notifications', readonly=True, copy=False, groups=ADMIN)
    twilio_alert_sid = fields.Char('Alert or notification SID', copy=False, groups=ADMIN)
    twilio_alert_report = fields.Text('Alert details', readonly=True, copy=False, groups=ADMIN)
    twilio_log_deleted_at = fields.Datetime('Twilio call log deleted', readonly=True, copy=False, groups=ADMIN)
    twilio_archive_requested_at = fields.Datetime('Archive deletion requested', readonly=True, copy=False, groups=ADMIN)
    twilio_history_available = fields.Boolean(compute='_compute_twilio_history', groups=ADMIN)
    twilio_show_legacy = fields.Boolean(compute='_compute_twilio_history', groups=ADMIN)
    twilio_show_deletion = fields.Boolean(compute='_compute_twilio_history', groups=ADMIN)

    @api.depends('status', 'twilio_account_sid', 'sid', 'call')
    def _compute_twilio_history(self):
        settings = self.env['connect.settings']
        account = settings.get_param('account_sid')
        legacy = settings.get_param('twilio_legacy_notifications')
        deletion = settings.get_param('twilio_allow_log_deletion')
        for leg in self:
            leg.twilio_history_available = bool(account and leg.twilio_account_sid == account and leg.call
                                                and valid_sid(leg.sid, 'CA') and leg.status in CALL_END_STATUSES)
            leg.twilio_show_legacy = legacy
            leg.twilio_show_deletion = deletion

    def _twilio_admin_leg(self, *, ended=False):
        self.ensure_one()
        require_admin(self)
        if not self.call or self.twilio_account_sid != account_sid(self.env) or not valid_sid(self.sid, 'CA'):
            raise AccessError('Select a channel belonging to the configured Twilio account.')
        check_access(self.call, 'read')
        if ended and self.status not in CALL_END_STATUSES:
            raise UserError('Wait until the call has ended.')
        return self.env['connect.settings']

    def action_twilio_events(self):
        settings = self._twilio_admin_leg(ended=True)
        if self.twilio_log_deleted_at:
            raise UserError('The remote call log was deleted.')
        client = settings.get_client()
        call = self._twilio_fetch(client, self.sid)
        now = fields.Datetime.now()
        end = _utc(call.end_time)
        if call.status not in CALL_END_STATUSES or (end and end + timedelta(minutes=15) > now):
            raise UserError('Twilio makes Call Events available 15 minutes after the call ends.')
        rows = request('call events', client.calls(self.sid).events.list, limit=201, page_size=50)
        lines = []
        for event in rows[:200]:
            req = event.request or {}
            res = event.response or {}
            method = req.get('method')
            stamp = _utc(res.get('date_created'))
            lines.append('%s UTC   %s %s   HTTP %s   %s ms' % (
                fields.Datetime.to_string(stamp) if stamp else '—', method if method in ('GET', 'POST') else '—',
                _route(req.get('url')), _digits(res.get('response_code')), _digits(res.get('request_duration'))))
        if len(rows) > 200:
            lines.append('Showing the first 200 events. Review the remaining events in Twilio.')
        self.write({'twilio_events_at': now, 'twilio_event_report': '\n'.join(lines) or 'No events returned.'})
        return reload_form()

    def _notification_line(self, item, *, monitor=False):
        target = item.resource_sid if monitor else item.call_sid
        if (item.account_sid != self.twilio_account_sid or target != self.sid
                or not valid_sid(item.sid, 'NO')):
            raise UserError('Twilio returned an alert outside this call.')
        stamp = _utc(item.date_generated if monitor else item.message_date)
        level = str(item.log_level if monitor else item.log).lower()
        if level not in {'0', '1', '2', '3', '4', '5', 'debug', 'info', 'notice', 'warning', 'error'}:
            level = '—'
        return '%s UTC   %s   %s   Code %s' % (fields.Datetime.to_string(stamp) if stamp else '—',
                                                item.sid, level, _digits(item.error_code))

    def action_twilio_notifications(self):
        settings = self._twilio_admin_leg(ended=True)
        if not settings.get_param('twilio_legacy_notifications'):
            raise UserError('Legacy Call Notifications are disabled.')
        rows = request('legacy notifications', settings.get_client().calls(self.sid).notifications.list,
                       limit=101, page_size=50)
        lines = [self._notification_line(row) for row in rows[:100]]
        if len(rows) > 100:
            lines.append('Showing the first 100 notifications.')
        self.twilio_notification_report = '\n'.join(lines) or 'No notifications returned.'
        return reload_form()

    def action_twilio_alert(self):
        return self._twilio_read_alert(monitor=True)

    def action_twilio_notification(self):
        return self._twilio_read_alert(monitor=False)

    def _twilio_read_alert(self, *, monitor):
        settings = self._twilio_admin_leg(ended=True)
        sid = (self.twilio_alert_sid or '').strip()
        if not valid_sid(sid, 'NO'):
            raise ValidationError('Enter an alert SID starting with NO and 32 hexadecimal digits.')
        client = settings.get_client()
        if monitor:
            # Alerts has no call filter. Never scan other people's alerts
            # to find a particular call.
            if client.region == 'us1':
                client.region = client.edge = None
            resource = client.monitor.v1.alerts(sid)
        elif settings.get_param('twilio_legacy_notifications'):
            resource = client.calls(self.sid).notifications(sid)
        else:
            raise UserError('Legacy Call Notifications are disabled.')
        item = request('alert details', resource.fetch)
        if item.sid != sid:
            raise UserError('Twilio returned a different alert.')
        self.twilio_alert_report = self._notification_line(item, monitor=monitor)
        return reload_form()

    def _twilio_deletion_client(self):
        settings = self._twilio_admin_leg(ended=True)
        if not settings.get_param('twilio_allow_log_deletion'):
            raise AccessError('Remote call log deletion is disabled.')
        return settings.get_client()

    def action_twilio_delete_log(self):
        client = self._twilio_deletion_client()
        if self.twilio_log_deleted_at:
            raise UserError('The call log was already deleted.')
        current = self._twilio_fetch(client, self.sid)
        if current.status not in CALL_END_STATUSES:
            raise UserError('Twilio still shows this call as active.')
        if not request('call log deletion', client.calls(self.sid).delete):
            raise UserError('Twilio did not confirm deletion.')
        now = fields.Datetime.now()
        self.write({'twilio_log_deleted_at': now, 'twilio_archive_requested_at': now})
        return reload_form()

    def action_twilio_delete_archive(self):
        client = self._twilio_deletion_client()
        if self.twilio_archive_requested_at or not self.twilio_started_at:
            raise UserError('A verified Twilio start date and an undeleted archive are required.')
        if client.region == 'us1':
            client.region = client.edge = None
        archive = client.voice.v1.archived_calls(date=self.twilio_started_at.date(), sid=self.sid)
        if not request('archived call deletion', archive.delete):
            raise UserError('Twilio did not confirm archive deletion.')
        self.twilio_archive_requested_at = fields.Datetime.now()
        return reload_form()
