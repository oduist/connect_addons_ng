from odoo import _ as translate
from odoo.addons.connect.compat import check_access
import base64
import io
import secrets
from datetime import timedelta
from urllib.parse import urlsplit
from xml.etree import ElementTree as ET

import qrcode

from odoo import api, fields, models, tools
from .utils import complete_page, has_errors
from odoo.exceptions import AccessError, UserError, ValidationError


ADMIN = 'connect.group_admin'
DEVICE = 'connect.telnyx.device'
LINKED = ('invited', 'pending', 'review', 'active')
VALIDITY = timedelta(minutes=5)


def _linphone_profile(username, password):
    """Provision the first account in a clean Linphone profile, over TLS."""
    server = 'sip.telnyx.com'
    sections = {
        'misc': {'transient_provisioning': '1'},
        'sip': {'default_proxy': '0'},
        'proxy_0': {
            'reg_proxy': f'sip:{server}:5061;transport=tls',
            'reg_identity': f'sip:{username}@{server}',
            'reg_expires': '300',
            'reg_sendregister': '1',
        },
        'auth_info_0': {'username': username, 'passwd': password, 'domain': server},
    }
    root = ET.Element('config', xmlns='http://www.linphone.org/xsds/lpconfig.xsd')
    for section, values in sections.items():
        group = ET.SubElement(root, 'section', name=section)
        for key, value in values.items():
            ET.SubElement(group, 'entry', name=key, overwrite='true').text = value
    return ET.tostring(root, encoding='utf-8', xml_declaration=True)


class Settings(models.Model):
    _inherit = 'connect.settings'

    telnyx_device_limit = fields.Integer(
        'Additional phones per employee', default=3, groups=ADMIN,
        help='Count active phones, outstanding invitations and unresolved setups. Zero disables new invitations.')

    @api.model
    def _telnyx_shortcuts(self):
        user = self.env.user
        if not (user.has_group('connect.group_user') or user.has_group(ADMIN)) or not user.sudo().connect_user:
            return {}
        # Click-to-call uses the shared provider dispatcher. The WhatsApp action is Telnyx-specific.
        flags = {'call': True}
        try:
            flags['whatsapp'] = self._get_message_provider() == 'telnyx'
        except UserError:
            flags['whatsapp'] = False
        return flags

    @api.constrains('telnyx_device_limit')
    def _check_telnyx_device_limit(self):
        for rec in self:
            if not 0 <= rec.telnyx_device_limit <= 5:
                raise ValidationError('Allow between zero and five additional phones per employee.')


class Employee(models.Model):
    _inherit = 'connect.user'

    def _telnyx_call_methods(self):
        """Internal routing choices. Never return the SIP addresses over RPC."""
        self.ensure_one()
        if self.telnyx_practice or not self.active or not self.user.active or self.user.share:
            return {}
        flows = self.env['connect.telnyx.user_callflow'].search([
            ('user', '=', self.id), ('callflow_type', 'in', ('client', 'sip'))], order='prio, id')
        methods = {}
        for flow in flows:
            if flow.callflow_type == 'client':
                if self.telnyx_client_enabled and self.telnyx_client_username:
                    methods['client'] = (translate('Web phone'), self.telnyx_client_username, False)
                continue
            if self.telnyx_sip_enabled and self.telnyx_sip_username:
                methods['sip'] = (translate('Primary SIP phone'), self.telnyx_sip_username, False)
            for device in self._telnyx_devices():
                if device.company_id.id in self.env.companies.ids:
                    methods[f'device-{device.id}'] = (device.name, device.username, device.company_id.id)
        return methods

    @api.model
    def telnyx_call_methods(self, respect_provider=False):
        if not (self.env.user.has_group('connect.group_user') or self.env.user.has_group(ADMIN)):
            return []
        employee = self.search([('user', '=', self.env.uid)], limit=1)
        if not employee or (respect_provider and
                            self.env['connect.settings']._get_originate_provider() != 'telnyx'):
            return []
        return [{'id': key, 'name': values[0]} for key, values in employee._telnyx_call_methods().items()]


