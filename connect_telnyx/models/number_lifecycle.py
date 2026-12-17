"""Activation of individual DIDs, local inbound pause and single-shot release."""
from datetime import timedelta

from odoo import api, fields, models
from odoo.exceptions import AccessError, UserError

from .number_catalog import NUMBER, TYPES
from .number_order import INTERNAL, LINE, ORDER, REF, _internal

DID = 'connect.telnyx.number'
CALLER = 'connect.telnyx.outgoing_callerid'
ADMIN = 'connect.group_admin'
OPEN_RELEASE = ('confirmed', 'sending', 'review')
LIVE = ('initiated', 'queued', 'ringing', 'answered', 'in-progress', 'dialing', 'held')
PROTECTED = {'inbound_paused', 'released_at'}


def _get_number(settings, sid, phone):
    if not sid or not REF.fullmatch(sid) or not NUMBER.fullmatch(phone or ''):
        raise UserError('Check the number and its carrier ID before continuing.')
    remote = settings._telnyx_api_request('GET', 'phone_numbers/' + sid).get('data') or {}
    if (remote.get('phone_number') != phone or remote.get('id') != sid
            or remote.get('status') != 'active'):
        raise UserError('The active carrier record does not match this number.')
    return remote


class Number(models.Model):
    _inherit = DID

    inbound_paused = fields.Boolean(string='Incoming calls paused', readonly=True, copy=False)
    released_at = fields.Datetime(string='Released', readonly=True, copy=False, index=True)
    release_enabled = fields.Boolean(compute='_compute_release_enabled', groups=ADMIN)

    def _compute_release_enabled(self):
        s = self.env['connect.settings']
        enabled = s._telnyx_binding_state() == 'ready' and s.get_param('telnyx_allow_orders')
        for number in self:
            number.release_enabled = enabled

    @api.model_create_multi
    def create(self, vals_list):
        if any(PROTECTED.intersection(vals) for vals in vals_list):
            _internal(self.env)
        return super().create(vals_list)

    def _release_pending(self):
        return bool(self and self.env[LINE].sudo().search_count([
            ('number_id', 'in', self.ids), ('order_id.mode', '=', 'release'),
            ('order_id.state', 'in', OPEN_RELEASE)], limit=1))

    def write(self, vals):
        if self.env.context.get('telnyx_order_internal') is not INTERNAL:
            if PROTECTED.intersection(vals):
                raise AccessError('Use the number lifecycle actions.')
            if self.filtered('released_at') or self._release_pending():
                raise UserError('A released number or a release in progress cannot be edited.')
        return super().write(vals)

    @api.ondelete(at_uninstall=False)
    def _keep_ordered_number(self):
        if self.env[LINE].sudo().search_count([('number_id', 'in', self.ids)], limit=1):
            raise UserError('Keep numbers linked to an order. Archive them instead.')

    def _lock_number(self):
        self.ensure_one()
        self.env['connect.settings']._telnyx_require_admin()
        self.check_access('write')
        self.flush_recordset()
        self.env.cr.execute('SELECT id FROM connect_telnyx_number WHERE id=%s FOR UPDATE', [self.id])
        self.invalidate_recordset()
        if self.released_at or not self.active or self.is_ignored:
            raise UserError('Select an active, managed number.')
        if not self.env.su and self.env[LINE].sudo().search_count([
                ('number_id', '=', self.id), ('company_id', 'not in', self.env.companies.ids),
                ('order_id.mode', 'in', ['purchase', 'special'])], limit=1):
            raise AccessError('Activate the company that ordered this number.')

    def _pause(self, value):
        self._lock_number()
        if self._release_pending():
            raise UserError('Resolve the pending release first.')
        self.with_context(telnyx_order_internal=INTERNAL).write({'inbound_paused': value})
        return True

    def action_pause_inbound(self):
        return self._pause(True)

    def action_resume_inbound(self):
        return self._pause(False)

    def _check_unused(self, remote):
        self.ensure_one()
        if not self.inbound_paused:
            raise UserError('Pause inbound calls before releasing this number.')
        number = self.phone_number
        env = self.sudo().with_context(active_test=False).env
        blocked = []
        if self.destination or self.closed_exten or self.schedule_id:
            blocked.append('inbound routing or working hours')
        if env['connect.telnyx.exten'].search_count([('number', 'in', [number, number[1:]])], limit=1):
            blocked.append('extension')
        if env['connect.user'].search_count([('telnyx_backup_number', '=', number)], limit=1):
            blocked.append('employee fallback')
        cid = env[CALLER].search([('number', '=', number)])
        if cid.filtered('is_default') or cid.callerid_users:
            blocked.append('default or assigned caller ID')
        if env['connect.telnyx.message_configuration'].search_count([('number', '=', self.id)], limit=1):
            blocked.append('message routing')
        if env['connect.telnyx.whatsapp_sender'].search_count([
                '|', ('number_id', '=', self.id), ('number', '=', number)], limit=1):
            blocked.append('WhatsApp sender')
        if env['connect.channel'].search_count([
                ('status', 'in', LIVE), '|', '|', '|', '|', ('called', '=', number), ('caller', '=', number),
                ('to', '=', number), ('caller_number', '=', number), ('called_number', '=', number)], limit=1):
            blocked.append('active calls')
        if remote.get('deletion_lock_enabled') is not False:
            blocked.append('carrier deletion lock or unknown lock status')
        if (remote.get('emergency_enabled') or remote.get('emergency_address_id')
                or remote.get('emergency_status') in ('active', 'provisioning', 'deprovisioning')):
            blocked.append('emergency service')
        if remote.get('messaging_profile_id') or remote.get('messaging_campaign_id'):
            blocked.append('carrier messaging profile or campaign')
        if remote.get('call_forwarding_enabled'):
            blocked.append('carrier forwarding')
        if remote.get('connection_id') and not env['connect.telnyx.texml'].search_count([
                ('sid', '=', str(remote['connection_id'])), ('model', '=', DID), ('method', '=', 'route_call')],
                limit=1):
            blocked.append('another voice application')
        if blocked:
            raise UserError('Resolve these dependencies before release: ' + ', '.join(blocked) + '.')

    def action_review_release(self):
        self._lock_number()
        settings = self.env['connect.settings']
        settings._telnyx_check_binding()
        if not settings.get_param('telnyx_allow_orders') or self._release_pending():
            raise UserError('Release is disabled or already in progress.')
        account = settings._telnyx_identity()
        remote = _get_number(settings, self.sid, self.phone_number)
        self._check_unused(remote)
        kind = remote.get('phone_number_type')
        if kind == 'tollfree':
            kind = 'toll_free'
        if kind not in dict(TYPES):
            raise UserError('Review this number type in the carrier portal.')
        order = self.env[ORDER]._new_order('release', remote.get('country_iso_alpha2'), kind, 1, {
            'customer_account': account, 'carrier_id': self.sid,
            'line_ids': [(0, 0, {'number_id': self.id, 'phone': self.phone_number, 'carrier_id': self.sid})],
        })
        order._change(challenge='RELEASE ' + self.phone_number + ' ' + order.reference[-6:].upper())
        return order._open()


