"""Voice Insights is opt-in. Account changes are separate from diagnostics."""

from odoo import fields, models
from odoo.exceptions import AccessError, UserError, ValidationError

from .catalog import check_review, review_values
from .twilio_api import (
    account_sid, paid_request, rejection, reload_form, request, require_admin, require_us1, revision, valid_sid,
)

ADMIN = 'connect.group_admin'
CHANGE = [('keep', 'Keep current value'), ('on', 'Enable'), ('off', 'Disable')]
SWITCHES = ('twilio_insights_enabled', 'twilio_insights_annotations',
            'twilio_insights_changes', 'twilio_insights_reports')
PREFIX = 'twilio_iv_review'


def insights_client(env, switch=None):
    """Call only the selected account. Never follow links embedded in the response."""
    settings = env['connect.settings']
    require_admin(settings, 'read')
    require_us1(env, 'Voice Insights')
    if not valid_sid(account_sid(env), 'AC'):
        raise ValidationError('Configure the Twilio account for Voice Insights.')
    if switch and not settings.get_param(switch):
        raise AccessError('Enable this operation in Voice Insights settings first.')
    client = settings.get_client()
    client.edge = client.region = None
    return client.insights


def feature_state(row, account):
    if (row.account_sid != account or type(row.advanced_features) is not bool
            or type(row.voice_trace) is not bool):
        raise UserError('Unrecognized Voice Insights settings or account.')
    return {'advanced_features': row.advanced_features, 'voice_trace': row.voice_trace}


def features(api, account):
    return feature_state(request('Voice Insights settings', api.settings().fetch), account)


def diagnostics(env):
    api = insights_client(env, 'twilio_insights_enabled').v1
    if not features(api, account_sid(env))['advanced_features']:
        raise UserError('Voice Insights Advanced Features must already be active on this account.')
    return api


def feature_label(values):
    return 'Advanced Features %s · Voice Trace %s' % tuple(
        'on' if values[k] else 'off' for k in ('advanced_features', 'voice_trace'))


class Settings(models.Model):
    _inherit = 'connect.settings'

    twilio_insights_enabled = fields.Boolean('Read call and conference quality', groups=ADMIN)
    twilio_insights_annotations = fields.Boolean('Allow call annotation updates', groups=ADMIN)
    twilio_insights_changes = fields.Boolean('Allow account feature changes', groups=ADMIN)
    twilio_insights_reports = fields.Boolean('Allow Voice Insights reports', groups=ADMIN)
    twilio_iv_advanced = fields.Selection(CHANGE, 'Advanced Features', groups=ADMIN, default='keep')
    twilio_iv_trace = fields.Selection(CHANGE, 'Voice Trace', groups=ADMIN, default='keep')
    twilio_iv_approval = fields.Char('Fee and privacy review', groups=ADMIN, copy=False)
    twilio_iv_status = fields.Char('Account features', groups=ADMIN, readonly=True, copy=False)
    twilio_iv_checked = fields.Datetime('Account checked', groups=ADMIN, readonly=True, copy=False)
    twilio_iv_review_revision = fields.Char(groups=ADMIN, readonly=True, copy=False)
    twilio_iv_review_preview = fields.Text('Proposed change', groups=ADMIN, readonly=True, copy=False)
    twilio_iv_review_checked = fields.Datetime(groups=ADMIN, readonly=True, copy=False)
    twilio_iv_review_reviewer = fields.Many2one('res.users', groups=ADMIN, readonly=True, copy=False)

    def write(self, vals):
        if any(k.startswith(PREFIX + '_') or k in ('twilio_iv_status', 'twilio_iv_checked') for k in vals):
            raise AccessError('Use the Voice Insights actions to refresh account settings.')
        if any(k in vals and any(row[k] != vals[k] for row in self) for k in ('account_sid', 'twilio_region')):
            vals = dict(vals, **dict.fromkeys(SWITCHES, False), twilio_iv_status=False, twilio_iv_checked=False,
                        twilio_iv_advanced='keep', twilio_iv_trace='keep', twilio_iv_approval=False,
                        twilio_iv_sync_status=False, twilio_iv_call_filters=False, twilio_iv_room_filters=False,
                        twilio_iv_tag=False, twilio_iv_route=False, twilio_iv_kind=False)
        if set(vals).intersection((*SWITCHES, 'twilio_iv_advanced', 'twilio_iv_trace', 'twilio_iv_approval')):
            vals = dict(vals, **review_values(self, PREFIX, False, False))
        return super().write(vals)

    def _insights_plan(self):
        require_admin(self)
        self.ensure_one()
        api = insights_client(self.env).v1
        before = features(api, self.account_sid)
        updates = {}
        for key, choice in [('advanced_features', self.twilio_iv_advanced), ('voice_trace', self.twilio_iv_trace)]:
            if choice in ('on', 'off') and before[key] != (choice == 'on'):
                updates[key] = choice == 'on'
        return api, before, updates, revision(self.account_sid, self.twilio_region, before, updates,
                                              self.twilio_iv_approval)

    def action_twilio_insights_check(self):
        _, before, updates, digest = self._insights_plan()
        preview = False
        if updates:
            if not (self.twilio_iv_approval or '').strip():
                raise ValidationError('Review the cost, account scope and data handling before making a change.')
            preview = '%s\nCurrent · %s\nProposed · %s\n%s' % (
                self.account_sid, feature_label(before), feature_label(dict(before, **updates)), self.twilio_iv_approval)
        super().write(dict(review_values(self, PREFIX, digest if updates else False, preview),
                           twilio_iv_status=feature_label(before), twilio_iv_checked=fields.Datetime.now()))
        return reload_form()

    def action_twilio_insights_apply(self):
        check_review(self, PREFIX)
        if not self.twilio_insights_changes:
            raise AccessError('Account feature changes are disabled.')
        api, before, updates, digest = self._insights_plan()
        if not updates or digest != self.twilio_iv_review_revision:
            raise UserError('Account settings changed. Review them again.')

        def submit():
            row = request('Voice Insights update', api.settings().update, **updates)
            if feature_state(row, self.account_sid) != dict(before, **updates):
                raise UserError('Check the remote account settings.')
            return {'state': feature_label(dict(before, **updates))}

        try:
            status = paid_request(self.env, 'InsightSettings', digest, updates, submit)['state']
        except UserError as exc:
            if rejection(exc):
                raise UserError('Twilio rejected the change (%s). Nothing was changed. Correct it and review it again.'
                                % rejection(exc)) from None
            status = 'Update unconfirmed. Check account features before another change.'
        super().write(dict(review_values(self, PREFIX, False, False), twilio_iv_status=status,
                           twilio_iv_advanced='keep', twilio_iv_trace='keep', twilio_iv_approval=False,
                           twilio_iv_checked=fields.Datetime.now()))
        return reload_form()
