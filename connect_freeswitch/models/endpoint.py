import re
from odoo import fields, models, api
from odoo.exceptions import ValidationError

from .passphrase import generate_passphrase


AUTO_ANSWER_HEADERS = [
    ('Alert-Info:answer-after=0', 'Alert-Info:answer-after=0'),
    ('Alert-Info: Info=Alert-Autoanswer', 'Alert-Info: Info=Alert-Autoanswer'),
    ('Alert-Info: Info=Auto Answer', 'Alert-Info: Info=Auto Answer'),
    ('Alert-Info: ;info=alert-autoanswer', 'Alert-Info: ;info=alert-autoanswer'),
    ('Alert-Info: <sip:>;info=alert-autoanswer', 'Alert-Info: <sip:>;info=alert-autoanswer'),
    ('Alert-Info: Ring Answer', 'Alert-Info: Ring Answer'),
    ('Answer-Mode: Auto', 'Answer-Mode: Auto'),
    ('Call Info: Answer-After=0', 'Call Info: Answer-After=0'),
    ('Call-Info: Auto Answer', 'Call-Info: Auto Answer'),
    ('Call-Info: <sip:>;answer-after=0', 'Call-Info: <sip:>;answer-after=0'),
    ('P-Auto-Answer: normal', 'P-Auto-Answer: normal'),
]


class ConnectEndpoint(models.Model):
    _name = 'connect.freeswitch.endpoint'
    _description = 'FreeSWITCH Endpoint'

    name = fields.Char(string='Name', required=True)
    connect_user_id = fields.Many2one('connect.user', string='Connect User', ondelete='cascade')
    exten = fields.Many2one('connect.freeswitch.exten', ondelete='set null', readonly=True)
    exten_number = fields.Char(related='exten.number', store=True)
    active = fields.Boolean(default=True)
    auth_user = fields.Char(string='Auth User')
    auth_password = fields.Char(
        string='Auth Password',
        readonly=True, copy=False,
        default=lambda self: generate_passphrase(),
        help='SIP credential. Auto-generated as a typeable passphrase '
             '(five word+digit groups). Read-only and auto-managed — use the '
             'Regenerate button to issue a new one.')
    originate_ring = fields.Boolean(string='Originate Ring', default=True,
        help='Include this endpoint when originating click-to-call calls.')
    auto_answer_header = fields.Selection(
        selection=AUTO_ANSWER_HEADERS,
        string='Auto-Answer Header',
        help='SIP header sent to auto-answer the phone during click-to-call originate.')

    def write(self, vals):
        result = super().write(vals)
        if any(field in vals for field in ('auth_user', 'exten', 'active')):
            self.env['connect.fs_fifo']._refresh_consumers(self)
        return result

    def unlink(self):
        self.env['connect.fs_fifo']._refresh_consumers(self)
        return super().unlink()

    def create_extension(self):
        self.ensure_one()
        return self.env['connect.freeswitch.exten'].create_extension(self, self._name)

    @api.private
    def generate_dialplan(self, params, exten=None):
        """Generate FreeSWITCH dialplan to bridge to this standalone endpoint."""
        self.ensure_one()
        number = exten.number if exten else self.exten_number or self.auth_user
        if not number:
            return ''
        fs_domain = self.env['connect.settings'].sudo().get_param('freeswitch_domain') or '${domain}'

        return self.env['connect.freeswitch.template'].render('dialplan_user_bridge', {
            'number': re.escape(number),
            'user_id': self.connect_user_id.id if self.connect_user_id else 0,
            'exten_id': exten.id if exten else None,
            'record_calls': False,
            'recording_url': '',
            'fs_domain': fs_domain,
            'voicemail_enabled': False,
            'voicemail_prompt': '',
            'voicemail_lang': 'en-US',
            'voicemail_recording_url': '',
        })

    def action_regenerate_auth_password(self):
        """Issue a fresh auto-generated passphrase for the SIP credential."""
        for record in self:
            record.auth_password = generate_passphrase()
        return True

    @api.constrains('auth_user')
    def _check_auth_user(self):
        for record in self:
            if record.auth_user and not re.match(r'^[a-zA-Z0-9_.-]+$', record.auth_user):
                raise ValidationError(
                    "Auth user '{}' contains invalid characters. "
                    "Only letters, digits, hyphens, underscores and dots "
                    "are allowed.".format(record.auth_user))