class OrderLifecycle(models.Model):
    _inherit = ORDER

    child_refs = fields.Json(readonly=True, copy=False, groups=ADMIN)
    absence_checks = fields.Integer(readonly=True, copy=False)
    absence_checked = fields.Datetime(readonly=True, copy=False)

    def _release_matches(self, settings):
        line = self.line_ids
        if len(line) != 1 or not line.number_id or line.carrier_id != self.carrier_id:
            return False
        number = line.number_id
        number._lock_number()
        if number.sid != line.carrier_id or number.phone_number != line.phone:
            return False
        number._check_unused(_get_number(settings, line.carrier_id, line.phone))
        return True

    def _lookup_release(self, settings):
        """Never reissue a DELETE. Require two complete, separated absence checks."""
        inventory = settings._telnyx_inventory('phone_numbers')
        if self.carrier_id in inventory or any(
                n.get('phone_number') == self.line_ids.phone for n in inventory.values()):
            self._change(absence_checks=0, absence_checked=False)
            return False
        now = fields.Datetime.now()
        if not self.absence_checked or self.absence_checked <= now - timedelta(minutes=1):
            self._change(absence_checks=self.absence_checks + 1, absence_checked=now)
        if self.absence_checks < 2:
            return False
        return {'status': 'deleted', 'id': self.carrier_id, 'phone_number': self.line_ids.phone}

    def _apply_release(self, data):
        if (not isinstance(data, dict) or data.get('id') != self.carrier_id
                or data.get('phone_number') != self.line_ids.phone or data.get('status') != 'deleted'):
            return False
        number = self.line_ids.number_id
        if not number or number.sid != self.carrier_id or number.phone_number != self.line_ids.phone:
            return False
        number.with_context(telnyx_order_internal=INTERNAL, skip_telnyx_sync=True).write({
            'active': False, 'released_at': fields.Datetime.now(), 'inbound_paused': True})
        self.env[LINE].sudo().with_context(telnyx_order_internal=INTERNAL).search([
            ('number_id', '=', number.id), ('reserved_phone', '!=', False)]).write({'reserved_phone': False})
        self.line_ids.with_context(telnyx_order_internal=INTERNAL).write({'carrier_status': 'deleted'})
        cid = self.env[CALLER].sudo().search([('number', '=', number.phone_number), ('sid', '=', self.carrier_id)])
        if cid and not cid.callerid_users and not cid.is_default:
            cid.unlink()
        self._change(state='succeeded', carrier_status='deleted', next_check=False)
        self._log('succeeded')
        return True

    def _link_special_orders(self, data):
        refs = data.get('orders') or []
        if isinstance(refs, list) and all(isinstance(ref, str) and REF.fullmatch(ref) for ref in refs):
            self._change(child_refs=sorted(set(refs)))

    def _carrier_settings(self):
        settings = self.env['connect.settings']
        settings._telnyx_check_binding()
        if not self.customer_account or settings._telnyx_identity() != self.customer_account:
            raise UserError('This number belongs to another account.')
        return settings

    def action_collect_special(self):
        self._lock()
        if self.mode != 'special' or self.state != 'succeeded' or not self.child_refs:
            raise UserError('Wait for a fulfilled request with linked carrier orders.')
        settings = self._carrier_settings()
        numbers = {}
        for ref in self.child_refs:
            child = settings._telnyx_api_request('GET', 'number_orders/' + ref).get('data') or {}
            if child.get('id') != ref:
                raise UserError('The linked order could not be verified.')
            for row in child.get('phone_numbers') or []:
                phone = row.get('phone_number') or ''
                if row.get('status') == 'success' and NUMBER.fullmatch(phone):
                    numbers[phone] = row.get('id')
        if len(numbers) > self.quantity:
            raise UserError('Review this result in the carrier portal.')
        existing = self.line_ids.mapped('phone')
        self._change(line_ids=[(0, 0, {'phone': phone, 'carrier_id': ref, 'carrier_status': 'success'})
                               for phone, ref in numbers.items() if phone not in existing])
        return self._open()


