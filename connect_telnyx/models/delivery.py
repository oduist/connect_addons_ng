"""Administrator verification of TeXML delivery. Never persist event payloads."""
from datetime import datetime
import re
from uuid import UUID

from odoo.addons.connect.compat import check_access
from odoo import fields, models
from odoo.exceptions import AccessError, UserError

from odoo.addons.connect.models.call import CALL_END_STATUSES
from .utils import has_errors
from .charges import ADMIN, SIP, IncompleteDetail, _control_record, _records, _single


def _events(settings, leg_id):
    """Read a bounded, complete set. Never mix legs or pages of different snapshots."""
    if not isinstance(leg_id, str) or str(UUID(leg_id)) != leg_id.lower():
        raise IncompleteDetail()
    seen = set()
    pages = total = None
    rows = []
    for page in range(1, 5):
        result = settings._telnyx_api_request('GET', 'call_events', params={
            'filter[leg_id]': leg_id, 'page[size]': 250, 'page[number]': page,
        }, timeout=7)
        if has_errors(result):
            raise IncompleteDetail()
        meta = result['meta']
        if page == 1:
            pages, total = meta['total_pages'], meta['total_results']
            if (type(pages) is not int or not 1 <= pages <= 4 or
                    type(total) is not int or not 1 <= total <= 1000):
                raise IncompleteDetail()
        if (meta.get('page_number') != page or pages != meta['total_pages'] or total != meta['total_results']
                or not isinstance(result['data'], list) or not 1 <= len(result['data']) <= 250):
            raise IncompleteDetail()
        for row in result['data']:
            if ((row.get('leg_id') or row.get('call_leg_id')) != leg_id
                    or not row.get('id') or row['id'] in seen):
                raise IncompleteDetail()
            seen.add(row['id'])
            rows.append(row)
        if page == pages:
            break
    if len(rows) != total or not any(row.get('name') == 'session.stopped' for row in rows):
        raise IncompleteDetail()
    return rows


def _elapsed(delivery):
    def instant(key):
        value = datetime.fromisoformat(delivery[key].replace('Z', '+00:00'))
        if value.tzinfo is None:
            raise IncompleteDetail()
        return value

    seconds = (instant('finished_at') - instant('started_at')).total_seconds()
    if not 0 <= seconds <= 86400:
        raise IncompleteDetail()
    return seconds


def _delivery_summary(settings, root):
    sip = _single(_records(settings, SIP, 'call_control_id', root.sid))
    if sip.get('is_callcontrol') is not True:
        raise IncompleteDetail()
    control = _control_record(settings, sip)
    rows = _events(settings, control['telnyx_leg_id'])
    deliveries, errors = [], set()
    inbound = False
    for row in rows:
        payload = row.get('payload') or row.get('metadata') or {}
        if row.get('name') == 'texml.error':
            code = str(payload.get('code') or '')
            if re.fullmatch('[0-9]{1,8}', code):
                errors.add(code)
        if row.get('name') != 'instructions.fetch':
            continue
        request = payload['request']['body']
        if request.get('CallSid') != root.sid:
            raise IncompleteDetail()
        delivery = row['webhook_delivery']
        failed = row.get('failed')
        if failed is False:
            status = int(payload['response']['status'])
            if delivery.get('status') != 'delivered' or not 200 <= status < 300:
                raise IncompleteDetail()
        elif failed is not True or delivery.get('status') != 'failed':
            raise IncompleteDetail()
        deliveries.append((failed, _elapsed(delivery)))
        # Dial callbacks can have a different To. One exact original request
        # and both direction records are needed to correct a legacy root.
        if (not request.get('ParentCallSid') and request.get('Direction') == 'inbound'
                and root.caller and request.get('From') == root.caller
                and root.called and request.get('To') == root.called
                and sip.get('direction') == control.get('direction') == 'inbound'):
            inbound = True
    if not deliveries:
        raise IncompleteDetail()
    failures = sum(failed for failed, _seconds in deliveries)
    state = 'failed' if failures == len(deliveries) else 'mixed' if failures else 'delivered'
    return {
        'telnyx_delivery_state': state,
        'telnyx_delivery_count': len(deliveries),
        'telnyx_delivery_failures': failures,
        'telnyx_delivery_seconds': max(seconds for _failed, seconds in deliveries),
        'telnyx_delivery_code': errors.pop() if failures and len(errors) == 1 else False,
        'telnyx_delivery_checked': fields.Datetime.now(),
    }, inbound


class Delivery(models.Model):
    _inherit = 'connect.call'

    telnyx_delivery_state = fields.Selection([
        ('late', 'Application received after hangup'), ('delivered', 'Instructions delivered'),
        ('mixed', 'Some requests failed'), ('failed', 'No instructions delivered'),
    ], string='Instruction delivery', groups=ADMIN, readonly=True, copy=False)
    telnyx_delivery_count = fields.Integer(string='Requests', groups=ADMIN, readonly=True, copy=False)
    telnyx_delivery_failures = fields.Integer(string='Failed requests', groups=ADMIN, readonly=True, copy=False)
    telnyx_delivery_seconds = fields.Float(
        string='Longest wait (seconds)', digits=(12, 3), groups=ADMIN, readonly=True, copy=False)
    telnyx_delivery_code = fields.Char(string='TeXML error code', groups=ADMIN, readonly=True, copy=False)
    telnyx_delivery_checked = fields.Datetime(string='Last verified', groups=ADMIN, readonly=True, copy=False)

    def action_check_telnyx_delivery(self):
        self.ensure_one()
        if not (self.env.su or self.env.user.has_group(ADMIN)):
            raise AccessError('Only Connect administrators can check call delivery.')
        check_access(self, 'write')
        root = self.channels.filtered(lambda leg: not (leg.parent_channel or leg.parent_sid))
        if (not self.telnyx_result or self.telnyx_manual or len(root) != 1
                or root.status not in CALL_END_STATUSES or not root.sid or root.sid != self.telnyx_call_sid):
            raise UserError('Select a finished Telnyx call with one original channel.')
        if (root.telnyx_pending_company_id and not self.env.su
                and root.telnyx_pending_company_id not in self.env.companies):
            raise AccessError('Select the company that owns this phone number.')
        settings = self.env['connect.settings'].sudo()
        settings._telnyx_check_binding()
        try:
            values, inbound = _delivery_summary(settings, root)
        except (IncompleteDetail, UserError, KeyError, TypeError, ValueError, AttributeError, OverflowError):
            raise UserError('Complete delivery evidence is unavailable. Try again after Telnyx has '
                            'processed the call or check the original channel in Mission Control.') from None
        if (inbound and not (root.technical_direction or root.telnyx_pending_company_id)
                and self._telnyx_unattributed_root(root)):
            root.with_context(tracking_disable=True).write({'technical_direction': 'inbound'})
            values['direction'] = 'incoming'
        self.with_context(tracking_disable=True).write(values)
        return {'type': 'ir.actions.client', 'tag': 'reload'}
