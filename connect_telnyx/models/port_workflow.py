"""One-shot changes to an explicitly reviewed single-number port order."""
from datetime import timedelta
import logging
from uuid import uuid4

from odoo import api, fields, models, tools
from odoo.exceptions import UserError

from .order_requirement import _identifier, _previous, _request
from .utils import has_errors
from .port import PORT, INTERNAL, TERMINAL, INVALID, _instant


_log = logging.getLogger(__name__)
EDITABLE = ('draft', 'exception')
TASKS = [
    ('draft', 'Create carrier draft'), ('subscriber', 'Customer and address'),
    ('loa', 'Upload authorization'), ('invoice', 'Upload invoice'), ('attach', 'Link documents'),
    ('date', 'Request cutover'), ('reply', 'Send comment'), ('submit', 'Submit for porting'),
]
REVIEW = 'Refresh and review the current order before continuing.'
DISABLED = 'Enable paid number operations and porting in Telnyx settings after reviewing this database.'
PENDING = 'Check this request in Mission Control and refresh. Do not send it again.'


def _complete_page(settings, path, limit=100):
    response = _request(settings, 'GET', path, params={'page[size]': limit}, envelope=True)
    rows = response.get('data') if isinstance(response, dict) else None
    meta = response.get('meta') or {} if isinstance(response, dict) else {}
    if (not isinstance(rows, list) or not isinstance(meta, dict) or meta.get('total_pages', 1) not in (0, 1)
            or meta.get('total_results', len(rows)) != len(rows) or len(rows) > limit
            or not all(isinstance(item, dict) for item in rows)):
        raise UserError('Incomplete response. Review this case in Mission Control.')
    return rows


class Settings(models.Model):
    _inherit = 'connect.settings'

    telnyx_allow_ports = fields.Boolean('Allow porting changes', groups='connect.group_admin', copy=False,
                                       help='Also requires paid number operations. Checks remain available without this.')


