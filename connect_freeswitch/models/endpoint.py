import re
from odoo import fields, models, api
from odoo.exceptions import AccessError, ValidationError

from odoo.addons.connect.compat import check_access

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
    exten = fields.Many2one(
        'connect.freeswitch.exten', ondelete='set null', readonly=True, copy=False)
    exten_number = fields.Char(related='exten.number', store=True)
    active = fields.Boolean(default=True)
    auth_user = fields.Char(string='Auth User', copy=False)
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

    # The owner may tune the handset. Owner, login, extension and activity
    # decide who receives calls, so they stay with administrators.
    _USER_WRITABLE_FIELDS = {'name', 'originate_ring', 'auto_answer_header'}

    def write(self, vals):
        if not self.env.su and not self.env.user.has_group('connect.group_admin'):
            denied = set(vals) - self._USER_WRITABLE_FIELDS
            if denied:
                raise AccessError(
                    'Only a Connect administrator can change these endpoint '
                    'fields: {}'.format(', '.join(sorted(denied))))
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
        bridge_number = exten.number if exten else self.exten_number or self.auth_user
        if not bridge_number:
            return ''
        number = exten._dialed_number(params) if exten else bridge_number
        if self.auth_user and re.search(r'[,|]', bridge_number):
            # Both characters separate targets in a bridge string.
            bridge_number = 'fs_ep+{}+'.format(self.id)
        fs_domain = self.env['connect.settings'].sudo().get_param('freeswitch_domain') or '${domain}'

        return self.env['connect.freeswitch.template'].render('dialplan_user_bridge', {
            'number': re.escape(number),
            'bridge_number': bridge_number,
            'user_id': self.connect_user_id.id if self.connect_user_id else 0,
            'exten_id': exten.id if exten else None,
            'record_calls': False,
            'recording_url': '',
            'record_now': False,
            'fs_domain': fs_domain,
            'voicemail_enabled': False,
            'voicemail_prompt': '',
            'voicemail_lang': 'en-US',
            'voicemail_recording_url': '',
        })

    def action_regenerate_auth_password(self):
        """Issue a fresh auto-generated passphrase for the SIP credential."""
        check_access(self, 'write')
        # sudo: owners can reissue their own secret but not choose it.
        for record in self.sudo():
            record.auth_password = generate_passphrase()
        return True

    def _captured_extension(self):
        """Extension of another user or handset that equals this SIP login.

        The directory resolves a login before an extension number, so such a
        login would receive that extension's calls.
        """
        self.ensure_one()
        endpoint = self.sudo()
        if not endpoint.auth_user or not endpoint.active:
            return None
        exten = self.env['connect.freeswitch.exten'].sudo().search(
            [('number', '=', endpoint.auth_user)], limit=1)
        dst = exten._stored_dst() if exten else None
        if (dst and dst._name in ('connect.user', self._name)
                and dst != endpoint and dst != endpoint.connect_user_id):
            return exten
        return None

    @api.constrains('auth_user', 'active', 'connect_user_id')
    def _check_auth_user(self):
        for record in self:
            if record.auth_user and not re.match(r'^[a-zA-Z0-9_.-]+$', record.auth_user):
                raise ValidationError(
                    "Auth user '{}' contains invalid characters. "
                    "Only letters, digits, hyphens, underscores and dots "
                    "are allowed.".format(record.auth_user))
            # sudo: a user cannot see that someone else owns the login.
            if record.auth_user and record.active and self.sudo().search_count([
                    ('auth_user', '=', record.auth_user),
                    ('id', '!=', record.id)], limit=1):
                raise ValidationError(
                    "Auth user '{}' is already used by another endpoint.".format(
                        record.auth_user))
            web_user = self.env['connect.user'].sudo()._resolve_verto_login(record.auth_user)
            if record.active and web_user.connect_user:
                # The directory resolves SIP logins first.
                raise ValidationError(
                    "Auth user '{}' is the web phone login of {}. That phone "
                    "could not log in or receive calls.".format(
                        record.auth_user, web_user.name))
            if record._captured_extension():
                raise ValidationError(
                    "Auth user '{}' is the extension number of someone else. "
                    "Their calls would ring this endpoint.".format(record.auth_user))
