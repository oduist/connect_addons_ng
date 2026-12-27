"""Administrator-managed Event Streams destination and subscription."""

from odoo.addons.connect import compat
from datetime import timedelta
from uuid import uuid4

from odoo import api, fields, models
from odoo.exceptions import AccessError, UserError, ValidationError

from . import stream_api as remote
from .catalog import ADMIN, check_review, review_values
from .stream_payload import DENIED, EVENT, INVALID, MESSAGE, STREAM, TYPES, TYPE_NAMES, normalize
from .twilio_api import (
    account_sid, callback_url, paid_request, region, rejection, reload_form, require_admin,
    require_us1, valid_sid, verified_callbacks,
)

INPUTS = {'name', 'enabled', 'operation', 'selected', 'schema_version', 'profile'}
MAX_BATCH = 500


class EventStream(models.Model):
    _name = STREAM
    _description = 'Twilio event subscription'

    name = fields.Char('Public description', required=True, default='Voice and Messaging', size=60)
    account_sid = fields.Char('Account SID', required=True, readonly=True, copy=False)
    reference = fields.Char(readonly=True, copy=False)
    destination = fields.Char('Webhook destination', compute='_compute_info')
    enabled = fields.Boolean('Accept signed events', copy=False)
    changes = fields.Boolean('Changes enabled', compute='_compute_info')
    sink_sid = fields.Char('Sink SID', readonly=True, copy=False)
    sink_label = fields.Char('Sink description', readonly=True, copy=False)
    sink_state = fields.Char('Sink status', readonly=True, copy=False)
    subscription_sid = fields.Char('Subscription SID', readonly=True, copy=False)
    subscription_label = fields.Char('Subscription description', readonly=True, copy=False)
    subscribed = compat.Json(readonly=True, copy=False)
    events = fields.Text('Subscribed events', compute='_compute_info')
    operation = fields.Selection(list(remote.OPERATIONS.items()), required=True, default='create_sink')
    profile = fields.Selection(remote.PROFILES, required=True, default='messages')
    selected = fields.Selection(TYPE_NAMES, required=True, default=MESSAGE + 'delivered', string='Event type')
    schema_version = fields.Integer('Schema version', help='Zero uses the newest version supported by Connect.')
    schema_info = fields.Text('Schema catalog', readonly=True, copy=False)
    test_id = fields.Char(readonly=True, copy=False)
    test_at = fields.Datetime('Last signed test', readonly=True, copy=False)
    validated_at = fields.Datetime('Sink verified', readonly=True, copy=False)
    result = fields.Char('Last action', readonly=True, copy=False)
    uncertain = fields.Boolean('Check remote state', readonly=True, copy=False)
    review_preview = fields.Text('Proposed change', readonly=True, copy=False)
    review_revision = fields.Char(readonly=True, copy=False)
    review_checked = fields.Datetime(readonly=True, copy=False)
    review_reviewer = fields.Many2one('res.users', readonly=True, copy=False)

    def _marker(self):
        return 'Odoo %s · ' % self.reference

    def _url(self):
        return callback_url(self.env, 'streams/%d' % self.id, edge=False)

    @api.depends('subscribed')
    def _compute_info(self):
        flag = self.env['connect.settings'].get_param('twilio_manage_event_streams')
        for record in self:
            record.changes = bool(flag)
            record.events = remote.describe(record.subscribed or {})
            try:
                record.destination = record._url() if record.id else False
            except ValidationError:
                record.destination = False

    def _version_number(self):
        version = self.schema_version or TYPES[self.selected][1]
        if not 1 <= version <= TYPES[self.selected][1]:
            raise ValidationError('Unsupported version for this event type.')
        return version

    def _check_account(self):
        require_admin(self)
        self.ensure_one()
        require_us1(self.env, 'Event Streams')
        if not valid_sid(self.account_sid, 'AC') or account_sid(self.env) != self.account_sid:
            raise ValidationError('Use the original Twilio account for this subscription.')

    def _api(self):
        self._check_account()
        client = self.env['connect.settings'].get_client()
        client.region = client.edge = None
        return client.events.v1

    def _save(self, vals):
        return super().write(vals)

    @api.model_create_multi
    def create(self, vals_list):
        require_admin(self, 'create')
        require_us1(self.env, 'Event Streams')
        if any(set(values) - INPUTS for values in vals_list):
            raise AccessError('Create a subscription using the setup fields only.')
        account = account_sid(self.env)
        create_env = self.with_context({key: value for key, value in self.env.context.items()
                                        if not key.startswith('default_') or key[8:] in INPUTS})
        rows = super(EventStream, create_env).create([
            dict(values, account_sid=account, reference=uuid4().hex) for values in vals_list
        ]).with_env(self.env)
        for record in rows:
            record._check_account()
            if record.enabled:
                verified_callbacks(record.env)
                record._url()
        return rows

    def write(self, vals):
        require_admin(self)
        if set(vals) - INPUTS:
            raise AccessError('Use the Event Streams actions to change the remote snapshot.')
        if vals.get('enabled'):
            verified_callbacks(self.env)
            for record in self:
                record._check_account()
                record._url()
        changes = dict(vals, **review_values(self, 'review', False, False))
        if {'selected', 'schema_version'} & set(vals):
            changes['schema_info'] = False
        return super().write(changes)

    @api.ondelete(at_uninstall=False)
    def _protect_sink(self):
        if any(row.sink_sid or row.subscription_sid or row.uncertain for row in self):
            raise UserError('Reconcile and remove the remote subscription and sink before deleting this record.')

    def action_schemas(self):
        info = remote.schema_info(self._api(), self.selected, self._version_number(), catalog=True)
        self._save({'schema_info': info})
        return reload_form()

    def action_read(self):
        data = remote.snapshot(self, self._api())
        if self.sink_sid != data['sink_sid']:
            data.update(test_at=False, test_id=False, validated_at=False)
        self._save(dict(data, **review_values(self, 'review', False, False),
                        uncertain=False, result='Read from Twilio'))
        return reload_form()

    def _recent_test(self):
        now = fields.Datetime.now()
        return self.test_id and self.test_at and now - timedelta(minutes=15) <= self.test_at <= now + timedelta(minutes=1)

    def _plan(self, client):
        if self.uncertain:
            raise UserError('Read the remote state before making another change.')
        if self.operation not in ('unsubscribe', 'delete_sink', 'remove'):
            verified_callbacks(self.env)
        return remote.plan(self, client)

    def action_review(self):
        proposal = self._plan(self._api())
        self._save(review_values(self, 'review', proposal['digest'], proposal['preview']))
        return reload_form()

    def action_apply(self):
        check_review(self, 'review')
        if not self.env['connect.settings'].get_param('twilio_manage_event_streams'):
            raise UserError('Enable Event Streams changes in Twilio settings first.')
        client = self._api()
        proposal = self._plan(client)
        if self.review_revision != proposal['digest']:
            raise UserError('The destination or subscription changed. Review it again.')
        clear = review_values(self, 'review', False, False)
        try:
            result = paid_request(self.env, 'Event Streams', self.id, proposal['digest'],
                                  lambda: remote.apply(self, client, proposal))
        except (UserError, KeyError, TypeError, ValueError, AttributeError) as exc:
            if rejection(exc):
                raise UserError('Twilio rejected the change (%s). Nothing was changed. Correct it and review it again.'
                                % rejection(exc)) from None
            self._save(dict(clear, uncertain=True, result='Unconfirmed. Read Twilio before retrying.'))
            return reload_form()
        if self.operation == 'delete_sink':
            result.update(test_at=False, test_id=False, validated_at=False)
        if self.operation == 'validate':
            result.update(validated_at=fields.Datetime.now(), test_id=False)
        next_step = {'create_sink': 'test', 'test': 'validate', 'validate': 'subscribe',
                     'subscribe': 'add', 'unsubscribe': 'delete_sink', 'delete_sink': 'create_sink'}
        self._save(dict(clear, **result, result=remote.OPERATIONS[self.operation] + ' · Accepted',
                        operation=next_step.get(self.operation, self.operation)))
        return reload_form()

    def action_events(self):
        require_admin(self, 'read')
        self.ensure_one()
        return {'type': 'ir.actions.act_window', 'name': 'Stream events', 'res_model': EVENT,
                'view_mode': 'tree,form', 'domain': [('stream_id', '=', self.id)]}

    def _receive(self, body):
        if (not self or not self.enabled or not self.sink_sid or region(self.env) != 'us1'
                or self.account_sid != self.env['connect.settings'].get_param('account_sid')):
            raise AccessError(DENIED)
        batch = body if isinstance(body, list) else [body]
        if not batch or len(batch) > MAX_BATCH:
            raise ValidationError(INVALID)
        deliveries = [normalize(self, event) for event in batch]
        tests = [row for row in deliveries if 'test' in row]
        if tests:
            last = max(tests, key=lambda row: row['at'])
            now = fields.Datetime.now()
            if last['at'] > now + timedelta(minutes=1):
                raise ValidationError(INVALID)
            if (not self.test_at or self.test_at < last['at'].replace(microsecond=0)) and (
                    not self.validated_at or last['at'] > self.validated_at):
                self._save(dict(test_at=last['at'].replace(microsecond=0), test_id=last['test']))
        self.env[EVENT]._ingest(self, [row for row in deliveries if 'test' not in row])


class Settings(models.Model):
    _inherit = 'connect.settings'

    twilio_manage_event_streams = fields.Boolean('Allow Event Streams changes', groups=ADMIN, copy=False)

    def write(self, vals):
        if any(key in vals and any(row[key] != vals[key] for row in self) for key in ('account_sid', 'twilio_region')):
            vals = dict(vals, twilio_manage_event_streams=False)
        return super().write(vals)
