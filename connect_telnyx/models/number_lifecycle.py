"""Activation of individual DIDs, local inbound pause and single-shot release."""
from odoo.addons.connect import compat
from datetime import timedelta

from odoo import api, fields, models
from odoo.exceptions import AccessError, UserError

from .inventory import _messaging_profile_id
from .number_catalog import NUMBER, TYPES
from .utils import has_errors
from .number_order import INTERNAL, LINE, ORDER, POLL, REF, UNDELIVERED, _internal, _order_rows

DID = 'connect.telnyx.number'
CALLER = 'connect.telnyx.outgoing_callerid'
ADMIN = 'connect.group_admin'
OPEN_RELEASE = ('confirmed', 'sending', 'review')
LIVE = ('initiated', 'queued', 'ringing', 'answered', 'in-progress', 'dialing', 'held')
PROTECTED = {'inbound_paused', 'released_at'}


def _get_number(settings, sid, phone):
    if not sid or not REF.fullmatch(sid) or not NUMBER.fullmatch(phone or ''):
        raise UserError('Check the number and its carrier ID before continuing.')
    response = settings._telnyx_api_request('GET', 'phone_numbers/' + sid)
    remote = response.get('data') if not has_errors(response) else None
    if (not isinstance(remote, dict) or remote.get('phone_number') != phone or remote.get('id') != sid
            or remote.get('status') != 'active'):
        raise UserError('The active carrier record does not match this number.')
    return remote


