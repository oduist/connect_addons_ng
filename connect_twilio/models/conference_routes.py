"""Route explicitly selected calls through a Twilio conference."""

from odoo.addons.connect import compat
from urllib.parse import urlsplit

from odoo import api, fields, models
from odoo.exceptions import UserError, ValidationError
from odoo.addons.connect.compat import invalidate_read_access
from odoo.addons.connect.models.channel import CALL_END_STATUSES

from .conference import ADMIN, ROLES


class Settings(models.Model):
    _inherit = 'connect.settings'

    twilio_conferences = fields.Boolean('Enable conferences', groups=ADMIN,
        help='Allow selected calls to start in a billable Twilio conference.')
    twilio_conference_outbound = fields.Boolean('External click-to-call', groups=ADMIN,
        help='Start outgoing phone calls from Odoo in a conference after the operator answers.')
    twilio_conference_supervise = fields.Boolean('Allow supervisor participation', groups=ADMIN)
    twilio_conference_record = fields.Boolean('Record conferences from the start', groups=ADMIN,
        help='The recording includes consultations unless paused. Check applicable consent requirements.')
    twilio_conference_music = fields.Char('Music URL', groups=ADMIN,
        help='Public HTTPS audio file for waiting and hold. Leave blank for Twilio music.')

    @api.constrains('twilio_conference_music')
    def _check_music_url(self):
        for rec in self.sudo():
            if rec.twilio_conference_music:
                url = urlsplit(rec.twilio_conference_music)
                if (url.scheme != 'https' or not url.hostname or url.username is not None
                        or url.query or url.fragment):
                    raise ValidationError('Use a public HTTPS audio URL without credentials or a query string.')


class Number(models.Model):
    _inherit = 'connect.twilio.number'

    twilio_conference = fields.Boolean('Use a conference', groups=ADMIN,
        help='For a direct user route, ring a single Twilio phone and allow private consultation.')


class Channel(models.Model):
    _inherit = 'connect.channel'

    twilio_room_id = fields.Many2one('connect.twilio.conference', index=True, copy=False, groups=ADMIN)
    twilio_role = fields.Selection(ROLES, string='Role', copy=False, groups=ADMIN)
    twilio_label = fields.Char(copy=False, groups=ADMIN)
    twilio_member_user = fields.Many2one('res.users', string='User', copy=False, groups=ADMIN)
    twilio_joined_at = fields.Datetime('Joined', copy=False, groups=ADMIN)
    twilio_left_at = fields.Datetime('Left', copy=False, groups=ADMIN)
    twilio_mute = fields.Boolean('Muted', copy=False, groups=ADMIN)
    twilio_hold = fields.Boolean('On hold', copy=False, groups=ADMIN)
    twilio_conf_sequence = fields.Integer(copy=False, groups=ADMIN)


class Call(models.Model):
    _inherit = 'connect.call'

    twilio_conference_id = fields.Many2one('connect.twilio.conference', compute='_compute_conference',
                                            groups='connect.group_user')
    twilio_in_conference = fields.Boolean(compute='_compute_conference', groups='connect.group_user')

    def write(self, vals):
        result = super().write(vals)
        if {'routing_company_id', 'partner'} & vals.keys():
            invalidate_read_access(self.env, 'connect.twilio.conference')
        return result

    @api.depends_context('uid', 'company')
    @api.depends('channels.twilio_room_id', 'channels.twilio_joined_at', 'channels.twilio_left_at')
    def _compute_conference(self):
        # Record rules filter these results. Never sudo the conference link.
        rooms = self.env['connect.twilio.conference'].search([('call_id', 'in', self.ids)])
        by_call = {room.call_id.id: room.id for room in rooms}
        for rec in self:
            rec.twilio_conference_id = by_call.get(rec.id, False)
            rec.twilio_in_conference = bool(rec.sudo().channels.filtered('twilio_room_id'))

    def action_open_twilio_conference(self):
        self.ensure_one()
        compat.check_access(self, 'read')
        room = self.twilio_conference_id
        if not room:
            raise UserError('There is no conference available for this call.')
        compat.check_access(room, 'read')
        return {'type': 'ir.actions.act_window', 'res_model': room._name, 'view_mode': 'form',
                'res_id': room.id, 'target': 'current'}

    def process_call_event(self, channel, error_data=None, **options):
        # A first agent can leave during a handoff while the customer is
        # still connected. The room, not that independent REST leg, is the
        # lifetime of the business call. Ordinary calls use core aggregation.
        room = channel.sudo().twilio_room_id if channel else False
        if not room:
            # Keep provider timestamps intact. Older cores receive no extra
            # keywords when their callers use the original signature.
            return super().process_call_event(channel, error_data, **options)
        room._lock()
        if channel.status in CALL_END_STATUSES:
            room._left(channel.sudo(), channel.status)
        elif not room.ended_at:
            room._update_state()
        return room.call_id.id
