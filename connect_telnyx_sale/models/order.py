"""Pair a verified call with one authenticated portal decision."""
from datetime import timedelta
import hmac
import re
import secrets

from odoo.addons.connect.compat import has_access
from odoo import api, fields, models, tools
from odoo.exceptions import AccessError, MissingError
from odoo.addons.connect.models.call import CALL_END_STATUSES


PRIVATE = 'base.group_no_one'
INTERNAL = object()
PAIR_FIELDS = {'telnyx_order_check', 'telnyx_order_until'}
UNAVAILABLE = {'ok': False, 'error': 'order_unavailable'}
BLOCKED = 'Only the order confirmation service can change the pairing.'
STATES = ('sale', 'cancel')


class OrderChannel(models.Model):
    _inherit = 'connect.channel'

    telnyx_order_check = fields.Json(groups=PRIVATE, readonly=True, copy=False)
    telnyx_order_until = fields.Datetime(groups=PRIVATE, readonly=True, copy=False, index='btree_not_null')

    @api.model_create_multi
    def create(self, vals_list):
        if (any(PAIR_FIELDS.intersection(vals) for vals in vals_list)
                or any('default_' + key in self.env.context for key in PAIR_FIELDS)):
            raise AccessError(BLOCKED)
        return super().create(vals_list)

    def write(self, vals):
        if PAIR_FIELDS.intersection(vals) and self.env.context.get('sales_pairing') is not INTERNAL:
            raise AccessError(BLOCKED)
        result = super().write(vals)
        if vals.get('status') in CALL_END_STATUSES:
            self.sudo().filtered('telnyx_order_check')._store_order_check(False, False)
        elif {'call', 'caller', 'sid', 'telnyx_forward_status', 'parent_channel', 'parent_sid'}.intersection(vals):
            self.sudo()._invalidate_order_check()
        return result

    def _store_order_check(self, data, until=None):
        if not self:
            return
        values = {'telnyx_order_check': data}
        if until is not None:
            values['telnyx_order_until'] = until
        self.sudo().with_context(sales_pairing=INTERNAL).write(values)

    def _invalidate_order_check(self):
        for leg in self.filtered('telnyx_order_check'):
            data = leg.telnyx_order_check
            if (data.get('state') in ('waiting', 'approved') and (
                    leg.telnyx_forward_status or leg.parent_sid or leg.parent_channel
                    or not leg.call or not leg.call.telnyx_ai_assistant or leg.call._telnyx_ai_closed()
                    or leg.call.caller_user or leg.call.answered_user
                    or leg.call.channels.filtered(
                        lambda child: child.parent_channel == leg and child.status == 'in-progress')
                    or (leg.call.telnyx_call_sid and leg.call.telnyx_call_sid != leg.sid)
                    or data.get('binding') != leg._order_binding(leg.call.telnyx_ai_assistant))):
                leg._store_order_check({'state': 'blocked'})

    def _order_binding(self, assistant):
        call = self.call
        settings = self.env['connect.settings'].sudo()
        return tools.hmac(self.sudo().env, 'connect.telnyx.sales.call', (
            settings._telnyx_installation_key(), self.id, self.sid, self.caller, call.id, call.caller,
            call.partner.id, call._telnyx_route_company().id, assistant.id, assistant.sid,
            assistant.sales_company_id.id, assistant._order_delivery_enabled()))

    def _order_code(self, data):
        signature = tools.hmac(self.sudo().env, 'connect.telnyx.sales.pair', (data['nonce'], data['binding']))
        return str(int(signature, 16) % 1000000).zfill(6)

    def _order_eligible(self, assistant):
        """Use one unambiguous active conversation, even with repeated calls or shared numbers."""
        call = self.call
        if (not call or not call.partner or not assistant or not assistant.order_status_enabled
                or assistant._sales_leg(self.sid) != self):
            return False
        company = assistant.sales_company_id
        source = assistant.with_context({}, allowed_company_ids=[company.id])
        partner, count = source._strict_partner_match(self.caller, company)
        if count != 1 or partner != call.partner:
            return False
        # A failed child Dial can also hide a second live call for this buyer.
        others = self.env['connect.call'].sudo().search([
            ('id', '!=', call.id), ('telnyx_logged', '=', True), ('direction', '=', 'incoming'),
            '|', ('partner', '=', partner.id), ('caller', '=', self.caller),
            '|', ('status', '=', 'in-progress'),
                 '&', ('status', 'in', CALL_END_STATUSES), ('channels.status', '=', 'in-progress'),
        ])
        settings = self.env['connect.settings'].sudo()
        for other in others:
            if not other._telnyx_ai_line_active():
                continue
            roots = other.channels.filtered(lambda leg: not leg.parent_channel and not leg.parent_sid)
            if (len(roots) != 1 or roots.sid != other.telnyx_call_sid
                    or not settings._telnyx_confirm_ended(roots.sid, other.started_at)):
                return False
        return True

    def _order_current(self, assistant, now):
        data = self.telnyx_order_check
        return (data and data.get('state') in ('waiting', 'approved')
                and self.telnyx_order_until and now < self.telnyx_order_until
                and self._order_eligible(assistant)
                and data.get('binding') == self._order_binding(assistant))

    def _order_tool(self, assistant):
        self._consult_lock()
        now = fields.Datetime.now()
        data = self.telnyx_order_check
        if not data:
            if not self._order_eligible(assistant):
                return UNAVAILABLE
            data = {'state': 'waiting', 'nonce': secrets.token_hex(16),
                    'binding': self._order_binding(assistant), 'mistakes': 0}
            self._store_order_check(data, now + timedelta(minutes=3))
        elif not self._order_current(assistant, now):
            if data.get('state') in ('waiting', 'approved'):
                self._store_order_check({'state': 'blocked'})
            return UNAVAILABLE
        if data['state'] == 'waiting':
            return {'ok': False, 'error': 'portal_confirmation_required',
                    'pairing_code': self._order_code(data),
                    'expires_in_seconds': int((self.telnyx_order_until - now).total_seconds())}
        # Consume under the same channel lock. Rebuild the portal environment from the
        # recorded user, without sudo, a share token or server-supplied access rights.
        self._store_order_check({'state': 'used'})
        owner = self.env['res.users'].sudo().browse(data['user']).exists()
        if not owner or not owner.active or owner.partner_id != self.call.partner:
            return UNAVAILABLE
        order = self.env['sale.order'].with_context(
            {}, allowed_company_ids=[assistant.sales_company_id.id]).with_user(owner).browse(data['order'])
        if not order._voice_owner() or order.company_id != assistant.sales_company_id:
            return UNAVAILABLE
        return assistant._order_status(order)

    @api.autovacuum
    def _gc_order_pairings(self):
        expired = self.sudo().search([('telnyx_order_until', '<=', fields.Datetime.now())], limit=10000)
        finished = expired.filtered(lambda leg: leg.status in CALL_END_STATUSES)
        finished._store_order_check(False, False)
        # A stale in-progress channel must not receive another approval window.
        (expired - finished)._store_order_check({'state': 'expired'}, False)


