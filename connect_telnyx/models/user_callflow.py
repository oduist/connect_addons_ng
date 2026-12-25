# -*- coding: utf-8 -*-
from odoo.addons.connect import compat
from time import monotonic

from odoo import fields, models

from .utils import REGISTRATION_BUDGET, DIAL_OUTCOMES


class UserCallflowCall(models.Model):
    _name = 'connect.telnyx.user_callflow_call'
    _log_access = False
    _description = 'Telnyx User Callflow Call'

    call = fields.Many2one('connect.call', required=True, ondelete='cascade')
    callflow = fields.Many2one('connect.telnyx.user_callflow', required=True, ondelete='cascade')
    dial_sid = fields.Char()
    sip_phones = compat.Json(copy=False)
    parallel_devices = fields.Char()
    outcome = fields.Selection(DIAL_OUTCOMES + [('offline', 'Not registered')])

    def _record_outcome(self, request, reason):
        """Match only attempts already scoped to this call and employee."""
        sid = request.get('DialCallSid') or request.get('DialCallSidLegacy')
        key = request.get('attempt_id')
        dialed = self.filtered(lambda item: item.outcome != 'offline')
        if key:
            attempt = dialed.filtered(lambda item: str(item.id) == str(key))
        else:
            attempt = dialed.filtered(lambda item: sid and item.dial_sid == sid) or dialed[-1:]
        if not attempt or (attempt.dial_sid and sid and attempt.dial_sid != sid):
            return False
        if not attempt.outcome:
            attempt.write({'dial_sid': sid, 'outcome': reason})
        elif attempt != dialed[-1] and dialed[-1].outcome:
            # An older retry must not restart a finished next leg.
            return False
        return True

    def _next_attempt(self, call, callflows, reachable):
        pending = self.filtered(lambda item: not item.outcome)[:1]
        if pending:
            if not pending.parallel_devices and pending.callflow not in callflows:
                # A retired sequential step cannot answer a replayed Dial.
                pending.outcome = 'offline'
            elif pending.sip_phones:
                # Replaying the webhook may not add an offline or newly paired phone.
                current = pending.callflow.user._telnyx_usernames('sip', call._telnyx_route_company())
                reachable['sip'] = [name for name in pending.sip_phones if name in current]
                client = ('client' in (pending.parallel_devices or '').split(',')
                          and 'client' in callflows.mapped('callflow_type')
                          and pending.callflow.user._telnyx_usernames('client', call._telnyx_route_company()))
                if not reachable['sip'] and not client:
                    pending.outcome = 'offline'
            if not pending.outcome:
                return pending
        if any(self.mapped('parallel_devices')):
            return self.browse()
        deadline = monotonic() + REGISTRATION_BUDGET
        company = call._telnyx_route_company()
        if not self and callflows and callflows[0].user.telnyx_ring_strategy == 'parallel':
            eligible = callflows.filtered(lambda flow: not flow._all_offline(deadline, company, reachable))
            attempt = self.create({
                'call': call.id, 'callflow': (eligible or callflows)[0].id,
                'sip_phones': reachable.get('sip'),
                # A fully offline parallel attempt also exhausted every phone.
                'parallel_devices': ','.join((eligible or callflows).mapped('callflow_type')),
                'outcome': False if eligible else 'offline',
            })
            return attempt if eligible else self.browse()
        for flow in callflows - self.callflow:
            offline = False
            if flow.callflow_type in ('sip', 'client'):
                offline = flow._all_offline(deadline, company, reachable)
            attempt = self.create({
                'call': call.id, 'callflow': flow.id,
                'sip_phones': reachable.get('sip') if flow.callflow_type == 'sip' else False,
                'outcome': 'offline' if offline else False,
            })
            if not offline:
                return attempt
        return self.browse()


class UserCallflow(models.Model):
    _name = 'connect.telnyx.user_callflow'
    _description = 'Telnyx User Callflow'

    active = fields.Boolean(default=True)
    user = fields.Many2one('connect.user', required=True, ondelete='cascade')
    prio = fields.Integer(required=True, default=1)
    callflow_type = fields.Char(string='Type', required=True)
    method = fields.Char(required=True)

    def _all_offline(self, deadline, company=None, reachable=None):
        self.ensure_one()
        phones = [name for name in self.user._telnyx_usernames(self.callflow_type, company)
                  if not self.user._telnyx_device_offline(name, deadline)]
        if reachable is not None:
            reachable[self.callflow_type] = phones
        return not phones
