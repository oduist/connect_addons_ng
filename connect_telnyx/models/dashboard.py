"""Telnyx report adapter. No queue metadata is sent to ordinary employees."""
from odoo import _ as translate
from odoo.addons.connect.compat import group_rows
from odoo import api, fields, models
from odoo.exceptions import AccessError, ValidationError

from .queue import ADMIN, OPEN


class Dashboard(models.Model):
    _inherit = 'connect.call'

    telnyx_last_consulted_by = fields.One2many(
        'connect.call', 'telnyx_consultation_id', groups=ADMIN, readonly=True)

    @api.model
    def _refresh_dashboard_scope(self):
        """Core may have initialized its stored fields before this adapter loaded."""
        self.flush_model()
        self.env.cr.execute("""
            SELECT c.id
              FROM connect_call c
              LEFT JOIN connect_telnyx_mailbox m ON m.id=c.telnyx_mailbox_id
              LEFT JOIN connect_telnyx_flow_version v ON v.id=c.telnyx_flow_version
             WHERE (c.telnyx_result IS NOT NULL AND (
                    c.handled_call IS DISTINCT FROM (
                        c.answered_user IS NOT NULL OR COALESCE(c.telnyx_queue_state='answered', false)
                        OR c.telnyx_result IN ('answered', 'transferred')
                        OR COALESCE(c.direction='outgoing' AND c.telnyx_result='completed', false))))
                OR (c.is_call_attempt IS NOT TRUE AND (c.telnyx_consult_source IS NOT NULL
                    OR c.id IN (SELECT telnyx_consultation_id FROM connect_call WHERE telnyx_consultation_id IS NOT NULL)))
                OR COALESCE(c.routing_company_id, m.company_id, v.company_id,
                            c.telnyx_ai_fallback_company, c.company_id)
                       IS DISTINCT FROM c.company_id
        """)
        ids = [row[0] for row in self.env.cr.fetchall()]
        for i in range(0, len(ids), 500):
            batch = self.browse(ids[i:i+500])
            for name in ('is_call_attempt', 'handled_call', 'company_id'):
                self.env.add_to_compute(self._fields[name], batch)
            batch.flush_recordset()

    @api.depends('telnyx_consult_source', 'telnyx_last_consulted_by')
    def _compute_call_attempt(self):
        super()._compute_call_attempt()
        for call in self:
            if call.telnyx_consult_source or call.telnyx_last_consulted_by:
                call.is_call_attempt = True

    @api.depends('telnyx_result', 'telnyx_queue_state')
    def _compute_handled_call(self):
        super()._compute_handled_call()
        for call in self:
            if call.telnyx_result:
                call.handled_call = bool(
                    call.answered_user or call.telnyx_queue_state == 'answered'
                    or call.telnyx_result in ('answered', 'transferred')
                    or (call.direction == 'outgoing' and call.telnyx_result == 'completed'))

    @api.model
    def _dashboard_domain(self, scope, filters):
        if scope != 'telnyx':
            return super()._dashboard_domain(scope, filters)
        queue = filters.pop('queue', False)
        domain = super()._dashboard_domain('all', filters) + [('telnyx_result', '!=', False)]
        if queue:
            if not (self.env.su or self.env.user.has_group(ADMIN)):
                raise AccessError('Queue statistics require Connect administrator access.')
            if type(queue) is not int or queue < 1:
                raise ValidationError('Select a queue.')
            domain.append(('telnyx_queue_id', '=', queue))
        return domain

    @api.model
    def _queue_summary(self, domain, visible=None):
        by_queue = {}
        for queue, state, volume, wait, longest in group_rows(self,
                domain + [('telnyx_queue_id', '!=', False)], ['telnyx_queue_id', 'telnyx_queue_state'],
                ['__count', 'telnyx_queue_seconds:sum', 'telnyx_queue_seconds:max']):
            key = queue.id if visible is None or queue.id in visible else 0
            row = by_queue.setdefault(key, {
                'id': key, 'name': queue.name if key else translate('Other queues'),
                'total': 0, 'answered': 0, 'timeout': 0, 'ended': 0, 'callback': 0,
                'overflow': 0, 'open': 0, 'lost': 0, 'wait': 0, 'finished': 0, 'longest': 0,
            })
            if visible is None:
                row.update(capacity=queue.capacity, filter=[('telnyx_queue_id', '=', queue.id)])
            row['total'] += volume
            if state in OPEN:
                row['open'] += volume
            elif state in ('answered', 'ended', 'timeout', 'overflow', 'callback'):
                row[state] += volume
                if state not in ('answered', 'callback'):
                    row['lost'] += volume
                if state != 'overflow':
                    row['finished'] += volume
                    row['wait'] += wait or 0
                    row['longest'] = max(row['longest'], longest or 0)
        rows = list(by_queue.values())
        overall = {key: sum(row[key] for row in rows) for key in
                   ('total', 'answered', 'ended', 'timeout', 'overflow', 'callback', 'lost', 'open', 'finished', 'wait')}
        for row in [overall, *rows]:
            row['average'] = round(row['wait'] / row['finished'], 1) if row['finished'] else None
        return {'summary': overall, 'rows': sorted(rows, key=lambda row: (-row['total'], row['name']))}

    @api.model
    def _dashboard_company_extra(self, scope, current, previous):
        result = super()._dashboard_company_extra(scope, current, previous)
        if scope == 'telnyx':
            visible = set(self.env['connect.telnyx.queue'].search([]).ids)
            result['queues'] = self.sudo()._queue_summary(current, visible)
            result['previous'] = self.sudo()._queue_summary(previous, visible)['summary']
        return result

    @api.model
    def _dashboard_extra(self, scope, current, previous):
        result = super()._dashboard_extra(scope, current, previous)
        if scope == 'telnyx' and (self.env.su or self.env.user.has_group(ADMIN)):
            result['queues'] = self._queue_summary(current)
            result['previous'] = self._queue_summary(previous)['summary']
        return result