def _messaging_route(settings, remote):
    # Release and reassignment require complete inventory, even when a DID
    # appears unused in the general numbers endpoint.
    routes = settings._telnyx_inventory('phone_numbers/messaging')
    if any(sid != remote['id'] and row.get('phone_number') == remote['phone_number']
           for sid, row in routes.items()):
        raise UserError('Review conflicting number assignments before continuing.')
    row = routes.get(remote['id'])
    return _messaging_profile_id(remote, row), (row or {}).get('messaging_campaign_id')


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
        return bool(self and compat.search_count(self.env[LINE].sudo(), [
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
        if compat.search_count(self.env[LINE].sudo(), [('number_id', 'in', self.ids)], limit=1):
            raise UserError('Keep numbers linked to an order. Archive them instead.')

    def _lock_number(self):
        self.ensure_one()
        self.env['connect.settings']._telnyx_require_admin()
        compat.check_access(self, 'write')
        self.flush()
        self.env.cr.execute('SELECT id FROM connect_telnyx_number WHERE id=%s FOR UPDATE', [self.id])
        compat.invalidate_recordset(self)
        if self.released_at or not self.active or self.is_ignored:
            raise UserError('Select an active, managed number.')
        if not self.env.su and compat.search_count(self.env[LINE].sudo(), [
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

    def _check_unused(self, remote, account):
        self.ensure_one()
        if not self.inbound_paused:
            raise UserError('Pause inbound calls before releasing this number.')
        number = self.phone_number
        env = self.sudo().with_context(active_test=False).env
        blocked = []
        # Inventory can show an active DID before its order result arrives.
        # A late success would otherwise keep its lock or link a future repurchase.
        if compat.search_count(env[LINE], [
                ('phone', '=', number), ('order_id.customer_account', '=', account),
                ('order_id.mode', 'in', ('purchase', 'special')), ('order_id.state', 'in', POLL),
                ('carrier_status', 'in', [False, 'pending'])], limit=1):
            blocked.append('pending number order')
        if self.destination or self.closed_exten or self.schedule_id:
            blocked.append('inbound routing or working hours')
        if compat.search_count(env['connect.telnyx.exten'], [('number', 'in', [number, number[1:]])], limit=1):
            blocked.append('extension')
        if compat.search_count(env['connect.user'], [('telnyx_backup_number', '=', number)], limit=1):
            blocked.append('employee fallback')
        cid = env[CALLER].search([('number', '=', number)])
        if cid.filtered('is_default') or cid.callerid_users:
            blocked.append('default or assigned caller ID')
        # Scheduled events restrict caller ID deletion even after completion.
        # Check before the irreversible DELETE, including events in other companies.
        if cid and compat.search_count(env['connect.telnyx.scheduled_call'], [('caller_id', 'in', cid.ids)], limit=1):
            blocked.append('scheduled calls or messages')
        if compat.search_count(env['connect.telnyx.message_configuration'], [('number', '=', self.id)], limit=1):
            blocked.append('message routing')
        if compat.search_count(env['connect.telnyx.whatsapp_sender'], [
                '|', ('number_id', '=', self.id), ('number', '=', number)], limit=1):
            blocked.append('WhatsApp sender')
        if compat.search_count(env['connect.channel'], [
                ('status', 'in', LIVE), '|', '|', '|', '|', ('called', '=', number), ('caller', '=', number),
                ('to', '=', number), ('caller_number', '=', number), ('called_number', '=', number)], limit=1):
            blocked.append('active calls')
        if remote.get('deletion_lock_enabled') is not False:
            blocked.append('carrier deletion lock or unknown lock status')
        if (remote.get('emergency_enabled') or remote.get('emergency_address_id')
                or remote.get('emergency_status') in ('active', 'provisioning', 'deprovisioning')):
            blocked.append('emergency service')
        profile, campaign = _messaging_route(self.env['connect.settings'], remote)
        if (profile or campaign or remote.get('messaging_campaign_id')
                or number in env['connect.telnyx.ai.messaging']._dedicated_numbers()):
            blocked.append('carrier messaging profile or campaign')
        if remote.get('call_forwarding_enabled'):
            blocked.append('carrier forwarding')
        if remote.get('connection_id') and not compat.search_count(env['connect.telnyx.texml'], [
                ('sid', '=', str(remote['connection_id'])), ('code_type', '=', 'model_method'),
                ('model', '=', DID), ('method', '=', 'route_call')],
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
        self._check_unused(remote, account)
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

    child_refs = compat.Json(readonly=True, copy=False, groups=ADMIN)
    child_progress = compat.Json(readonly=True, copy=False, groups=ADMIN)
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
        number._check_unused(_get_number(settings, line.carrier_id, line.phone), self.customer_account)
        return True

    def _lookup_release(self, settings):
        """Never reissue a DELETE. Require two complete, separated absence checks."""
        inventory = settings._telnyx_number_inventory()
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
                or data.get('errors') or data.get('error')
                or data.get('phone_number') != self.line_ids.phone or data.get('status') != 'deleted'):
            return False
        number = self.line_ids.number_id
        if not number or number.sid != self.carrier_id or number.phone_number != self.line_ids.phone:
            return False
        number.with_context(telnyx_order_internal=INTERNAL, skip_telnyx_sync=True).write({
            'active': False, 'released_at': fields.Datetime.now(), 'inbound_paused': True})
        lines = self.env[LINE].sudo().with_context(telnyx_order_internal=INTERNAL)
        lines.search([('number_id', '=', number.id), ('reserved_phone', '!=', False)]).write({
            'reserved_phone': False})
        # Sync may import a DID before setup. Special requests receive the
        # digits only at fulfillment, so their lines have no reservation.
        lines.search([
            ('phone', '=', number.phone_number), ('number_id', '=', False),
            ('carrier_status', '=', 'success'), ('order_id.customer_account', '=', self.customer_account),
            '|', ('order_id.mode', '=', 'special'),
            '&', ('order_id.mode', '=', 'purchase'), ('reserved_phone', '=', number.phone_number),
        ]).write({'number_id': number.id, 'reserved_phone': False})
        self.line_ids.with_context(telnyx_order_internal=INTERNAL).write({'carrier_status': 'deleted'})
        cid = self.env[CALLER].sudo().search([
            ('number', '=', number.phone_number), ('sid', 'in', [False, self.carrier_id])])
        if cid and not cid.callerid_users and not cid.is_default:
            # A scheduled event can select it while an uncertain release is checked.
            cid._remove_missing()
        self._change(state='succeeded', carrier_status='deleted', next_check=False)
        self._log('succeeded')
        return True

    def _link_special_orders(self, data):
        refs = data.get('orders', [])
        if (not isinstance(refs, list) or len(refs) > self.quantity
                or not all(isinstance(ref, str) and REF.fullmatch(ref) for ref in refs)
                or len(set(refs)) != len(refs) or data['id'] in refs):
            return False
        if not set(self.child_refs or []).issubset(refs):
            return False
        self._change(child_refs=sorted(refs))
        return True

    def _carrier_settings(self):
        settings = self.env['connect.settings']
        settings._telnyx_check_binding()
        if not self.customer_account or settings._telnyx_identity() != self.customer_account:
            raise UserError('This number belongs to another account.')
        return settings

    def action_collect_special(self):
        self.ensure_one()
        self.env['connect.settings']._telnyx_require_admin()
        compat.check_access(self, 'write')
        if (self.mode != 'special' or self.carrier_status != 'ordered' or not self.child_refs
                or self.state not in ('submitted', 'partial', 'requirements', 'succeeded', 'review')):
            raise UserError('Wait for the carrier to provide linked number orders.')
        return self._open() if self.state == 'succeeded' else self.action_reconcile()

    def _collect_linked_orders(self, settings):
        """Check up to four unresolved orders. Never issue another purchase."""
        self.ensure_one()
        progress = dict(self.child_progress or {})
        existing = {line.phone: line for line in self.line_ids}
        items = {line.carrier_id: line.phone for line in self.line_ids if line.carrier_id}
        # A child waiting for documents must not hide a later delivery.
        # Check each known child once before rereading an incomplete parent.
        if (len(existing) < self.quantity and len(self.child_refs) < self.quantity
                and all(ref in progress for ref in self.child_refs)):
            if not self._apply_result(self._lookup(settings), collecting=True):
                raise UserError('Recheck the original special request in the carrier portal.')
        pending = [ref for ref in self.child_refs if progress.get(ref, {}).get('state') not in ('success', 'failure')]
        pending.sort(key=lambda ref: progress.get(ref, {}).get('checks', 0))
        changes = {}
        for ref in pending[:4]:
            if not isinstance(ref, str) or not REF.fullmatch(ref):
                raise UserError('Check the linked order identifiers in the carrier portal.')
            response = settings._telnyx_api_request('GET', 'number_orders/' + ref)
            child = response.get('data', response) if not has_errors(response) else None
            rows = _order_rows(child, self) if isinstance(child, dict) else None
            if (rows is None or child.get('id') != ref
                    or child.get('status') not in (None, 'pending', 'success', 'failure', *UNDELIVERED)):
                raise UserError('The linked order could not be verified.')
            outcomes = set()
            for phone, row in rows.items():
                status = row['status']
                item_id = row['id']
                line = existing.get(phone)
                if (phone in changes or items.get(item_id, phone) != phone
                        or line and ((line.linked_order_id and line.linked_order_id != ref)
                                     or (line.carrier_id and line.carrier_id != item_id)
                                     or (line.carrier_status in ('success', 'failure')
                                         and line.carrier_status != status))):
                    raise UserError('Review the linked numbers and their statuses in the carrier portal.')
                items[item_id] = phone
                changes[phone] = {'phone': phone, 'linked_order_id': ref, 'carrier_id': item_id,
                                  'carrier_status': status, 'suborder_id': row.get('sub_number_order_id') or False,
                                  'requirement_status': row.get('requirements_status') or False}
                outcomes.add(status)
            if any(line.linked_order_id == ref and line.phone not in rows for line in self.line_ids):
                raise UserError('A previously linked number is missing from this carrier result.')
            if 'pending' in outcomes or child.get('status') == 'pending':
                needs = child.get('requirements_met') is False or any(
                    r['status'] == 'pending' and r.get('requirements_met') is False for r in rows.values())
                state = 'requirements' if needs else 'pending'
            elif child.get('status') in ('failure', *UNDELIVERED) or 'failure' in outcomes:
                state = 'failure'
            else:
                state = 'success' if outcomes else 'pending'
            progress[ref] = {'state': state, 'checks': progress.get(ref, {}).get('checks', 0) + 1}
        if len(set(existing) | set(changes)) > self.quantity:
            raise UserError('Review this result in the carrier portal.')
        self._change(child_progress=progress, line_ids=[
            (1, existing[phone].id, values) if phone in existing else (0, 0, values)
            for phone, values in changes.items()])
        statuses = {progress.get(ref, {}).get('state') for ref in self.child_refs}
        # A failed child settles only its own numbers. More children can still appear.
        complete = statuses <= {'success', 'failure'} and (
            len(self.line_ids) == self.quantity or len(self.child_refs) == self.quantity and 'failure' in statuses)
        delivered = len(self.line_ids.filtered(lambda line: line.carrier_status == 'success'))
        if complete and delivered == self.quantity and statuses == {'success'}:
            state = 'succeeded'
        elif delivered:
            state = 'partial'
        elif complete:
            state = 'failed'
        else:
            state = 'requirements' if 'requirements' in statuses else 'submitted'
        self._log(state if state != self.state else 'checked')
        delay = 0 if None in statuses else 15
        self._change(state=state, next_check=False if complete else fields.Datetime.now() + timedelta(minutes=delay))


class OrderNumber(models.Model):
    _inherit = LINE

    voice_before = fields.Char(readonly=True, string='Current voice app')
    voice_target = fields.Char(readonly=True, string='Proposed voice app')
    profile_before = fields.Char(readonly=True, string='Current messaging profile')
    profile_target = fields.Char(readonly=True, string='Proposed messaging profile')
    preview_at = fields.Datetime(readonly=True)
    preview_installation = fields.Char(readonly=True)

    connect_matches_voice_target = fields.Boolean(compute='_compute_connect_matches_voice_target')
    connect_matches_profile_target = fields.Boolean(compute='_compute_connect_matches_voice_target')

    @api.depends('profile_before', 'profile_target', 'voice_before', 'voice_target')
    def _compute_connect_matches_voice_target(self):
        for rec in self:
            rec.connect_matches_voice_target = rec.voice_target == rec.voice_before
            rec.connect_matches_profile_target = rec.profile_target == rec.profile_before

    def _active_line(self):
        self.ensure_one()
        compat.check_access(self, 'write')
        self.order_id._lock()
        compat.invalidate_recordset(self)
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
        if number.routing_company_id and number.routing_company_id != self.company_id:
            raise UserError('This number is now assigned to another company.')
        remote = _get_number(settings, number.sid, self.phone)
        return settings, number, remote

    def action_default_caller(self):
        _settings, number, _remote = self._managed()
        cid = self.env[CALLER].with_context(active_test=False).search([('number', '=', self.phone)], limit=1)
        if cid and cid.active and cid.sid and cid.sid != number.sid:
            raise UserError('Review the caller ID already linked to this number.')
        vals = {'sid': number.sid, 'friendly_name': number.friendly_name or self.phone, 'is_default': True}
        if cid:
            cid._bind_number(vals)
        else:
            self.env[CALLER].create(dict(vals, number=self.phone))
        self.order_id._log('caller', user=self.env.uid)
        return self._open()

    def _plan(self, settings, remote):
        app = self.env['connect.telnyx.texml'].search([
            ('model', '=', DID), ('method', '=', 'route_call'),
            ('code_type', '=', 'model_method')], limit=1)
        profile = settings.sudo().get_param('telnyx_messaging_profile_id')
        assistants = self.env['connect.telnyx.ai.messaging'].sudo()
        if self.phone in assistants._dedicated_numbers():
            profile = False
        current = remote.get('messaging_profile_id')
        if profile:
            # Recheck both ends of the transfer at preview and apply time.
            try:
                current, _campaign = _messaging_route(settings, remote)
                profiles = settings._telnyx_inventory('messaging_profiles')
            except UserError:
                # Voice routing remains available without SMS permissions.
                profiles = {}
            candidates = {profile}
            if current:
                candidates.add(current)
            if (any(sid not in profiles or profiles[sid].get('ai_assistant_id') for sid in candidates)
                    or compat.search_count(assistants, [('profile_sid', 'in', list(candidates))], limit=1)):
                profile = False
        return {'voice_before': str(remote.get('connection_id') or '') or False,
                'voice_target': app.sid or False, 'profile_target': profile or False,
                'profile_before': current or False,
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
        if voice and not number._voice_destination_ready(self.company_id):
            raise UserError('Set an available inbound destination on this number first.')
        target = self.voice_target if voice else self.profile_target
        if not target or target == (self.voice_before if voice else self.profile_before):
            raise UserError('No new destination is available. Review the carrier settings.')
        key = 'connection_id' if voice else 'messaging_profile_id'
        path = 'phone_numbers/' + number.sid + ('' if voice else '/messaging')
        result = settings._telnyx_api_request('PATCH', path, payload={key: target})
        updated = result.get('data') if not has_errors(result) else None
        if (not isinstance(updated, dict) or str(updated.get(key)) != target
                or updated.get('phone_number') != number.phone_number):
            raise UserError('Verify the carrier result before continuing. Refresh the preview.')
        self.with_context(telnyx_order_internal=INTERNAL).write({'preview_at': False})
        self.order_id._log('route', user=self.env.uid)
        return self._open()

    def action_apply_voice(self):
        return self._apply_route(True)

    def action_apply_profile(self):
        return self._apply_route(False)
