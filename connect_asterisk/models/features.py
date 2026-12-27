"""Managed feature codes follow the agent's acknowledged revision."""
import re

from odoo import api, fields, models
from odoo.exceptions import ValidationError

from .pbx import ADMIN, VERSION

DEFAULTS = dict(pickup='*8', blind='##', attended='*7', abort='**',
                park=7000, slots=20, seconds=60)
# Asterisk defaults that take precedence over an equal abort code.
CONSULTATION = ('*2', '*3', '*4')


class Settings(models.Model):
    _inherit = 'connect.settings'

    asterisk_pickup_code = fields.Char(string='Group pickup', default='*8', groups=ADMIN)
    asterisk_blind_code = fields.Char(string='Blind transfer', default='##', groups=ADMIN)
    asterisk_park_number = fields.Integer(string='Parking extension', default=7000, groups=ADMIN)
    asterisk_park_slots = fields.Integer(string='Parking slots', default=20, groups=ADMIN,
                                         help='Reserve this many numbers after the parking extension.')
    asterisk_park_seconds = fields.Integer(string='Return after (s)', default=60, groups=ADMIN)

    def _pbx_features(self, extensions):
        self.ensure_one()
        codes = dict(pickup=self.asterisk_pickup_code, blind=self.asterisk_blind_code,
                     attended=self.asterisk_attended_transfer_sequence,
                     abort=self.asterisk_disconnect_call_sequence)
        if any(not re.fullmatch(r'[*#][0-9*#]{1,6}', code or '') for code in codes.values()):
            raise ValidationError('Use 2–7 digits, * or #, starting with * or # for phone codes.')
        ordered = sorted([*codes.values(), '*43'])
        if any(b.startswith(a) for a, b in zip(ordered, ordered[1:])):
            raise ValidationError('Phone codes must be distinct and cannot prefix one another or *43.')
        if any(codes['abort'].startswith(code) for code in CONSULTATION):
            raise ValidationError('*2, *3 and *4 complete, merge or swap calls during a consultation. '
                                  'Choose another code to cancel it.')
        park, slots, seconds = self.asterisk_park_number, self.asterisk_park_slots, self.asterisk_park_seconds
        if not (1 <= park <= 99999999 and 1 <= slots <= 100 and 5 <= seconds <= 3600):
            raise ValidationError('Use a parking extension of 1–8 digits, 1–100 slots and 5–3600 seconds.')
        if any(park <= int(d.number) <= park + slots for d in extensions):
            raise ValidationError(f'Numbers {park}–{park + slots} are reserved for parking.')
        return dict(codes, park=park, slots=slots, seconds=seconds)

    @api.model
    def _active_pbx_features(self, revision=None):
        if revision is None:
            revision = self.sudo().get_param('asterisk_pbx_applied')
        elif type(revision) is not int or not 0 < revision <= 2147483647:
            return DEFAULTS.copy()
        record = self.env[VERSION].sudo().browse(revision).exists() if revision else None
        return dict(DEFAULTS, **(record.feature_codes or {})) if record else DEFAULTS.copy()
