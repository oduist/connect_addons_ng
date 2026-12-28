# -*- coding: utf-8 -*-
import json
import logging
import secrets
import uuid
from urllib.parse import urljoin

from odoo import api, fields, models, release
if release.version_info[0] >= 19:
    from odoo.models import Constraint
from odoo.exceptions import ValidationError

from livekit import api as lk_api

from .settings import LivekitNotFound

logger = logging.getLogger(__name__)


class LivekitRoom(models.Model):
    _name = 'connect.livekit.room'
    _description = 'LiveKit Room'
    _inherit = ['mail.thread']
    _rec_name = 'name'
    _order = 'id desc'

    name = fields.Char(required=True)
    # LiveKit room name; the meet- prefix drives the ledger mapping (ADR-148).
    room_name = fields.Char(readonly=True, copy=False, index=True)
    sid = fields.Char('SID', readonly=True, copy=False)
    state = fields.Selection([
        ('draft', 'Draft'),
        ('active', 'Active'),
        ('finished', 'Finished'),
    ], default='draft', tracking=True, copy=False)
    user = fields.Many2one(
        'res.users', string='Organizer',
        default=lambda self: self.env.user)
    partner = fields.Many2one('res.partner', ondelete='set null')
    # Guests authenticate purely by this unguessable URL token.
    guest_token = fields.Char(readonly=True, copy=False, groups="connect.group_admin")
    public_url = fields.Char(compute='_get_public_url')
    record = fields.Boolean(string='Record Meeting')
    egress_sid = fields.Char(readonly=True, copy=False)
    empty_timeout = fields.Integer(
        default=300,
        help="Seconds the LiveKit room stays open with no participants.")
    max_participants = fields.Integer(default=10)
    call = fields.Many2one(
        'connect.call', readonly=True, copy=False, ondelete='set null')

    if release.version_info[0] >= 19:
        _room_name_uniq = Constraint(
            'UNIQUE(room_name)', 'Room name must be unique!')
        _guest_token_uniq = Constraint(
            'UNIQUE(guest_token)', 'Guest token must be unique!')
    else:
        _sql_constraints = [
            ('room_name_uniq', 'UNIQUE(room_name)',
             'Room name must be unique!'),
            ('guest_token_uniq', 'UNIQUE(guest_token)',
             'Guest token must be unique!'),
        ]

    @api.constrains('empty_timeout', 'max_participants')
    def _check_limits(self):
        # LiveKit takes unsigned numbers. A negative one would break joining.
        for rec in self:
            if rec.empty_timeout < 0 or rec.max_participants < 0:
                raise ValidationError(
                    'The empty timeout and the maximum number of '
                    'participants cannot be negative.')

    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            vals.setdefault(
                'room_name', 'meet-{}'.format(uuid.uuid4().hex[:8]))
            vals.setdefault('guest_token', secrets.token_urlsafe(16))
        return super().create(vals_list)

    def _get_public_url(self):
        api_url = self.env['connect.settings'].sudo().get_param('api_url')
        for rec in self:
            token = rec.sudo().guest_token
            rec.public_url = token and urljoin(
                api_url or '', '/livekit/meet/{}'.format(token))

    def _ensure_livekit_room(self):
        """Create the room on the LiveKit server (idempotent by name)."""
        self.ensure_one()
        room = self.env['connect.settings']._livekit_api_call(
            'room.create_room',
            lk_api.CreateRoomRequest(
                name=self.room_name,
                empty_timeout=self.empty_timeout or 300,
                # empty_timeout only covers a room nobody has joined. After
                # the last participant leaves, LiveKit waits 20 s by default.
                departure_timeout=self.empty_timeout or 300,
                max_participants=self.max_participants or 0,
                metadata=json.dumps({'room_id': self.id}),
            ))
        vals = {}
        # An expired room is created again under a new SID.
        if getattr(room, 'sid', None) and self.sid != room.sid:
            vals['sid'] = room.sid
        if self.state == 'draft':
            vals['state'] = 'active'
        if vals:
            self.sudo().write(vals)
        return room

    def action_join(self):
        self.ensure_one()
        return {
            'type': 'ir.actions.act_url',
            'url': self.public_url,
            'target': 'new',
        }

    def _lock_recording(self):
        """Allow one Egress start at a time.

        Two guests can join together, and the room_started webhook writes the
        same row. Without the lock Odoo would retry the losing request after
        it has already started a second Egress.
        """
        self.env.cr.execute(
            'SELECT id FROM connect_livekit_room WHERE id = %s FOR UPDATE',
            (self.id,))

    def action_start_recording(self):
        self.ensure_one()
        self._lock_recording()
        if self.egress_sid:
            raise ValidationError('Recording is already running!')
        if self.state != 'active':
            self._ensure_livekit_room()
        # Audio-only OGG by default: the recording feeds the transcription
        # pipeline; video composites can be added later.
        info = self.env['connect.settings']._livekit_api_call(
            'egress.start_room_composite_egress',
            lk_api.RoomCompositeEgressRequest(
                room_name=self.room_name,
                audio_only=True,
                file_outputs=[lk_api.EncodedFileOutput(
                    file_type=lk_api.EncodedFileType.OGG,
                    filepath='/out/{room_name}-{time}',
                )],
            ))
        self.write({'egress_sid': info.egress_id, 'record': True})

    def action_stop_recording(self):
        self.ensure_one()
        if not self.egress_sid:
            raise ValidationError('No recording is running!')
        try:
            self.env['connect.settings']._livekit_api_call(
                'egress.stop_egress',
                lk_api.StopEgressRequest(egress_id=self.egress_sid))
        except ValidationError as e:
            # LiveKit refuses to stop an Egress that has already ended. Its
            # webhook was lost or is still on the way. Free the room.
            if (not isinstance(e, LivekitNotFound)
                    and '(failed_precondition,' not in str(e)):
                raise
            logger.warning('LiveKit stop_egress %s: %s', self.egress_sid, e)
        # A later guest must not restart a deliberately stopped recording.
        self.write({'egress_sid': False, 'record': False})

    def action_close(self):
        self.ensure_one()
        try:
            self.env['connect.settings']._livekit_api_call(
                'room.delete_room',
                lk_api.DeleteRoomRequest(room=self.room_name))
        except LivekitNotFound as e:
            # The room may have expired on the server already.
            logger.warning('LiveKit delete_room %s: %s', self.room_name, e)
        self.write({'state': 'finished', 'egress_sid': False})

    def unlink(self):
        # Without its record nobody could close the meeting or stop Egress.
        active_rooms = self.filtered(
            lambda room: room.state == 'active').mapped('room_name')
        res = super().unlink()
        for room_name in active_rooms:
            try:
                self.env['connect.settings']._livekit_api_call(
                    'room.delete_room',
                    lk_api.DeleteRoomRequest(room=room_name))
            except ValidationError as e:
                # A retired server must not block the deletion.
                logger.warning('LiveKit delete_room %s: %s', room_name, e)
        return res

    @api.model
    def _get_room_by_guest_token(self, guest_token):
        """Resolve a meet link. Called with sudo from the public controller."""
        if not guest_token:
            return self.browse()
        return self.sudo().search(
            [('guest_token', '=', guest_token),
             ('state', '!=', 'finished')], limit=1)