class OrderNumber(models.Model):
    _inherit = LINE

    voice_before = fields.Char(readonly=True, string='Current voice app')
    voice_target = fields.Char(readonly=True, string='Proposed voice app')
    profile_before = fields.Char(readonly=True, string='Current messaging profile')
    profile_target = fields.Char(readonly=True, string='Proposed messaging profile')
    preview_at = fields.Datetime(readonly=True)
    preview_installation = fields.Char(readonly=True)

    def _active_line(self):
        self.ensure_one()
        self.check_access('write')
        self.order_id._lock()
        self.invalidate_recordset()
        if self.order_id.mode == 'release' or self.carrier_status != 'success':
            raise UserError('Select a successfully ordered number.')
        return self.order_id._carrier_settings()

    def _open(self):
        return {'type': 'ir.actions.act_window', 'name': self.phone,
                'res_model': LINE, 'views': [(False, 'form')], 'target': 'current', 'res_id': self.id}

    def action_setup(self):
        settings = self._active_line()
        if not self.number_id:
            candidates = [n for n in settings._telnyx_inventory('phone_numbers').values()
                          if n.get('phone_number') == self.phone and n.get('status') == 'active'
                          and n.get('country_iso_alpha2') == self.order_id.country]
            if len(candidates) != 1:
                raise UserError('Wait until the exact number becomes active in the carrier inventory.')
            value = candidates[0]
            number = self.env[DID].with_context(active_test=False, skip_telnyx_sync=True)
            existing = number.search([('released_at', '=', False), '|',
                                      ('sid', '=', value['id']), ('phone_number', '=', self.phone)])
            if existing:
                if (len(existing) != 1 or existing.sid != value['id'] or existing.phone_number != self.phone
                        or existing.is_ignored or not existing.active):
                    raise UserError('Review the existing or ignored number before activation.')
                existing._lock_number()
                if existing.routing_company_id and existing.routing_company_id != self.company_id:
                    raise UserError('This number is already assigned to another company.')
                if not existing.routing_company_id:
                    existing.routing_company_id = self.company_id
                number = existing
            else:
                number = number.create({'sid': value['id'], 'phone_number': self.phone,
                                        'routing_company_id': self.company_id.id,
                                        'friendly_name': value.get('customer_reference') or self.phone})
            self.with_context(telnyx_order_internal=INTERNAL).write({'number_id': number.id})
            self.order_id._log('import', user=self.env.uid)
        return self._open()

    def _managed(self):
        settings = self._active_line()
        number = self.number_id
        if not number or number.phone_number != self.phone or number._release_pending():
            raise UserError('Review the linked number before making changes.')
        number._lock_number()
        remote = _get_number(settings, number.sid, self.phone)
        return settings, number, remote

    def action_default_caller(self):
        _settings, number, _remote = self._managed()
        cid = self.env[CALLER].search([('number', '=', self.phone)], limit=1)
        if cid and cid.sid and cid.sid != number.sid:
            raise UserError('Review the caller ID already linked to this number.')
        vals = {'sid': number.sid, 'friendly_name': number.friendly_name or self.phone, 'is_default': True}
        if cid:
            cid.write(vals)
        else:
            self.env[CALLER].create(dict(vals, number=self.phone))
        self.order_id._log('caller', user=self.env.uid)
        return self._open()

    def _plan(self, settings, remote):
        app = self.env['connect.telnyx.texml'].search([
            ('model', '=', DID), ('method', '=', 'route_call'),
            ('code_type', '=', 'model_method')], limit=1)
        profile = settings.sudo().get_param('telnyx_messaging_profile_id')
        return {'voice_before': str(remote.get('connection_id') or '') or False,
                'voice_target': app.sid or False, 'profile_target': profile or False,
                'profile_before': remote.get('messaging_profile_id') or False,
                'preview_installation': settings._telnyx_installation_key()}

    def action_preview(self):
        settings, _number, remote = self._managed()
        self.with_context(telnyx_order_internal=INTERNAL).write(
            dict(self._plan(settings, remote), preview_at=fields.Datetime.now()))
        return self._open()

    def _apply_route(self, voice):
        settings, number, remote = self._managed()
        plan = self._plan(settings, remote)
        if (not self.preview_at or self.preview_at < fields.Datetime.now() - timedelta(minutes=10)
                or any(self[k] != v for k, v in plan.items())):
            raise UserError('Review the current routing again before applying changes.')
        if voice and not number.destination:
            raise UserError('Set the inbound destination on this number first.')
        target = self.voice_target if voice else self.profile_target
        if not target or target == (self.voice_before if voice else self.profile_before):
            raise UserError('No new destination is available. Review the carrier settings.')
        key = 'connection_id' if voice else 'messaging_profile_id'
        path = 'phone_numbers/' + number.sid + ('' if voice else '/messaging')
        updated = settings._telnyx_api_request('PATCH', path, payload={key: target}).get('data') or {}
        if str(updated.get(key)) != target or updated.get('phone_number') != number.phone_number:
            raise UserError('Verify the carrier result before continuing. Refresh the preview.')
        self.with_context(telnyx_order_internal=INTERNAL).write({'preview_at': False})
        self.order_id._log('route', user=self.env.uid)
        return self._open()

    def action_apply_voice(self):
        return self._apply_route(True)

    def action_apply_profile(self):
        return self._apply_route(False)
