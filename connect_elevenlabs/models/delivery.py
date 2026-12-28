"""Authenticated event inbox. No external API or ledger writes on the HTTP path."""
import re
from datetime import timedelta

from psycopg2.extras import Json

from odoo.addons.connect.compat import check_access
from odoo import api, fields, models, release
from odoo.exceptions import AccessError, ValidationError

from ..api.changes import digest
from ..api.client import ProviderError
from ..api.history import history_payload
from .settings import scheduled

EVENTS = {
    'post_call_transcription': 'Transcript',
    'post_call_audio': 'Audio',
    'call_initiation_failure': 'Call initiation failure',
    'answering_machine_detection': 'Answering machine',
    'history': 'History recovery',
}


class Delivery(models.Model):
    _name = 'connect.elevenlabs_event'
    _description = 'ElevenLabs delivery log'
    _order = 'id desc'
    _rec_name = 'conversation_uid'

    fingerprint = fields.Char(required=True, readonly=True, copy=False)
    conversation_uid = fields.Char(readonly=True, index=True)
    operation = fields.Char(readonly=True)
    request_hash = fields.Char(readonly=True, index=True, copy=False, groups='base.group_erp_manager')
    agent = fields.Many2one('connect.elevenlabs_agent', readonly=True, ondelete='set null')
    event_type = fields.Selection([*EVENTS.items(), ('api', 'API request')], required=True, readonly=True)
    payload = fields.Json(groups='base.group_erp_manager', readonly=True, copy=False)
    state = fields.Selection([
        ('pending', 'Pending'), ('retry', 'Waiting to retry'),
        ('done', 'Processed'), ('error', 'Needs attention'), ('ignored', 'Ignored'),
        ('sending', 'Submitting'), ('unknown', 'Check provider'), ('rejected', 'Declined'),
    ], required=True, default='pending', readonly=True, index=True)
    attempts = fields.Integer(default=0, readonly=True)
    due = fields.Datetime(default=fields.Datetime.now, readonly=True, index=True)
    error = fields.Char(readonly=True)

    if release.version_info[0] >= 19:
        _delivery_unique = models.Constraint('UNIQUE(fingerprint)', 'Duplicate delivery.')
    else:
        _sql_constraints = [('delivery_unique', 'UNIQUE(fingerprint)', 'Duplicate delivery.')]

    def init(self):
        super().init()
        self.env.cr.execute('''
            CREATE UNIQUE INDEX IF NOT EXISTS el_one_uncertain_request
            ON connect_elevenlabs_event (request_hash)
            WHERE state IN ('sending','unknown') AND request_hash IS NOT NULL
        ''')

    @api.model_create_multi
    def create(self, vals_list):
        if not self.env.su:
            raise AccessError('Use signed webhook delivery or the history recovery action.')
        return super().create(vals_list)

    def write(self, vals):
        if not self.env.su:
            raise AccessError('Delivery receipts are managed by the server.')
        return super().write(vals)

    @api.ondelete(at_uninstall=False)
    def _unlink_unresolved(self):
        if any(rec.state in ('unknown', 'sending') for rec in self):
            raise ValidationError('Reconcile pending API requests before removing their receipts.')

    @api.model
    def _accept(self, body, history=False):
        if not self.env.su:
            raise AccessError('Privileged ingestion required.')
        if not isinstance(body, dict):
            raise ValidationError('Invalid event.')
        kind = 'history' if history else body.get('type', 'post_call_transcription')
        if not isinstance(kind, str) or kind not in EVENTS or (kind == 'history' and not history):
            raise ValidationError('Unsupported event.')
        data = body.get('data', body)
        uid = data.get('conversation_id') if isinstance(data, dict) else None
        if not isinstance(uid, str) or not re.fullmatch(r'[\w:-]{1,200}', uid, flags=re.ASCII):
            raise ValidationError('Missing conversation ID.')
        agent_uid = data.get('agent_id')
        agents = self.env['connect.elevenlabs_agent']
        if agent_uid:
            if not isinstance(agent_uid, str):
                raise ValidationError('Invalid agent ID.')
            agent = agents._linked_agent(agent_uid)
            if not agent:
                raise AccessError('Unlinked agent.')
        else:
            agent = self.env['connect.elevenlabs_conversation'].search([('uid', '=', uid)], limit=1).agent
        if agent and agent._history_disabled():
            return False
        store_audio = self.env['connect.settings'].get_param('elevenlabs_store_audio')
        if kind == 'post_call_audio' and not store_audio:
            return False
        # A lite event or one without a verified owner is a reference only.
        # Recover it from the official API rather than trusting a supplied URL.
        if not agent:
            data = {'conversation_id': uid}
        else:
            data = history_payload(data, audio=store_audio)
        fingerprint = digest([kind, data, body.get('requested_at') if history else None])
        now = fields.Datetime.now()
        # ON CONFLICT makes two workers claiming the same signed body safe
        # without logging an IntegrityError containing the sensitive payload.
        self.env.cr.execute("""
            INSERT INTO connect_elevenlabs_event
                (fingerprint, conversation_uid, agent, event_type, payload, state,
                 attempts, due, create_uid, write_uid, create_date, write_date)
            VALUES (%s, %s, %s, %s, %s, 'pending', 0, %s, %s, %s, %s, %s)
            ON CONFLICT (fingerprint) DO NOTHING RETURNING id
        """, (fingerprint, uid, agent.id or None, kind, Json(data), now,
              self.env.uid, self.env.uid, now, now))
        row = self.env.cr.fetchone()
        return row[0] if row else False

    def _process(self):
        self.ensure_one()
        uid = self.conversation_uid
        data = self.payload or {}
        kind = self.event_type
        target = self.env['connect.elevenlabs_conversation']
        if not data or kind not in EVENTS or (self.agent and self.agent._history_disabled()):
            return False
        if target.search_count([('uid', '=', uid), ('purged', '=', True)]):
            return False
        if not self.agent or kind == 'history' or (
                kind == 'post_call_transcription' and (
                    not data.get('metadata') or ('transcript' not in data and not data.get('analysis')))):
            detail = self.env['connect.settings']._elevenlabs_api().request(
                'get_conversation_history_route', {'conversation_id': uid})
            if detail.get('conversation_id') != uid:
                raise ValidationError('History did not match delivery.')
            data = detail
        agent = self.env['connect.elevenlabs_agent']._linked_agent(data.get('agent_id')) if data.get('agent_id') else self.agent
        if not agent or agent._history_disabled() or (self.agent and self.agent != agent):
            return False
        if not data.get('agent_id'):
            data = dict(data, agent_id=agent.agent_uid)
        if kind == 'post_call_audio' and not data.get('full_audio'):
            if not self.env['connect.settings'].get_param('elevenlabs_store_audio'):
                return False
            data = dict(data, full_audio=target._download_audio(uid))
        target._ingest(agent, data, kind)
        return True

    def _try_process(self):
        self.ensure_one()
        attempts = self.attempts + 1
        try:
            with self.env.cr.savepoint():
                state = 'done' if self._process() else 'ignored'
                self.write({'state': state, 'attempts': attempts, 'payload': False, 'error': False})
        except Exception as exc:
            self.write({
                'state': 'retry' if attempts < 6 else 'error', 'attempts': attempts,
                'error': str(exc) if isinstance(exc, ProviderError) else 'Processing failed (%s)' % type(exc).__name__,
                'due': fields.Datetime.now() + timedelta(minutes=min(60, 2 ** attempts)),
            })

    def action_reconciled(self):
        self.env['connect.settings']._check_elevenlabs_admin()
        self.ensure_one()
        if self.event_type != 'api' or self.state != 'unknown':
            raise ValidationError('Only an ambiguous API submission can be closed here.')
        check_access(self, 'write')
        self.sudo().write({'state': 'ignored', 'error': 'Reconciled by an administrator.'})
        return True

    def action_retry(self):
        self.env['connect.settings']._check_elevenlabs_admin()
        check_access(self, 'write')
        pending = self.sudo().filtered(lambda event: event.payload and event.state in ('retry', 'error'))
        pending.write({'state': 'pending', 'due': fields.Datetime.now(), 'attempts': 0})
        return True

    @api.model
    def _cron_process(self, limit=30):
        if not self.env['connect.settings'].sudo().get_param('elevenlabs_enabled'):
            return
        self.sudo().search([
            ('event_type', '=', 'api'), ('state', '=', 'sending'),
            ('due', '<=', fields.Datetime.now()),
        ]).write({'state': 'unknown', 'error': 'Interrupted. Check the provider before resubmitting.'})
        # Claim one event at a time. Payloads can hold 32 MiB of audio, and an
        # interrupted worker must not repeat the events it already finished.
        for _index in range(limit):
            self.flush_model(['state', 'due'])
            self.env.cr.execute("""
                SELECT id FROM connect_elevenlabs_event
                 WHERE state IN ('pending', 'retry') AND due <= %s
                 ORDER BY id LIMIT 1 FOR UPDATE SKIP LOCKED
            """, (fields.Datetime.now(),))
            row = self.env.cr.fetchone()
            if not row:
                break
            self.sudo().browse(row[0])._try_process()
            if scheduled(self.env):
                if release.version_info[0] >= 19:
                    if not self.env['ir.cron']._commit_progress(1):
                        break
                else:
                    self.env.cr.commit()