class Device(models.Model):
    _name = 'connect.telnyx.device'
    _description = 'Additional Telnyx SIP Phone'
    _order = 'id desc'

    name = fields.Char(required=True)
    employee_id = fields.Many2one('connect.user', required=True, index=True, ondelete='restrict')
    company_id = fields.Many2one('res.company', required=True, default=lambda self: self.env.company)
    state = fields.Selection([
        ('draft', 'Draft'), ('invited', 'Ready to scan'), ('pending', 'Connecting'),
        ('review', 'Check with Telnyx'), ('active', 'Active'), ('revoked', 'Revoked'),
    ], required=True, default='draft', readonly=True, copy=False)
    expires_at = fields.Datetime(readonly=True, copy=False)
    enrolled_at = fields.Datetime(readonly=True, copy=False)
    revoked_at = fields.Datetime(readonly=True, copy=False)
    authorized_by = fields.Many2one('res.users', readonly=True, copy=False)
    revoked_by = fields.Many2one('res.users', readonly=True, copy=False)
    connection_sid = fields.Char(readonly=True, copy=False, groups=ADMIN)
    account_sid = fields.Char(readonly=True, copy=False, groups=ADMIN)
    invitation = fields.Char(readonly=True, copy=False, groups=ADMIN)
    reference = fields.Char(readonly=True, copy=False, groups=ADMIN)
    claimed_at = fields.Datetime(readonly=True, copy=False, groups=ADMIN)
    credential_sid = fields.Char(readonly=True, copy=False, groups=ADMIN)
    username = fields.Char(readonly=True, copy=False, groups=ADMIN, index=True)
    qr_code = fields.Char(compute='_compute_qr_code', groups=ADMIN)

    @api.model_create_multi
    def create(self, vals_list):
        self.env['connect.settings']._telnyx_require_admin()
        allowed = {'name', 'employee_id', 'company_id'}
        if any(set(vals) - allowed for vals in vals_list):
            raise AccessError('Create a draft phone before connecting it.')
        # Do not let import or RPC defaults supply a credential or skip setup.
        safe = {key: value for key, value in self.env.context.items()
                if not key.startswith('default_') or key[8:] in allowed}
        return super(Device, self.with_context(safe)).create(vals_list).with_env(self.env)

    def write(self, vals):
        self.env['connect.settings']._telnyx_require_admin()
        check_access(self, 'write')
        if set(vals) - {'name', 'employee_id', 'company_id'}:
            raise AccessError('Use the setup and revocation actions to manage a phone.')
        for rec in self:
            rec._lock()
            if rec.state != 'draft':
                raise UserError('Only a draft phone can be edited.')
        return super().write(vals)

    @api.ondelete(at_uninstall=False)
    def _unlink_only_drafts(self):
        for rec in self:
            rec._lock()
            if rec.state != 'draft':
                raise UserError('Revoke the phone instead. Its history will be kept.')

    def _change(self, **vals):
        return super(Device, self).write(vals)

    def _lock(self):
        self.ensure_one()
        self.flush_recordset()
        self.env.cr.execute('SELECT id FROM connect_telnyx_device WHERE id = %s FOR UPDATE', [self.id])
        if not self.env.cr.fetchone():
            raise UserError('This phone no longer exists.')
        self.invalidate_recordset()

    def _admin_lock(self):
        self.ensure_one()
        self.env['connect.settings']._telnyx_require_admin()
        check_access(self, 'write')
        self._lock()

    def _usable(self):
        self.ensure_one()
        employee = self.employee_id
        return (self.state == 'active' and self.username and not employee.telnyx_practice
                and employee.active and employee.user.active
                and not employee.user.share and self.company_id in employee.user.company_ids
                and self.connection_sid == employee.telnyx_domain.sid
                and self.env['connect.settings']._telnyx_binding_state() == 'ready')

    def _check_employee(self):
        employee = self.employee_id.sudo()
        if employee.telnyx_practice:
            raise UserError('Practice phones cannot be paired with SIP devices.')
        if (not employee.active or not employee.user.active or employee.user.share
                or self.company_id not in employee.user.company_ids or not employee.telnyx_domain.sid):
            raise UserError('Choose an active employee in this company with a provisioned Telnyx domain.')
        if self.connection_sid and self.connection_sid != employee.telnyx_domain.sid:
            raise UserError('The SIP connection changed. Revoke this invitation first.')
        return employee

    def _reserve_slot(self):
        employee = self._check_employee()
        # Force a new row version. A lock alone cannot refresh a count in an
        # overlapping REPEATABLE READ transaction for another device.
        self.env.cr.execute(
            'UPDATE connect_user SET write_date = write_date WHERE id = %s', [employee.id])
        limit = self.env['connect.settings'].sudo().get_param('telnyx_device_limit')
        count = self.sudo().search_count([
            ('employee_id', '=', employee.id), ('id', '!=', self.id),
            '|', ('state', 'in', ('pending', 'review', 'active')),
            '&', ('state', '=', 'invited'), ('expires_at', '>', fields.Datetime.now())])
        if count >= limit:
            raise UserError('The employee has reached the additional phone limit.')
        return employee

    @api.model
    def _base_url(self):
        url = (self.env['connect.settings'].sudo().get_param('api_url') or '').rstrip('/')
        parsed = urlsplit(url)
        if parsed.scheme != 'https' or not parsed.hostname or parsed.query or parsed.fragment or parsed.username:
            raise UserError('Set an HTTPS Connect API URL before connecting a phone.')
        return url

    def action_invite(self):
        self._admin_lock()
        if self.state not in ('draft', 'invited'):
            raise UserError('Revoke this phone and start a new setup.')
        settings = self.env['connect.settings']
        settings._telnyx_check_binding()
        self._base_url()
        employee = self._reserve_slot()
        account = settings._telnyx_identity()
        self._change(
            state='invited', authorized_by=self.env.uid, account_sid=account,
            connection_sid=employee.telnyx_domain.sid, invitation=secrets.token_hex(24),
            expires_at=fields.Datetime.now() + VALIDITY)
        return True

    def _signature(self):
        self.ensure_one()
        installation = self.env['connect.settings']._telnyx_installation_key()
        return tools.hmac(self.sudo().env, DEVICE, (
            installation, self.id, self.company_id.id, self.employee_id.id, self.employee_id.user.id,
            self.connection_sid, self.account_sid, self.invitation, fields.Datetime.to_string(self.expires_at)))

    def _valid(self):
        return (self.state == 'invited' and self.invitation and self.expires_at
                and self.expires_at > fields.Datetime.now()
                and self.env['connect.settings']._telnyx_binding_state() == 'ready')

    def _provision_url(self):
        self.ensure_one()
        if not self._valid():
            return False
        return f'{self._base_url()}/telnyx/device/{self.id}/{self._signature()}/linphone.xml'

    @api.depends('state', 'invitation', 'expires_at')
    def _compute_qr_code(self):
        for rec in self:
            try:
                url = rec._provision_url() if rec.id else False
            except UserError:
                # A changed API URL must not block opening or revoking the phone.
                url = False
            if url:
                output = io.BytesIO()
                qrcode.make(url, box_size=6, border=4).save(output, format='PNG')
                rec.qr_code = base64.b64encode(output.getvalue()).decode('ascii')
            else:
                rec.qr_code = False

    def _claim(self, signature):
        """Persist the claim before any request that can mint a credential."""
        if not self.exists() or not self._valid() or not secrets.compare_digest(
                self._signature().encode(), signature.encode()):
            return False
        self._lock()
        if not self._valid() or not secrets.compare_digest(self._signature().encode(), signature.encode()):
            return False
        self._reserve_slot()
        self._change(
            state='pending', invitation=False, expires_at=False, claimed_at=fields.Datetime.now(),
            reference='odoo-device-' + secrets.token_hex(16))
        return True

    def _carrier(self):
        settings = self.env['connect.settings'].sudo()
        settings._telnyx_check_binding()
        if self.account_sid != settings._telnyx_identity():
            raise UserError('Check the Telnyx account before managing this phone.')
        return settings.get_telnyx_client().with_options(max_retries=0, timeout=10).telephony_credentials

    def _activate(self):
        self._lock()
        if self.state != 'pending':
            return False
        employee = self._check_employee()
        # Prepare the shared SIP ring step before the external side effect.
        employee._manage_telnyx_channel_callflow('sip', True)
        try:
            data = self._carrier().create(connection_id=self.connection_sid, name=self.reference).data
            if not (data.id and data.sip_username and data.sip_password):
                raise ValueError('Missing phone data')
            xml = _linphone_profile(data.sip_username, data.sip_password)
        except Exception:
            # The carrier may have accepted the request. Keep the unique
            # reference for reconciliation, never log the response or retry.
            self._change(state='review')
            return False
        self._change(state='active', credential_sid=data.id, username=data.sip_username,
                     enrolled_at=fields.Datetime.now())
        return xml

    def _find_credential(self):
        result = self.env['connect.settings'].sudo()._telnyx_api_request(
            'GET', 'telephony_credentials', params={'filter[name]': self.reference}, timeout=10)
        rows = result.get('data') if not has_errors(result) else None
        if not isinstance(rows, list) or len(rows) > 1 or not complete_page(result, rows):
            raise UserError('Check the credential in Telnyx before revoking this phone.')
        if not rows:
            return False
        row = rows[0]
        if (has_errors(row) or row.get('name') != self.reference or not row.get('id')
                or row.get('resource_id') != 'connection:' + self.connection_sid):
            raise UserError('The returned credential does not belong to this phone.')
        return row['id']

    def action_revoke(self):
        self._admin_lock()
        if self.state not in LINKED:
            raise UserError('Only a linked phone or invitation can be revoked.')
        if self.state in ('pending', 'review') and self.claimed_at + timedelta(minutes=1) > fields.Datetime.now():
            raise UserError('Wait one minute for setup to finish before checking with Telnyx.')
        if self.state != 'invited':
            carrier = self._carrier()
            sid = self.credential_sid or self._find_credential()
            if sid:
                try:
                    carrier.delete(sid)
                except Exception as exc:
                    if getattr(exc, 'status_code', None) != 404:
                        raise UserError('Telnyx did not confirm revocation. Check the phone and retry.') from None
        self._change(state='revoked', revoked_at=fields.Datetime.now(), revoked_by=self.env.uid,
                     invitation=False, expires_at=False)
        return True
