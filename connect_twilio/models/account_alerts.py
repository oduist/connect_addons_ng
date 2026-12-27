"""Read redacted Twilio diagnostics, separate from a single business call."""

from datetime import datetime, time, timezone

from odoo import fields, models
from odoo.exceptions import AccessError, UserError, ValidationError

from .catalog import ADMIN, check_rows
from .twilio_api import account_sid, read_pages, reload_form, request, require_admin, require_us1, valid_sid
from .voice_history import _digits, _route, _utc

FILTERS = {'twilio_diagnostic_day', 'twilio_diagnostic_sid', 'twilio_diagnostic_legacy'}
OUTPUT = 'twilio_diagnostic_result'
LEVELS = {'0', '1', '2', '3', '4', '5', 'debug', 'info', 'notice', 'warning', 'error', 'warn'}


def diagnostic(row, legacy, day):
    target = row.call_sid if legacy else row.resource_sid
    if not valid_sid(target, '(?:CA|SM|MM|CF|PN|MG|UT|RE|AP|SD|BY)'):
        target = '—'
    stamp = _utc(row.message_date if legacy else row.date_generated)
    if not stamp or day and stamp.date() != day:
        raise UserError('Twilio returned an alert outside the selected day.')
    level = str(row.log if legacy else row.log_level).lower()
    return '%s UTC · %s · %s · code %s · %s · %s' % (
        fields.Datetime.to_string(stamp), row.sid, level if level in LEVELS else '—',
        _digits(row.error_code), _route(row.request_url), target)


class Settings(models.Model):
    _inherit = 'connect.settings'

    twilio_diagnostic_day = fields.Date('Alert day (UTC)', groups=ADMIN, copy=False)
    twilio_diagnostic_sid = fields.Char('Account alert SID', groups=ADMIN, copy=False)
    twilio_diagnostic_legacy = fields.Boolean('Use deprecated account Notifications', groups=ADMIN, copy=False)
    twilio_diagnostic_result = fields.Text('Account diagnostics', groups=ADMIN, readonly=True, copy=False)

    def write(self, vals):
        if OUTPUT in vals:
            raise AccessError('Refresh the Twilio account alerts.')
        if any(key in vals and any(row[key] != vals[key] for row in self) for key in ('account_sid', 'twilio_region')):
            vals = dict(vals, **dict.fromkeys(FILTERS | {OUTPUT}, False))
        elif FILTERS.intersection(vals):
            vals = dict(vals, twilio_diagnostic_result=False)
        return super().write(vals)

    def action_twilio_diagnostics(self):
        self.ensure_one()
        require_admin(self)
        require_us1(self.env, 'Account alerts')
        account = account_sid(self.env)
        sid = self.twilio_diagnostic_sid
        if not valid_sid(account, 'AC') or sid and not valid_sid(sid, 'NO'):
            raise ValidationError('Check the account and NO alert SID.')
        client = self.get_client()
        client.region = client.edge = None
        legacy = self.twilio_diagnostic_legacy
        api = client.notifications if legacy else client.monitor.v1.alerts
        day = None
        if sid:
            item = request('account alert', api(sid).fetch)
            if item.sid != sid:
                raise UserError('Twilio returned a different alert.')
            rows = [item]
        else:
            day = self.twilio_diagnostic_day
            if not day or day > datetime.now(timezone.utc).date():
                raise ValidationError('Choose a UTC day through today or enter one alert SID.')
            dates = (dict(message_date=day) if legacy else
                     dict(start_date=datetime.combine(day, time.min), end_date=datetime.combine(day, time.max)))
            rows = read_pages(api, 'account alerts', **dates)
        check_rows(rows, 'NO', account, 'account alert')
        lines = sorted((diagnostic(r, legacy, day) for r in rows), reverse=True)
        heading = 'Legacy Notifications' if legacy else 'Monitor Alerts'
        info = '%s · %s · %s UTC · %d alerts' % (account, heading, fields.Datetime.now(), len(rows))
        if len(lines) > 100:
            info += ' · most recent 100 shown'
        super().write({OUTPUT: '\n'.join([info] + lines[:100])})
        return reload_form()
