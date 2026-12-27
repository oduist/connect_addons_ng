"""On-demand correspondence with Telnyx Number Operations."""
from odoo import _ as translate
from odoo.addons.connect.compat import check_access
from datetime import datetime, timedelta, timezone
import re
import secrets
import time

from odoo import api, fields, models, tools
from odoo.exceptions import UserError

from .number_order import ORDER, REF
from .utils import complete_page, has_errors

RECORD_TYPE = 'advanced_number_order'
OPEN = ('submitted', 'requirements', 'partial', 'review')
UNAVAILABLE = 'Cannot verify this conversation. Check the special request in Mission Control.'
STALE = 'The conversation or order has changed. Refresh and review it before replying.'


def _comment(row, carrier_id):
    """Keep author addresses out of the browser and do not render markup."""
    if (has_errors(row) or row.get('comment_record_type') != RECORD_TYPE
            or row.get('comment_record_id') != carrier_id
            or not isinstance(row.get('id'), str) or not REF.fullmatch(row['id'])
            or row.get('commenter_type') not in ('user', 'admin')
            or not isinstance(row.get('body'), str) or len(row['body']) > 16384):
        raise ValueError('Unexpected Telnyx comment')
    stamp = datetime.fromisoformat(row['created_at'].replace('Z', '+00:00'))
    if stamp.tzinfo is None:
        raise ValueError('Missing comment timezone')
    return {'id': row['id'], 'body': row['body'], 'carrier': row['commenter_type'] == 'admin',
            'time': stamp.astimezone(timezone.utc).strftime('%Y-%m-%d %H:%M:%S UTC')}


class OrderCorrespondence(models.Model):
    _inherit = ORDER

    reply_revision = fields.Integer(readonly=True, copy=False)
    reply_pending_at = fields.Datetime(readonly=True, copy=False)

    def _check_correspondence(self):
        self.ensure_one()
        self.env['connect.settings']._telnyx_require_admin()
        check_access(self, 'read')
        if (self.mode != 'special' or not self.customer_account or not REF.fullmatch(self.carrier_id or '')
                or self.state not in OPEN + ('succeeded', 'failed')):
            raise UserError('Select a special request that has been submitted to Telnyx.')

    def action_carrier_comments(self):
        self._check_correspondence()
        return {'type': 'ir.actions.client', 'tag': 'connect_telnyx.order_comments',
                'params': {'orderId': self.id}, 'target': 'new', 'name': translate('Telnyx correspondence')}

    def _read_carrier_comments(self, settings):
        try:
            response = settings._telnyx_api_request('GET', 'comments', timeout=12, params={
                'filter[comment_record_type]': RECORD_TYPE, 'filter[comment_record_id]': self.carrier_id})
            data = response.get('data')
            if (has_errors(response) or not isinstance(data, list) or len(data) > 200
                    or not complete_page(response, data)):
                raise ValueError('Incomplete comment thread')
            rows = [_comment(item, self.carrier_id) for item in data]
            if len({item['id'] for item in rows}) != len(rows):
                raise ValueError('Repeated comment')
            return sorted(rows, key=lambda row: (row['time'], row['id']))
        except (UserError, KeyError, TypeError, AttributeError, ValueError, OverflowError):
            raise UserError(UNAVAILABLE) from None

    def _thread_signature(self, rows, when):
        return tools.hmac(self.sudo().env, 'connect.telnyx.order.reply', (
            self.env.uid, self.company_id.id, self.id, self.carrier_id, self.state, self.reply_revision,
            self.env['connect.settings']._telnyx_installation_key(), rows, when))

    def carrier_comments(self):
        self._check_correspondence()
        settings = self._carrier_settings()
        rows = self._read_carrier_comments(settings)
        when = int(time.time())
        writable = self.state in OPEN and not self.reply_pending_at and settings.get_param('telnyx_allow_orders')
        return {'reference': self.reference, 'rows': rows, 'revision': self.reply_revision, 'when': when,
                'pending': bool(self.reply_pending_at), 'can_review': self._reply_can_review(),
                'signature': self._thread_signature(rows, when) if writable else False}

    def _reply_can_review(self):
        return bool(self.reply_pending_at and self.reply_pending_at <= fields.Datetime.now() - timedelta(minutes=1))

    def acknowledge_carrier_reply(self, revision):
        self._lock()
        self._check_correspondence()
        if type(revision) is not int or revision != self.reply_revision or not self._reply_can_review():
            raise UserError(STALE)
        self._carrier_settings()
        self._change(reply_pending_at=False, reply_revision=revision + 1)
        self._log('comment_review', user=self.env.uid)
        return True

    def _claim_carrier_reply(self, signature, when):
        self._lock()
        self._check_correspondence()
        if (self.state not in OPEN or self.reply_pending_at or not isinstance(signature, str)
                or len(signature) > 128 or not signature.isascii() or type(when) is not int
                or not 0 <= time.time() - when <= 300):
            raise UserError(STALE)
        settings, _account = self._allow_paid()
        rows = self._read_carrier_comments(settings)
        if not secrets.compare_digest(self._thread_signature(rows, when), signature):
            raise UserError(STALE)
        self._change(reply_revision=self.reply_revision + 1, reply_pending_at=fields.Datetime.now())
        self._log('comment_attempt', user=self.env.uid)
        return self.reply_revision

    def _deliver_carrier_reply(self, revision, body):
        self._lock()
        self._check_correspondence()
        if self.state not in OPEN or not self.reply_pending_at or revision != self.reply_revision:
            raise UserError(STALE)
        settings, _account = self._allow_paid()
        try:
            response = settings._telnyx_api_request('POST', 'comments', timeout=12, payload={
                'comment_record_type': RECORD_TYPE, 'comment_record_id': self.carrier_id, 'body': body})
            ack = _comment(response['data'], self.carrier_id)
            if has_errors(response) or ack['carrier'] or ack['body'] != body:
                return False
        except (UserError, KeyError, ValueError, AttributeError, TypeError, OverflowError):
            # Leave the committed claim in place even if the request timed out.
            return False
        self._change(reply_pending_at=False)
        self._log('comment_sent', user=self.env.uid)
        return True

    def send_carrier_reply(self, signature, when, body):
        """One claim survives even if the HTTP transaction is retried."""
        self._check_correspondence()
        if (not isinstance(body, str) or not body.strip() or len(body) > 500
                or re.search(r'[\x00-\x08\x0b-\x1f\x7f]', body)):
            raise UserError('Enter up to 500 characters of plain text.')
        context = {'allowed_company_ids': self.env.companies.ids}
        with self.env.registry.cursor() as cr:
            order = api.Environment(cr, self.env.uid, context)[ORDER].browse(self.id)
            revision = order._claim_carrier_reply(signature, when)
        with self.env.registry.cursor() as cr:
            order = api.Environment(cr, self.env.uid, context)[ORDER].browse(self.id)
            return order._deliver_carrier_reply(revision, body.strip())
