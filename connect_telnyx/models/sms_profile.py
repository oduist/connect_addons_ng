"""Review the ordinary Telnyx messaging profile without retaining provider secrets."""
from odoo.addons.connect import compat
from datetime import timedelta
import math

from odoo import api, fields, models, release
from odoo.exceptions import AccessError, UserError, ValidationError
if release.version_info[0] >= 19:
    from odoo.models import Constraint

from .ai_messaging import identifier, resource
from .flow_graph import E164
from .inventory import _messaging_capability
from . import ten_dlc


PROFILE = 'connect.telnyx.sms.profile'
ADMIN = 'connect.group_admin'
PRIVACY = [('off', 'Off'), ('1', 'Telnyx reports only'), ('2', 'Reports and incoming webhooks')]
PROFILE_UNIQUE = 'This messaging profile has already been reviewed.'
EDITABLE = {'want_sticky', 'want_redaction', 'offer_pool', 'mask_local'}
POOL_DEFAULTS = {'long_code_weight': 1, 'toll_free_weight': 1, 'skip_unhealthy': True,
                 'geomatch': False, 'sticky_sender': False}
# Unrelated numbers on the account and a new profile name do not affect the sender route.
INFORMATIONAL = {'total', 'eligible', 'name'}
REFRESH = 'The messaging profile or its numbers changed. Refresh and review the settings again.'


def pool_settings(raw):
    if not raw:
        return {}
    if (not isinstance(raw, dict) or set(raw) - POOL_DEFAULTS.keys()
            or any(type(raw.get(k)) not in (int, float) or not math.isfinite(raw[k]) or raw[k] < 0
                   for k in ('long_code_weight', 'toll_free_weight'))
            or any(type(raw[k]) is not bool for k in ('skip_unhealthy', 'sticky_sender', 'geomatch') if k in raw)):
        raise ValidationError('Review the number pool settings in Telnyx.')
    return dict(POOL_DEFAULTS, **raw)


def capable(item, kind):
    feature = (item.get('features') or {}).get(kind)
    return isinstance(feature, dict) and any(value is True for value in feature.values())