class Port(models.Model):
    _inherit = PORT

    operations_enabled = fields.Boolean(compute='_compute_operations_enabled')
    pending = fields.Selection(TASKS, string='Verify with Telnyx', readonly=True, copy=False)
    pending_at = fields.Datetime(string='Requested', readonly=True, copy=False)
    request_ref = fields.Char('Request reference', readonly=True, copy=False)
    request_digest = fields.Char(readonly=True, copy=False)
    staged_loa = fields.Char('New authorization ID', readonly=True, copy=False)
    staged_invoice = fields.Char('New invoice ID', readonly=True, copy=False)
    review_token = fields.Char(compute='_compute_operations_enabled')

    @api.depends('carrier_id', 'state', 'pending', 'fingerprint', 'available', 'checked',
                 'staged_loa', 'staged_invoice', 'lookup_sid')
    @api.depends_context('uid', 'company')
    def _compute_operations_enabled(self):
        settings = self.env['connect.settings']
        enabled = (settings.get_param('telnyx_allow_orders') and settings.get_param('telnyx_allow_ports')
                   and settings._telnyx_binding_state() == 'ready')
        for case in self:
            case.operations_enabled = bool(enabled and case.company_id == self.env.company)
            case.review_token = case._review_token() if case.id and isinstance(case.id, int) else False

    def _review_token(self):
        return tools.hmac(self.sudo().env, 'connect.telnyx.port.review', (
            self.id, self.env.uid, self.company_id.id, self.account, self.carrier_id, self.fingerprint,
            self.state, self.pending, self.request_ref, self.lookup_sid, self.available, str(self.checked),
            self.staged_loa, self.staged_invoice))

    def _confirm_review(self):
        self._lock()
        if self.env.context.get('port_review') != self._review_token():
            raise UserError(REVIEW)

    @api.ondelete(at_uninstall=False)
    def _keep_pending(self):
        for case in self:
            case._lock()
            if case.pending:
                raise UserError(PENDING)

    def _change_settings(self):
        self._lock()
        settings = self.env['connect.settings']
        if not (settings.get_param('telnyx_allow_orders') and settings.get_param('telnyx_allow_ports')):
            raise UserError(DISABLED)
        return self._settings()

    def _windows(self, settings):
        rows = _complete_page(settings, 'porting_orders/%s/allowed_foc_windows' % self.carrier_id)
        spans = []
        for row in rows:
            start = _instant(row.get('started_at') or row.get('start_time'))
            end = _instant(row.get('ended_at') or row.get('end_time'))
            if not start or not end or end < start:
                raise UserError('Invalid cutover windows. Check Mission Control.')
            if end > fields.Datetime.now():
                spans.append((start, end))
        return sorted(set(spans))

    def _comments(self, settings):
        rows = _complete_page(settings, 'porting_orders/%s/comments' % self.carrier_id)
        if any(row.get('porting_order_id') != self.carrier_id or not isinstance(row.get('body'), str)
               or not _instant(row.get('created_at')) for row in rows):
            raise UserError(INVALID)
        return sorted(rows, key=lambda row: _instant(row['created_at']), reverse=True)

    def _current(self, settings):
        if not self.carrier_id:
            raise UserError(REVIEW)
        status = self._read_order(settings, self.carrier_id)
        if status['fingerprint'] != self.fingerprint:
            raise UserError(REVIEW)

    def _preflight(self, settings, task, payload):
        if task == 'draft':
            if (self.carrier_id or self.lookup_sid or self.available != 'yes' or not self.checked
                    or self.checked + timedelta(days=1) < fields.Datetime.now()):
                raise UserError('Check portability again and clear any existing order ID.')
            if self._find_order(settings):
                raise UserError('An existing port order was found. Refresh this case.')
            return
        self._current(settings)
        if task == 'reply':
            if self.state in TERMINAL:
                raise UserError(REVIEW)
            return
        if self.state not in EDITABLE:
            raise UserError('Edit only a draft or an order returned for corrections.')
        if task == 'date':
            when = _instant(payload['activation_settings']['foc_datetime_requested'])
            if (when <= fields.Datetime.now() or
                    not any(start <= when <= end for start, end in self._windows(settings))):
                raise UserError('Choose a future time in a current carrier window.')
        if task == 'submit' and (not self.requirements_met or self.missing or self.staged_loa or self.staged_invoice):
            raise UserError('Resolve the carrier requirements and link any uploaded documents first.')

    def _stage(self, task, payload):
        settings = self._change_settings()
        if self.pending:
            raise UserError(PENDING)
        self._preflight(settings, task, payload)
        reference = self.reference if task == 'draft' else 'port-' + uuid4().hex
        digest = tools.hmac(self.sudo().env, 'connect.telnyx.port.body', (reference, payload.get('body', '')))
        self._update(pending=task, pending_at=fields.Datetime.now(), request_ref=reference, request_digest=digest)
        self._log('Requested · ' + dict(TASKS)[task])
        registry, uid, company, case_id = self.env.registry, self.env.uid, self.env.company.id, self.id

        # A committed pending flag survives a lost acknowledgement or an interrupted worker.
        @self.env.cr.postcommit.add
        def submit():
            try:
                with registry.cursor() as cr:
                    env = api.Environment(cr, uid, {'allowed_company_ids': [company]})
                    env[PORT].browse(case_id)._send_once(reference, task, payload)
            except Exception:
                _log.warning('Review unconfirmed Telnyx port request on case %s', case_id)

        return {'type': 'ir.actions.act_window', 'name': 'Number porting',
                'res_id': case_id, 'res_model': PORT, 'views': [(False, 'form')], 'target': 'current'}

    def action_create_draft(self):
        self._confirm_review()
        return self._stage('draft', {'phone_numbers': [self.phone], 'customer_reference': self.reference})

    def action_link_documents(self):
        self._confirm_review()
        docs = {name: _identifier(self['staged_' + name]) for name in ('loa', 'invoice') if self['staged_' + name]}
        if not docs:
            raise UserError('Upload an authorization or invoice first.')
        return self._stage('attach', {'documents': docs})

    def action_submit_port(self):
        self._confirm_review()
        return self._stage('submit', {})

    def _finish(self, **vals):
        task = self.pending
        self._update(pending=False, pending_at=False, request_ref=False, request_digest=False, **vals)
        self._log('Verified · ' + dict(TASKS)[task])

    def _upload_result(self, data):
        if (not isinstance(data, dict) or data.get('customer_reference') != self.request_ref
                or data.get('status') == 'denied' or data.get('av_scan_status') == 'infected'):
            raise UserError(PENDING)
        self._finish(**{'staged_' + self.pending: _identifier(data.get('id'))})

    def _after_change(self, values):
        task = self.pending
        if task == 'submit' and values['state'] in EDITABLE:
            return False
        if task == 'attach':
            changes = {}
            for name in ('loa', 'invoice'):
                staged = self['staged_' + name]
                if staged and values[name + '_ref'] != staged:
                    return False
                changes['staged_' + name] = False
            self._finish(**changes)
        else:
            self._finish()
        return True

    def _send_once(self, reference, task, payload):
        self._lock()
        if self.pending != task or reference != self.request_ref:
            return
        try:
            settings = self._change_settings()
            self._preflight(settings, task, payload)
        except UserError:
            # No mutation was attempted. A GET cannot recover an unsent request.
            self._update(pending=False, pending_at=False, request_ref=False, request_digest=False)
            self._log('Not sent · ' + dict(TASKS)[task])
            return
        path, method = 'porting_orders/' + (self.carrier_id or ''), 'PATCH'
        if task == 'draft':
            path, method = 'porting_orders', 'POST'
        elif task in ('loa', 'invoice'):
            path, method = 'documents', 'POST'
            payload = dict(payload, customer_reference=reference)
        elif task == 'reply':
            path, method = path + '/comments', 'POST'
        elif task == 'submit':
            path, method = path + '/actions/confirm', 'POST'
        result = settings._telnyx_api_request(method, path, payload=payload or None, timeout=20,
                                              idempotency_key=reference)
        if has_errors(result):
            raise UserError(PENDING)
        data = result.get('data') if isinstance(result, dict) else None
        if task in ('loa', 'invoice'):
            self._upload_result(data)
            return
        if task == 'reply':
            if (not isinstance(data, dict) or data.get('porting_order_id') != self.carrier_id
                    or data.get('body') != payload.get('body') or data.get('user_type') != 'user'):
                raise UserError(PENDING)
            _identifier(data.get('id'))
            self._finish()
            return
        if task == 'draft':
            if not isinstance(data, list) or len(data) != 1 or not isinstance(data[0], dict):
                raise UserError(PENDING)
            data = data[0]
            if data.get('customer_reference') != reference:
                raise UserError(PENDING)
        values = self._validated(data)
        if task == 'subscriber':
            customer = data.get('end_user')
            if not isinstance(customer, dict):
                raise UserError(PENDING)
            for group, requested in payload['end_user'].items():
                actual = customer.get(group)
                if not isinstance(actual, dict) or any(actual.get(k) != v for k, v in requested.items()):
                    raise UserError(PENDING)
        if task == 'date' and values['requested_at'] != _instant(payload['activation_settings']['foc_datetime_requested']):
            raise UserError(PENDING)
        self._apply(values)
        self._after_change(values)

    def action_refresh(self):
        self._lock()
        task = self.pending
        if not task:
            return super().action_refresh()
        settings = self._settings()
        if task in ('loa', 'invoice'):
            self._upload_result(_previous(settings, 'documents', self.request_ref))
            return True
        if task == 'draft':
            match = _previous(settings, 'porting_orders', self.reference)
            if not match:
                raise UserError(PENDING)
            values = self._validated(match)
        else:
            values = self._read_order(settings, self.carrier_id)
        self._apply(values)
        if task == 'reply':
            for comment in self._comments(settings):
                if (comment.get('user_type') == 'user' and _instant(comment.get('created_at')) >= self.pending_at
                        and self.request_digest == tools.hmac(self.sudo().env, 'connect.telnyx.port.body',
                                                              (self.request_ref, comment['body']))):
                    self._finish()
                    break
        elif task not in ('subscriber', 'date'):
            self._after_change(values)
        return True

    def action_acknowledge_change(self):
        """Unblock only editable, replaceable PATCH fields after an explicit portal review."""
        self._confirm_review()
        if self.pending not in ('subscriber', 'date') or not self.refreshed or self.refreshed < self.pending_at:
            raise UserError(PENDING)
        self._current(self._settings())
        self._update(pending=False, pending_at=False, request_ref=False, request_digest=False)
        self._log('Administrator reviewed the update in Mission Control')
        return True

    def action_change(self):
        self._confirm_review()
        task = self.env.context.get('port_task')
        if task not in ('subscriber', 'date', 'loa', 'invoice', 'reply'):
            raise UserError(REVIEW)
        settings = self._settings()
        self._current(settings)
        if task != 'reply' and (not self.operations_enabled or self.state not in EDITABLE or self.pending):
            raise UserError(REVIEW)
        if task in ('loa', 'invoice') and self['staged_' + task]:
            raise UserError('Link the previously uploaded document first.')
        wizard = self.env[PORT + '.change'].with_context(port_internal=INTERNAL).create({
            'port_id': self.id, 'task': task, 'token': self._review_token()})
        return {'type': 'ir.actions.act_window', 'name': 'Carrier comments' if task == 'reply' else dict(TASKS)[task],
                'res_model': wizard._name, 'res_id': wizard.id, 'views': [(False, 'form')], 'target': 'new'}
