import logging
import re

from odoo import api, fields, models, release, _
from odoo.exceptions import UserError
if release.version_info[0] >= 19:
    from odoo.models import Constraint

from .call import clean_dialstring_name
from .channel import check_channel_uuid

logger = logging.getLogger(__name__)

PARKING_LOT_NAME = 'default'


class FreeSwitchParkingSlot(models.Model):
    _name = 'connect.freeswitch.parking.slot'
    _description = 'FreeSWITCH Parking Slot'
    _order = 'sequence, exten'

    name = fields.Char(required=True)
    exten = fields.Char(
        string='Extension',
        required=True,
        index=True,
        help="Dialable slot number. SIP phones subscribe to <exten>@domain for BLF. "
             "Dialing this extension parks (if free) or retrieves (if occupied).",
    )
    sequence = fields.Integer(default=10)
    active = fields.Boolean(default=True)

    parked_call = fields.Many2one(
        'connect.call', readonly=True, ondelete='set null',
        string='Parked Call')
    parked_at = fields.Datetime(readonly=True)
    parked_by_user = fields.Many2one(
        'res.users', readonly=True, ondelete='set null',
        string='Parked By')
    parked_caller_number = fields.Char(readonly=True)
    parked_caller_name = fields.Char(readonly=True)
    parked_uuid = fields.Char(readonly=True, string='FreeSWITCH UUID')

    is_occupied = fields.Boolean(
        compute='_compute_is_occupied', store=True)

    if release.version_info[0] >= 19:
        _exten_unique = Constraint(
            'UNIQUE(exten)', 'A parking slot with this extension already exists.')
    else:
        _sql_constraints = [
            ('exten_unique', 'UNIQUE(exten)',
             'A parking slot with this extension already exists.'),
        ]

    @api.depends('parked_uuid')
    def _compute_is_occupied(self):
        for rec in self:
            rec.is_occupied = bool(rec.parked_uuid)

    # ------------------------------------------------------------------
    # Actions
    # ------------------------------------------------------------------

    def action_park_call(self, call_id=None):
        """Park the given connect.call on this slot.

        Transfers the remote leg to the slot extension in dialplan
        context ``default`` so the ``connect_valet_parking_<slot>``
        extension runs — setting ``api_hangup_hook`` (for the
        ``released`` webhook) and firing the ``entered`` webhook before
        ``valet_park``. An ``inline`` transfer would bypass the
        dialplan and the hooks would never fire.
        """
        self.ensure_one()
        if self.is_occupied:
            raise UserError(
                _("Slot %s is already occupied.", self.exten))
        call = self.env['connect.call'].browse(call_id) if call_id else self.env['connect.call']
        if not call.exists():
            raise UserError(_("Call not found."))
        if not call.fs_call:
            raise UserError(_("Only FreeSWITCH calls can be parked."))

        uuid = self._find_remote_leg_uuid(call)
        if not uuid:
            raise UserError(
                _("Cannot find an active channel for this call. "
                  "Make sure the call is still in progress."))

        self._claim_and_transfer(uuid, {
            'parked_call': call.id,
            'parked_caller_number': call.caller or '',
            'parked_caller_name': call.partner.name if call.partner else '',
        })
        self._notify_bus()
        return {
            'type': 'ir.actions.client',
            'tag': 'display_notification',
            'params': {
                'title': _("Call Parked"),
                'message': _("Call parked on slot %s", self.exten),
                'type': 'success',
                'sticky': False,
                # Reloads the view behind the button.
                'next': {'type': 'ir.actions.act_window_close'},
            },
        }

    def action_park_channel_uuid(self, uuid):
        """Park the bridged remote leg of a live FS channel on this slot.

        Resolves the remote leg via `uuid_getvar <uuid> bridge_uuid`
        since `connect.channel` records do not exist until CDR arrives.
        """
        self.ensure_one()
        if self.is_occupied:
            raise UserError(_("Slot %s is already occupied.", self.exten))
        if not uuid:
            raise UserError(_("No channel UUID provided."))
        uuid = check_channel_uuid(uuid)

        settings = self.env['connect.settings']
        remote_uuid = self._resolve_remote_leg(uuid, settings) or uuid

        caller_number = self._get_channel_var(
            remote_uuid, 'caller_id_number', settings)
        caller_name = self._get_channel_var(
            remote_uuid, 'caller_id_name', settings)
        if self._get_channel_var(remote_uuid, 'sip_gateway_name', settings):
            # Only a leg dialed out through a trunk has this variable. Its caller
            # ID is our own number, so show the number that was called.
            caller_number = self._get_channel_var(
                remote_uuid, 'destination_number', settings) or caller_number
            caller_name = ''
        else:
            # A colleague's ringing leg carries our own caller ID. The directory
            # names the owner of the leg on either side of an internal call.
            owner_id = self._get_channel_var(
                remote_uuid, 'odoo_connect_user_id', settings)
            owner = self.env['connect.user'].sudo().browse(
                int(owner_id) if owner_id.isdecimal() else 0).exists()
            if owner:
                caller_number = owner.freeswitch_exten_number or caller_number
                caller_name = owner.name
        channel = self.env['connect.channel'].sudo().search(
            [('sid', '=', remote_uuid)], limit=1)

        self._claim_and_transfer(remote_uuid, {
            'parked_call': channel.call.id if channel and channel.call else False,
            'parked_caller_number': caller_number or '',
            'parked_caller_name': caller_name or '',
        })
        self._notify_bus()
        return {
            'type': 'ir.actions.client',
            'tag': 'display_notification',
            'params': {
                'title': _("Call Parked"),
                'message': _("Call parked on slot %s", self.exten),
                'type': 'success',
                'sticky': False,
            },
        }

    def action_reset(self):
        """Forcefully clear slot state.

        Used when Odoo and FreeSWITCH fall out of sync (e.g. a park
        transfer failed after we optimistically wrote the slot). Does
        not touch FS — the channel, if any, is untouched.
        """
        for rec in self:
            rec.sudo().write({
                'parked_uuid': False,
                'parked_call': False,
                'parked_at': False,
                'parked_by_user': False,
                'parked_caller_number': False,
                'parked_caller_name': False,
            })
            rec._notify_bus()
        return True

    def action_sync_from_fs(self):
        """Drop state for slots not actually parked in FreeSWITCH.

        Queries `valet_info <lot>` for the authoritative list of
        currently-parked UUIDs. `uuid_exists` is not enough: after
        retrieval the channel is still alive (bridged to the new leg)
        but no longer in the lot, so the slot must be cleared.
        """
        settings = self.env['connect.settings']
        live = self._fetch_parked_uuids(settings)
        targets = self or self.sudo().search(
            [('active', '=', True), ('parked_uuid', '!=', False)])
        cleared = 0
        for slot in targets:
            if not slot.parked_uuid:
                continue
            if slot.parked_uuid not in live:
                slot.action_reset()
                cleared += 1
        return {
            'type': 'ir.actions.client',
            'tag': 'display_notification',
            'params': {
                'title': _("Parking Sync"),
                'message': (_("%d stale slot(s) cleared.", cleared)
                            if cleared else _("All slots in sync.")),
                'type': 'info',
                'sticky': False,
                # Reloads the view behind the button.
                'next': {'type': 'ir.actions.act_window_close'},
            },
        }

    def action_unpark(self):
        """Retrieve the parked call by originating to the requesting user
        and bridging into the slot's valet extension."""
        self.ensure_one()
        if not self.is_occupied:
            raise UserError(_("Slot %s is empty.", self.exten))

        user = self.env.user
        connect_user = self.env['connect.user'].search([
            ('user', '=', user.id),
            ('active', '=', True),
        ], limit=1)
        if not connect_user:
            raise UserError(_("You don't have a Connect user configured."))

        settings = self.env['connect.settings']
        domain = settings.get_param('freeswitch_domain')
        if not domain:
            raise UserError(_("FreeSWITCH domain is not configured."))

        # parked_caller_name / parked_caller_number originate from the
        # parking webhook (the inbound caller's SIP caller-id) and are
        # interpolated into the FreeSWITCH originate dialstring, so strip
        # originate metacharacters before use (ADR-140). The number keeps
        # only dialable characters; the name drops {}[]<>,&|'"\ entirely.
        raw_name = (self.parked_caller_name or self.parked_caller_number or
                    'Slot %s' % self.exten)
        cid_name = clean_dialstring_name(raw_name)
        cid_num = re.sub(r'[^0-9+*#]', '', self.parked_caller_number or '') \
            or self.exten
        endpoints, _devices = self.env['connect.call']._fs_callback_legs(
            connect_user, domain, cid_name, cid_num)
        cmd = "{{ignore_early_media=true}}{} '&valet_park({} {})'".format(
            endpoints, PARKING_LOT_NAME, self.exten)

        result = settings.freeswitch_api('originate', cmd)
        logger.info("Unpark slot %s: FS result: %r", self.exten, result)
        if not result or str(result).startswith('-ERR'):
            raise UserError(
                _("FreeSWITCH rejected the unpark: %s", result or 'no response'))
        # originate returns once the user has answered and picks up the call.
        # The parked channel lives on, so its hangup hook comes much later.
        self.action_reset()
        return {
            'type': 'ir.actions.client',
            'tag': 'display_notification',
            'params': {
                'title': _("Retrieving Call"),
                'message': _("Ringing your phone to pick up slot %s", self.exten),
                'type': 'info',
                'sticky': False,
                # Reloads the view behind the button.
                'next': {'type': 'ir.actions.act_window_close'},
            },
        }

    # ------------------------------------------------------------------
    # Webhook entry points (called from controllers/freeswitch_parking.py)
    # ------------------------------------------------------------------

    @api.model
    @api.private
    def on_parking_entered(self, exten, uuid, caller_number='', caller_name=''):
        """A channel has dialed the slot, to park or to retrieve.

        The same dialplan serves both and calls us before `valet_park`. If
        the recorded channel is still in the lot, this one retrieves it.
        """
        slot = self.sudo().search([('exten', '=', exten)], limit=1)
        if not slot:
            logger.warning("Parking webhook: unknown slot %s", exten)
            return False

        # Idempotent: if same UUID already recorded, ignore.
        if slot.parked_uuid == uuid:
            return True

        if slot.parked_uuid and slot.parked_uuid in self._fetch_parked_uuids(
                self.env['connect.settings'].sudo()):
            return slot.action_reset()

        channel = self.env['connect.channel'].sudo().search(
            [('sid', '=', uuid)], limit=1)
        call = channel.call if channel else self.env['connect.call']

        slot.write({
            'parked_uuid': uuid,
            'parked_call': call.id if call else False,
            'parked_at': fields.Datetime.now(),
            'parked_by_user': False,
            'parked_caller_number': caller_number or (call.caller if call else ''),
            'parked_caller_name': caller_name or (call.partner.name if call and call.partner else ''),
        })
        slot._notify_bus()
        return True

    @api.model
    @api.private
    def on_parking_released(self, exten, uuid=None):
        """A parked channel left the lot (retrieved or hung up)."""
        # The slot may have been archived while the call was parked.
        slot = self.sudo().with_context(active_test=False).search([('exten', '=', exten)], limit=1)
        if not slot:
            return False
        if not slot.parked_uuid or (uuid and uuid != slot.parked_uuid):
            return True
        slot.write({
            'parked_uuid': False,
            'parked_call': False,
            'parked_at': False,
            'parked_by_user': False,
            'parked_caller_number': False,
            'parked_caller_name': False,
        })
        slot._notify_bus()
        return True

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------

    def _fetch_parked_uuids(self, settings):
        """Return the set of UUIDs currently parked in our lot.

        `valet_info <lot>` returns XML like::

            <lots>
              <lot name="default">
                <extension uuid="...">705</extension>
              </lot>
            </lots>

        Empty lot → no <extension> elements; FS unreachable → empty set
        (caller must interpret this as "don't know, leave Odoo state as is"
        — but action_sync_from_fs intentionally treats empty as "clear",
        matching what operators expect when FS has been restarted).
        """
        raw = settings.freeswitch_api('valet_info', PARKING_LOT_NAME)
        if not raw:
            return set()
        return set(re.findall(r'uuid="([^"]+)"', str(raw)))

    def _claim_and_transfer(self, uuid, vals):
        """Record the parked channel, then transfer it into the lot.

        The transfer triggers the `entered` webhook at once in another
        transaction. Writing first makes that webhook wait for this row and
        find its UUID already recorded. Writing afterwards made this
        transaction fail on the concurrent update, and its retry then
        reported the slot as occupied. A rejected transfer rolls back.
        """
        self.ensure_one()
        slot = self.sudo()
        slot.write(dict(
            vals, parked_uuid=uuid, parked_at=fields.Datetime.now(),
            parked_by_user=self.env.user.id))
        slot.flush_recordset()
        result = self.env['connect.settings'].freeswitch_api(
            'uuid_transfer', '{} {} XML default'.format(uuid, self.exten))
        if not result or str(result).startswith('-ERR'):
            raise UserError(
                _("FreeSWITCH rejected the park: %s", result or 'no response'))

    def _resolve_remote_leg(self, uuid, settings):
        """Ask FreeSWITCH for the UUID bridged to `uuid`.

        Returns the bridge_uuid if the channel is bridged to another leg
        (the common case: park the far side, not the widget's own leg).
        Returns False if the channel has no bridge or FS is unreachable.
        """
        bridge = settings.freeswitch_api(
            'uuid_getvar', '%s bridge_uuid' % uuid)
        if not bridge:
            return False
        bridge = str(bridge).strip()
        if not bridge or bridge.startswith('-') or bridge == '_undef_':
            return False
        return bridge

    def _get_channel_var(self, uuid, var, settings):
        """Read a channel variable via FS API; empty string on failure."""
        val = settings.freeswitch_api('uuid_getvar', '%s %s' % (uuid, var))
        if not val:
            return ''
        val = str(val).strip()
        if val.startswith('-') or val == '_undef_':
            return ''
        return val

    def _find_remote_leg_uuid(self, call):
        """Return UUID of the channel NOT belonging to the current user.

        Picks active (not ended) channels first; falls back to the latest
        channel if none are marked active.
        """
        from odoo.addons.connect.models.call import CALL_END_STATUSES
        me = self.env.user
        connect_me = self.env['connect.user'].search(
            [('user', '=', me.id)], limit=1)
        channels = call.channels.sorted('id', reverse=True)
        for ch in channels:
            if ch.status in CALL_END_STATUSES:
                continue
            if connect_me and ch.caller_pbx_user == connect_me:
                continue
            if ch.sid:
                return ch.sid
        # Fallback: any channel with a sid
        for ch in channels:
            if ch.sid:
                return ch.sid
        return False

    def _notify_bus(self):
        """Push a reload signal so every Verto widget refreshes its panel."""
        payload = {
            'id': self.id,
            'exten': self.exten,
            'is_occupied': self.is_occupied,
        }
        if release.version_info[0] < 15:
            import json
            self.env['bus.bus'].sendone(
                'connect_actions',
                json.dumps({'action': 'parking_state_changed', 'payload': payload}))
        else:
            self.env['bus.bus']._sendone(
                'connect_actions', 'parking_state_changed', payload)