class SmsProfile(models.Model):
    _name = PROFILE
    _description = 'Telnyx SMS and MMS profile'

    name = fields.Char(required=True, readonly=True)
    profile_sid = fields.Char('Messaging profile ID', required=True, index=True, readonly=True)
    checked_at = fields.Datetime('Last checked', readonly=True)
    snapshot = compat.Json(readonly=True)
    uncertain = fields.Boolean('Check in Telnyx', readonly=True)
    enabled = fields.Boolean('Profile enabled', readonly=True)
    carrier_pool = fields.Boolean('Number pool', readonly=True)
    sticky = fields.Boolean('Sticky sender', readonly=True)
    redaction_available = fields.Boolean('Carrier redaction available', readonly=True)
    redaction = fields.Selection(PRIVACY, string='Telnyx redaction', readonly=True)
    company_id = fields.Many2one('res.company', string='Pool company', readonly=True, ondelete='set null')
    count_total = fields.Integer('Account numbers', readonly=True)
    count_eligible = fields.Integer('Eligible for messaging', readonly=True)
    count_attached = fields.Integer('On this profile', readonly=True)
    want_sticky = fields.Boolean('Keep the same sender for a recipient')
    want_redaction = fields.Selection(PRIVACY, string='Requested Telnyx redaction', default='off', required=True)
    offer_pool = fields.Boolean('Offer sticky sender in the composer')
    mask_local = fields.Boolean('Mask new messages in Odoo')
    pending = fields.Boolean(compute='_compute_pending')
    ten_dlc_checked_at = fields.Datetime('10DLC checked', readonly=True)
    ten_dlc_data = compat.Json(readonly=True, copy=False)
    ten_dlc_report = fields.Html(compute='_compute_ten_dlc')
    optout_checked_at = fields.Datetime('Opt-outs checked', readonly=True, copy=False)
    optout_summary = fields.Text('Opt-out reconciliation', readonly=True, copy=False)

    if release.version_info[0] >= 19:
        _one_profile = Constraint('UNIQUE(profile_sid)', PROFILE_UNIQUE)
    else:
        _sql_constraints = [('one_profile', 'UNIQUE(profile_sid)', PROFILE_UNIQUE)]

    @api.depends('want_sticky', 'sticky', 'want_redaction', 'redaction')
    def _compute_pending(self):
        for row in self:
            row.pending = row.want_sticky != row.sticky or row.want_redaction != row.redaction

    @api.model_create_multi
    def create(self, vals_list):
        raise AccessError('Read the configured SMS profile from Telnyx first.')

    def write(self, vals):
        if set(vals) - EDITABLE:
            raise AccessError('Refresh the SMS profile to update verified fields.')
        compat.check_access(self, 'write')
        for row in self:
            if row.uncertain and (vals.get('mask_local') is False or vals.get('offer_pool')):
                raise UserError(REFRESH)
            if vals.get('want_redaction') in ('1', '2') and not row.redaction_available:
                raise UserError('Telnyx has not enabled redaction for this account.')
            if vals.get('offer_pool') and not row._pool_ready():
                raise UserError('Verify an enabled sticky sender pool for your company first.')
        return super().write(vals)

    @api.ondelete(at_uninstall=False)
    def _keep_privacy(self):
        if any(row._private() or row.offer_pool for row in self):
            raise UserError('Keep the profile while masking or pooled sending is enabled.')

    @api.model
    def _sid(self):
        return self.env['connect.settings'].sudo().get_param('telnyx_messaging_profile_id')

    @api.model
    def _current(self):
        sid = self._sid()
        return self.sudo().search([('profile_sid', '=', sid)], limit=1) if sid else self.sudo().browse()

    @api.model
    def _settings(self):
        settings = self.env['connect.settings']
        settings._telnyx_require_admin()
        settings = settings.sudo()
        settings._telnyx_check_binding()
        if not self._sid():
            raise UserError('Review and sync the ordinary Telnyx messaging profile first.')
        return settings

    @api.model
    def _read_profile(self, settings, sid):
        item = resource(settings._telnyx_api_request('GET', 'messaging_profiles/' + identifier(sid)), sid)
        if item.get('ai_assistant_id') or compat.search_count(self.env['connect.telnyx.ai.messaging'].sudo(), [
                ('profile_sid', '=', sid)], limit=1):
            raise UserError('Keep the ordinary messaging profile separate from assistant profiles.')
        available = type(item.get('redaction_enabled')) is bool
        level = str(item.get('redaction_level')) if item.get('redaction_enabled') else 'off'
        if level not in dict(PRIVACY) or type(item.get('enabled')) is not bool:
            raise ValidationError('Incomplete Telnyx messaging profile settings.')
        numbers = settings._telnyx_inventory('phone_numbers/messaging')
        attached, eligible = [], 0
        dedicated = self.env['connect.telnyx.ai.messaging']._dedicated_numbers()
        for key, line in sorted(numbers.items()):
            phone = line.get('phone_number')
            if _messaging_capability(line, phone) == 'available':
                eligible += 1
            if line.get('messaging_profile_id') != sid:
                continue
            if not isinstance(phone, str) or not E164.fullmatch(phone):
                raise ValidationError('The messaging profile has an unidentified phone number.')
            local = self.env['connect.telnyx.number'].sudo().search([('phone_number', '=', phone)], limit=2)
            safe = (len(local) == 1 and local.sid == key and not local.is_ignored and not local.released_at
                    and not local._release_pending() and phone not in dedicated and capable(line, 'sms'))
            attached.append({'number': phone, 'company': local.routing_company_id.id if safe else False,
                             'mms': capable(line, 'mms')})
        return {'pool': pool_settings(item.get('number_pool_settings')), 'redaction': level,
                'available': available, 'enabled': item['enabled'], 'attached': attached,
                'eligible': eligible, 'total': len(numbers), 'name': str(item.get('name') or sid)[:128]}

    def _matches_snapshot(self, info):
        self.ensure_one()
        saved = self.snapshot or {}
        return all(info.get(key) == saved.get(key) for key in (info.keys() | saved.keys()) - INFORMATIONAL)

    @api.model
    def _values(self, info):
        pool = info['pool']
        sticky = bool(pool.get('sticky_sender'))
        companies = {item['company'] for item in info['attached']}
        company = companies.pop() if len(companies) == 1 else False
        return {'snapshot': info, 'enabled': info['enabled'], 'checked_at': fields.Datetime.now(),
                'carrier_pool': bool(pool), 'company_id': company, 'name': info['name'], 'uncertain': False,
                'count_total': info['total'], 'count_attached': len(info['attached']),
                'count_eligible': info['eligible'], 'redaction_available': info['available'],
                'redaction': info['redaction'], 'want_redaction': info['redaction'],
                'sticky': sticky, 'want_sticky': sticky}

    @api.model
    def action_open_current(self):
        settings = self._settings()
        row = self._current()
        if not row:
            sid = self._sid()
            values = self._values(self._read_profile(settings, sid))
            row = super(SmsProfile, self.with_context({})).create([
                dict(values, profile_sid=sid, mask_local=False, offer_pool=False)])
        return {'type': 'ir.actions.act_window', 'name': 'SMS Profile', 'res_model': PROFILE,
                'view_mode': 'form', 'views': [(False, 'form')], 'res_id': row.id}

    def _lock_profile(self):
        self.ensure_one()
        compat.check_access(self, 'write')
        settings = self._settings()
        self.flush()
        self.env.cr.execute('SELECT id FROM connect_telnyx_sms_profile WHERE id=%s FOR UPDATE', [self.id])
        if not self.env.cr.fetchone():
            raise UserError(REFRESH)
        compat.invalidate_recordset(self)
        if self.profile_sid != self._sid():
            raise UserError(REFRESH)
        return settings

    def _save_readback(self, info):
        values = self._values(info)
        if (not values['sticky'] or not values['enabled'] or not values['company_id']
                or self.snapshot.get('attached') != info['attached']):
            values['offer_pool'] = False
        super().write(values)

    def action_refresh(self):
        settings = self._lock_profile()
        self._save_readback(self._read_profile(settings, self.profile_sid))
        return True

    def action_import_optouts(self):
        settings = self._lock_profile()
        if self._private() or self.redaction != 'off':
            raise UserError('Keep the ordinary profile unmasked before importing its opt-out list.')
        sid = identifier(self.profile_sid)
        item = resource(settings._telnyx_api_request('GET', 'messaging_profiles/' + sid, timeout=8), sid)
        if item.get('ai_assistant_id') or compat.search_count(self.env['connect.telnyx.ai.messaging'].sudo(), [
                ('profile_sid', '=', sid)], limit=1):
            raise UserError('Keep ordinary and assistant messaging profiles separate.')
        summary = self.env['connect.telnyx.sms.consent']._import_profile_blocks(settings, item)
        super().write({'optout_summary': summary, 'optout_checked_at': fields.Datetime.now()})
        return True

    @api.depends('ten_dlc_data')
    def _compute_ten_dlc(self):
        for row in self:
            row.ten_dlc_report = ten_dlc.render(row.ten_dlc_data) if row.ten_dlc_data else False

    def action_check_ten_dlc(self):
        settings = self._lock_profile()
        data = ten_dlc.get_report(settings, self.profile_sid)
        super().write({'ten_dlc_data': data, 'ten_dlc_checked_at': fields.Datetime.now()})
        return True

    def _check_strict(self):
        if compat.search_count(self.env['connect.telnyx.scheduled_call'].sudo(), [
                ('channel', '=', 'sms_chat'), ('state', 'in', ('pending', 'review', 'in_progress'))], limit=1):
            raise UserError('Resolve scheduled assistant texts before masking incoming webhooks.')

    def action_apply(self):
        settings = self._lock_profile()
        if (self.uncertain or not self.pending or not self.checked_at
                or fields.Datetime.now() - self.checked_at > timedelta(minutes=15)
                or not self._matches_snapshot(self._read_profile(settings, self.profile_sid))):
            raise UserError(REFRESH)
        changes = {}
        if self.want_sticky != self.sticky:
            if self.want_sticky and (not self.enabled or self.company_id != self.env.company):
                raise UserError('Assign all SMS-capable pool numbers to this company before enabling sticky sender.')
            changes['number_pool_settings'] = dict(self.snapshot['pool'] or POOL_DEFAULTS,
                                                   sticky_sender=self.want_sticky)
        if self.want_redaction != self.redaction:
            if not self.redaction_available:
                raise UserError('Ask Telnyx to enable redaction for this organization.')
            if self.want_redaction == '2':
                self._check_strict()
            changes['redaction_enabled'] = self.want_redaction != 'off'
            if changes['redaction_enabled']:
                changes['redaction_level'] = int(self.want_redaction)
        try:
            settings._telnyx_api_request('PATCH', 'messaging_profiles/' + identifier(self.profile_sid),
                                         payload=changes)
            info = self._read_profile(settings, self.profile_sid)
            if (info['redaction'] != self.want_redaction
                    or info['pool'] != changes.get('number_pool_settings', self.snapshot['pool'])
                    or info['attached'] != self.snapshot['attached']):
                raise ValidationError(REFRESH)
        except UserError:
            super().write({'uncertain': True, 'offer_pool': False})
            return {'type': 'ir.actions.client', 'tag': 'display_notification', 'params': {
                'title': 'Check Telnyx settings', 'message': REFRESH, 'type': 'warning', 'sticky': True}}
        self._save_readback(info)
        return True

    def _private(self):
        return bool(self and (self.mask_local or self.uncertain or self.redaction == '2'))

    def _pool_ready(self):
        return (self and self.company_id == self.env.company and self.company_id in self.env.user.company_ids
                and self.enabled and not self.uncertain
                and self.sticky and self.profile_sid == self._sid())

    def _blocked_automation(self):
        return self and (self.uncertain or self.redaction == '2')

    def _check_pool(self, mms=False):
        if not self._pool_ready() or not self.offer_pool:
            raise UserError('Ask a Connect administrator to review the messaging pool for your company.')
        settings = self.env['connect.settings'].sudo()
        settings._telnyx_check_binding()
        if not self._matches_snapshot(self._read_profile(settings, self.profile_sid)):
            raise UserError(REFRESH)
        if mms and not all(item['mms'] for item in self.snapshot['attached']):
            raise UserError('Every sender in this pool must support MMS.')
