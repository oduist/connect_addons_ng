"""One private journal entry per CloudEvent, with no ledger writes on delivery."""

from collections import defaultdict
from datetime import timedelta

from odoo.addons.connect.compat import check_access, has_access
from odoo import api, fields, models, release
from odoo.exceptions import AccessError, UserError

from .stream_payload import EVENT, STREAM, TYPE_NAMES, compare
from .twilio_api import account_sid, reload_form, require_admin, require_us1

UNIQUE = 'UNIQUE(account_sid, event_id)'
DUPLICATE = 'Twilio already delivered this event.'
OUTCOMES = {'match': 'Matches ledger', 'older': 'Ledger advanced', 'missing': 'No matching record',
            'ambiguous': 'Multiple matches', 'different': 'Check status'}


class StreamEvent(models.Model):
    _name = EVENT
    _description = 'Twilio stream event'
    _order = 'occurred desc, fractional desc, id desc'
    _rec_name = 'resource_sid'

    stream_id = fields.Many2one(STREAM, 'Event stream', ondelete='set null', readonly=True, index=True)
    account_sid = fields.Char('Account SID', required=True, readonly=True)
    event_id = fields.Char('Event ID', required=True, readonly=True)
    event_type = fields.Selection(TYPE_NAMES, required=True, readonly=True)
    version = fields.Integer('Schema version', readonly=True, required=True)
    family = fields.Selection([('call', 'Call leg'), ('message', 'Message')], readonly=True, required=True)
    resource_sid = fields.Char('Resource SID', required=True, readonly=True, index=True)
    occurred = fields.Datetime('Event time', readonly=True, required=True, index=True)
    fractional = fields.Integer('Microseconds', readonly=True)
    received = fields.Datetime('Received', readonly=True, required=True, index=True)
    lag = fields.Integer('Delay (s)', readonly=True)
    state_seen = fields.Char('Event status', readonly=True, required=True)
    state_local = fields.Char('Ledger status', readonly=True)
    outcome = fields.Selection(list(OUTCOMES.items()), required=True, readonly=True, index=True)
    checked = fields.Datetime('Last comparison', readonly=True)
    channel_id = fields.Many2one('connect.channel', 'Leg', ondelete='set null', readonly=True, index=True)
    call_id = fields.Many2one('connect.call', 'Call', ondelete='set null', readonly=True, index=True)
    message_id = fields.Many2one('connect.message', 'Message', ondelete='set null', readonly=True, index=True)
    reviewed = fields.Boolean('Reviewed')

    if release.version_info[0] >= 19:
        _delivery = models.Constraint(UNIQUE, DUPLICATE)
    else:
        _sql_constraints = [('delivery', UNIQUE, DUPLICATE)]

    @api.model_create_multi
    def create(self, vals_list):
        raise AccessError('Only signed Twilio deliveries can populate the stream journal.')

    def write(self, vals):
        require_admin(self)
        if set(vals) - {'reviewed'}:
            raise AccessError('Use Compare to update the stream journal.')
        return super().write(vals)

    @api.model
    def _ingest(self, stream, rows):
        now = fields.Datetime.now()
        claimed = []
        # Lock in the same order across overlapping batches. Never update an
        # existing receipt, its arrival time or its review flag on redelivery.
        for row in sorted(rows, key=lambda item: item['event_id']):
            self.env.cr.execute("""
                INSERT INTO connect_twilio_stream_event
                    (account_sid, stream_id, event_id, event_type, version, family, resource_sid,
                     state_seen, occurred, fractional, received, lag, outcome, reviewed,
                     create_date, write_date, create_uid, write_uid)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, 'missing', false, %s, %s, %s, %s)
                ON CONFLICT (account_sid, event_id) DO NOTHING RETURNING id
            """, (stream.account_sid, stream.id, row['event_id'], row['event_type'], row['version'],
                  row['family'], row['resource_sid'], row['state_seen'], row['occurred'], row['fractional'],
                  now, int((now - row['occurred']).total_seconds()), now, now, self.env.uid, self.env.uid))
            result = self.env.cr.fetchone()
            if result:
                claimed.append(result[0])
        self.browse(claimed)._compare()

    def _compare(self):
        for family in ('call', 'message'):
            events = self.filtered(lambda item: item.family == family)
            if not events:
                continue
            voice = family == 'call'
            model, account, sid = (('connect.channel', 'twilio_account_sid', 'sid') if voice else
                                   ('connect.message', 'account_sid', 'message_sid'))
            matches = defaultdict(list)
            # The webhook and cron match by account and SID across all owners.
            # Only administrators can read the resulting links.
            for record in self.env[model].sudo().search([
                    (account, 'in', list(set(events.mapped('account_sid')))),
                    (sid, 'in', list(set(events.mapped('resource_sid'))))]):
                matches[record[account], record[sid]].append(record)
            for event in events:
                candidates = matches[event.account_sid, event.resource_sid]
                values = dict(channel_id=False, call_id=False, message_id=False, state_local=False,
                              outcome='ambiguous' if candidates else 'missing', checked=fields.Datetime.now())
                if len(candidates) == 1:
                    target = candidates[0]
                    if voice:
                        values.update(channel_id=target.id, call_id=target.call.id)
                    else:
                        values['message_id'] = target.id
                    local = target.status or False
                    values.update(state_local=local, outcome=compare(family, event.state_seen, local))
                super(StreamEvent, event).write(values)

    def action_compare(self):
        require_admin(self)
        self._compare()
        return reload_form()

    def action_refresh_record(self):
        """Use the authenticated record adapter. A stream never creates a business record."""
        require_admin(self)
        self.ensure_one()
        require_us1(self.env, 'Event Streams')
        if self.account_sid != account_sid(self.env):
            raise UserError('Select the original Twilio account.')
        self._compare()
        if self.message_id:
            self.message_id.action_twilio_refresh()
        elif self.channel_id and self.call_id:
            leg = self.channel_id
            check_access(leg, 'read')
            check_access(self.call_id, 'read')
            client = self.env['connect.settings'].get_client()
            leg._twilio_apply_snapshot(leg._twilio_fetch(client, self.resource_sid))
        else:
            raise UserError('No unique record. Verify the SID in the Twilio recovery tool first.')
        self._compare()
        return reload_form()

    @api.model
    def _cron_stream_events(self):
        now = fields.Datetime.now()
        self.sudo().search([('outcome', 'in', ['missing', 'different']),
                            ('received', '>=', now - timedelta(days=1))],
                           order='checked asc, id', limit=500)._compare()
        self.sudo().search([('received', '<', now - timedelta(days=30))], order='id', limit=5000).unlink()

    def _hint(self, local):
        self.ensure_one()
        return '%s · %s · %s s' % (self.state_seen, OUTCOMES[compare(self.family, self.state_seen, local)], self.lag)


