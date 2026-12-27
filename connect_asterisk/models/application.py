"""Typed actions for an internal, revisioned PBX application."""
import re

from odoo import api, fields, models
from odoo.exceptions import ValidationError

from .pbx import EXT, SOUND


OPERATIONS = [('play', 'Play sound'), ('say', 'Say digits'), ('wait', 'Pause'),
              ('music', 'Play hold music'), ('prefix', 'If caller starts with'),
              ('goto', 'Route to extension'), ('hangup', 'End call')]


class ApplicationStep(models.Model):
    _name = 'connect.asterisk.app.step'
    _description = 'Asterisk Application Step'
    _rec_name = 'operation'
    _order = 'sequence, id'

    extension_id = fields.Many2one(EXT, required=True, index=True, ondelete='cascade')
    sequence = fields.Integer(default=10)
    operation = fields.Selection(OPERATIONS, required=True, default='play', string='Action')
    sound_id = fields.Many2one(SOUND, ondelete='restrict', string='Sound')
    seconds = fields.Integer()
    value = fields.Char(string='Digits or prefix')
    target_id = fields.Many2one(EXT, ondelete='restrict', string='Destination')

    @api.onchange('operation')
    def _onchange_operation(self):
        self.sound_id = False
        self.target_id = False
        self.value = False
        self.seconds = 1 if self.operation in ('wait', 'music') else 0

    @api.constrains('extension_id', 'operation', 'sound_id', 'seconds', 'value', 'target_id')
    def _check_step(self):
        for rec in self:
            rec._export_step()

    def _export_step(self):
        self.ensure_one()
        op = self.operation
        if self.extension_id.kind != 'application':
            raise ValidationError('Only a call application can have steps.')
        entry = dict(op=op)
        if op in ('play', 'music'):
            if not self.sound_id:
                raise ValidationError('Select a sound to play.')
            entry['sound'] = self.sound_id.id
        if op in ('wait', 'music'):
            if not 1 <= self.seconds <= 60:
                raise ValidationError('Use 1–60 seconds for a pause or music step.')
            entry['seconds'] = self.seconds
        if op in ('say', 'prefix'):
            pattern = r'[+]?[0-9]{1,20}' if op == 'prefix' else r'[0-9]{1,20}'
            if not re.fullmatch(pattern, self.value or ''):
                raise ValidationError('Use 1–20 digits. A caller prefix can start with +.')
            entry['value'] = self.value
        if op in ('prefix', 'goto'):
            if not self.target_id or self.target_id == self.extension_id:
                raise ValidationError('Select another extension as the destination.')
            entry['target'] = self.target_id.number
        return entry

    def _export_steps(self):
        if not 1 <= len(self) <= 24:
            raise ValidationError('Add 1–24 steps to each call application.')
        steps = [rec._export_step() for rec in self.sorted(lambda r: (r.sequence, r.id))]
        for index, step in enumerate(steps):
            if (step['op'] in ('goto', 'hangup')) != (index == len(steps) - 1):
                raise ValidationError('Finish with Route to extension or End call. Remove any steps after it.')
        if sum(step.get('seconds', 0) for step in steps) > 120:
            raise ValidationError('Limit pauses and hold music to 120 seconds per application.')
        return steps