class OrderCall(models.Model):
    _inherit = 'connect.call'

    def write(self, vals):
        result = super().write(vals)
        if vals.get('status') in CALL_END_STATUSES:
            paired = self.sudo().mapped('channels').filtered('telnyx_order_check')
            ended = paired.filtered(lambda leg: not leg.call._telnyx_ai_line_active())
            ended._store_order_check(False, False)
        if {'partner', 'routing_company_id', 'caller', 'caller_user', 'answered_user',
            'telnyx_call_sid', 'telnyx_ai_assistant', 'telnyx_ai_ended_at', 'telnyx_keypad_state',
            'telnyx_flow_version', 'telnyx_ai_fallback_company', 'telnyx_mailbox_id'}.intersection(vals):
            self.sudo().mapped('channels')._invalidate_order_check()
        elif vals.get('status') == 'in-progress':
            self.sudo().filtered('telnyx_ai_assistant').mapped('channels')._invalidate_order_check()
        return result


class SaleOrder(models.Model):
    _inherit = 'sale.order'

    def _voice_owner(self):
        """A share link or commercial parent's rights are insufficient."""
        self.ensure_one()
        user = self.env.user
        try:
            return bool(not self.env.su and user.active and user.has_group('base.group_portal')
                        and self.exists() and has_access(self, 'read') and self.state in STATES
                        and self.partner_id == user.partner_id and self.company_id in self.env.companies)
        except (AccessError, MissingError):
            return False

    def _voice_channel(self, lock=False):
        if not self._voice_owner():
            return False
        leg = self.env['connect.channel'].sudo().search([
            ('call.partner', '=', self.partner_id.id), ('status', '=', 'in-progress'),
            ('telnyx_order_until', '>', fields.Datetime.now()),
        ], limit=2)
        if len(leg) != 1:
            return False
        if lock:
            leg._consult_lock()
        assistant = leg.call.telnyx_ai_assistant
        if (not assistant or self.partner_id != leg.call.partner or self.company_id != assistant.sales_company_id
                or not leg._order_current(assistant, fields.Datetime.now())):
            return False
        if leg.telnyx_order_check.get('order') not in (None, self.id):
            return False
        return leg

    def _voice_binding(self, leg):
        data = leg.telnyx_order_check
        return tools.hmac(self.sudo().env, 'connect.telnyx.sales.consent',
                          (self.id, self.env.uid, data['binding'], data['nonce']))

    def _voice_panel(self):
        if not self._voice_owner():
            return {}
        for candidate in self.env['connect.channel'].sudo().search([
                ('call.partner', '=', self.partner_id.id), ('status', '=', 'in-progress'),
                ('telnyx_order_until', '>', fields.Datetime.now())]):
            approval = candidate.telnyx_order_check or {}
            # Withdrawal only removes a grant. It remains possible while
            # the original call is live, even if its settings changed.
            if (approval.get('state') == 'approved' and approval.get('order') == self.id
                    and approval.get('user') == self.env.uid):
                return {'state': 'approved', 'delivery': approval.get('delivery', False)}
        leg = self._voice_channel()
        if not leg or leg.telnyx_order_check.get('state') != 'waiting':
            return {}
        return {'state': leg.telnyx_order_check['state'], 'binding': self._voice_binding(leg),
                'delivery': leg.call.telnyx_ai_assistant._order_delivery_enabled()}

    def _voice_decide(self, action, code, binding=None):
        # Withdrawing a specific approval never grants access. A second
        # live call must not prevent the buyer revoking the first one.
        if action == 'revoke' and self._voice_owner():
            legs = self.env['connect.channel'].sudo().search([
                ('call.partner', '=', self.partner_id.id),
                ('telnyx_order_until', '>', fields.Datetime.now())], order='id')
            revoked = False
            for candidate in legs:
                candidate._consult_lock()
                approval = candidate.telnyx_order_check or {}
                if (approval.get('state') == 'approved' and approval.get('user') == self.env.uid
                        and approval.get('order') == self.id):
                    candidate._store_order_check({'state': 'revoked'})
                    revoked = True
            return 'revoked' if revoked else 'unavailable'
        leg = self._voice_channel(lock=True)
        if not leg:
            return 'unavailable'
        data = leg.telnyx_order_check
        if (action != 'approve' or data['state'] != 'waiting'
                or not isinstance(binding, str) or not binding.isascii()
                or not hmac.compare_digest(binding, self._voice_binding(leg))):
            return 'unavailable'
        if (not isinstance(code, str) or not re.fullmatch('[0-9]{6}', code)
                or not hmac.compare_digest(code, leg._order_code(data))):
            if data['mistakes'] >= 2:
                leg._store_order_check({'state': 'locked'})
                return 'locked'
            leg._store_order_check(dict(data, mistakes=data['mistakes'] + 1))
            return 'incorrect'
        leg._store_order_check({'state': 'approved', 'binding': data['binding'],
                                'delivery': leg.call.telnyx_ai_assistant._order_delivery_enabled(),
                                'order': self.id, 'user': self.env.uid})
        return 'approved'