class Message(models.Model):
    _inherit = 'connect.message'

    twilio_stream_result = fields.Char('Event Streams', compute='_compute_twilio_stream_result',
                                       groups='connect.group_user')

    @api.depends_context('uid', 'company')
    @api.depends('account_sid', 'message_sid', 'status', 'res_model', 'res_id')
    def _compute_twilio_stream_result(self):
        for record in self:
            record.twilio_stream_result = False
            if record.id and record._twilio_can_read_files():
                # Employees have no journal access. Expose only a short hint
                # after checking access to the message itself.
                event = self.env[EVENT].sudo().search([
                    ('message_id', '=', record.id), ('account_sid', '=', record.account_sid),
                    ('resource_sid', '=', record.message_sid)], limit=1)
                if event:
                    record.twilio_stream_result = event._hint(record.status)


class Call(models.Model):
    _inherit = 'connect.call'

    twilio_stream_result = fields.Char('Event Streams', compute='_compute_twilio_stream_result',
                                       groups='connect.group_user')

    @api.depends_context('uid', 'company')
    def _compute_twilio_stream_result(self):
        for record in self:
            record.twilio_stream_result = False
            if record.id and has_access(record, 'read'):
                # Employees have no journal access. Expose only a short hint
                # after checking access to the call itself.
                event = self.env[EVENT].sudo().search([('call_id', '=', record.id)], limit=1)
                leg = event.channel_id
                if (leg and leg.call.id == record.id and leg.sid == event.resource_sid
                        and leg.twilio_account_sid == event.account_sid):
                    record.twilio_stream_result = event._hint(leg.status)
