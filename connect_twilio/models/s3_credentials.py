"""Two-step replacement of a Twilio AWS credential for recording storage."""

from odoo import api, fields, models
from odoo.exceptions import AccessError, ValidationError

from .twilio_api import paid_request, read_pages, reload_form, request, require_admin, valid_sid

NAME = 'connect-s3-recordings'
BINDING = {'twilio_aws_credential_sid', 'twilio_aws_credential_account', 'twilio_aws_pending_sid'}


class AwsCredentials:
    """One bounded inventory on the global Accounts API, scoped to the logged-in account."""

    def __init__(self, settings):
        self.env = settings.env
        self.account = settings.account_sid
        if not valid_sid(self.account, 'AC') or not settings.sudo().auth_token:
            raise ValidationError('Configure the Account SID and Auth Token for the Twilio Accounts API.')
        if settings.twilio_aws_credential_account and settings.twilio_aws_credential_account != self.account:
            raise ValidationError('The AWS credential belongs to another Twilio account. Check the Console first.')
        client = settings.get_client()
        if client.username != self.account:
            raise ValidationError('Unexpected Twilio account for AWS credential management.')
        client.edge = client.region = None
        self.api = client.accounts.v1.credentials.aws
        self.items = read_pages(self.api, 'AWS credential inventory')

    def check(self, item, name, sid=None):
        if (item.account_sid != self.account or not valid_sid(item.sid, 'CR')
                or sid and item.sid != sid or item.friendly_name != name):
            raise ValidationError('Unexpected Twilio AWS credential, name or account. Check the Console.')
        return item.sid

    def find(self, name):
        matches = [item for item in self.items if item.friendly_name == name]
        if len(matches) > 1:
            raise ValidationError('Several AWS credentials share a name. Resolve the duplicates in Twilio first.')
        return self.check(matches[0], name) if matches else False

    def fetch(self, sid, *, allow_missing=False):
        if not valid_sid(sid, 'CR'):
            raise ValidationError('Invalid Twilio AWS credential SID.')
        return request('AWS credential lookup', self.api(sid).fetch, allow_missing=allow_missing)

    def verify(self, name, sid):
        if not sid or self.find(name) != sid:
            raise ValidationError('The stored AWS credential no longer matches Twilio. Check the Console.')
        self.check(self.fetch(sid), name, sid)
        return sid

    def create_or_find(self, settings, name):
        sid = self.find(name)
        if sid:
            return self.verify(name, sid)
        payload = {'credentials': '%s:%s' % (settings.aws_access_key_id, settings.sudo().aws_secret_access_key),
                   'friendly_name': name}

        def submit():
            item = request('AWS credential creation', self.api.create, **payload)
            return {'sid': self.check(item, name)}

        return paid_request(self.env, 'CreateCredentialAws', settings.id, payload, submit)['sid']

    def finish(self, old, pending):
        """Recover also after a lost DELETE or rename response. Never select a deletion by name."""
        candidate = self.fetch(pending)
        previous = self.fetch(old, allow_missing=True)
        name = replacement_name(old)
        if previous is not None:
            self.check(previous, NAME, old)
            if self.find(NAME) != old:
                raise ValidationError('The current Twilio credential changed. Refresh the settings.')
        elif self.find(NAME) == old:
            raise ValidationError('Twilio still lists the old credential. Check the Console before retrying.')
        if previous is None and candidate.friendly_name == NAME:
            if self.find(NAME) != pending or self.find(name):
                raise ValidationError('Check both credential names in the Console before retrying.')
            self.check(candidate, NAME, pending)
            return
        self.check(candidate, name, pending)
        if self.find(name) != pending or not previous and self.find(NAME):
            raise ValidationError('Twilio AWS credential names changed. Check both SIDs before retrying.')
        if previous is not None and not request('old AWS credential removal', self.api(old).delete):
            raise ValidationError('Removal was not confirmed. Check the Console before retrying.')
        updated = request('replacement credential rename', self.api(pending).update, friendly_name=NAME)
        self.check(updated, NAME, pending)


def replacement_name(sid):
    return NAME + '-next-' + sid[2:]


class Settings(models.Model):
    _inherit = 'connect.settings'

    twilio_manage_aws_credentials = fields.Boolean(
        string='Manage AWS credentials in Twilio', groups='connect.group_admin', copy=False)
    twilio_aws_credential_sid = fields.Char(
        string='Twilio AWS Credential SID', readonly=True, groups='connect.group_admin', copy=False)
    twilio_aws_credential_account = fields.Char(
        string='Twilio credential account', readonly=True, groups='connect.group_admin', copy=False)
    twilio_aws_pending_sid = fields.Char(
        string='Replacement SID', readonly=True, groups='connect.group_admin', copy=False)
    twilio_aws_confirm_removal = fields.Char(
        string='Type the old SID to retire it', groups='connect.group_admin', copy=False)

    connect_matches_twilio_aws_confirm_removal = fields.Boolean(compute='_compute_connect_matches_twilio_aws_confirm_removal', groups='connect.group_admin')

    @api.depends('twilio_aws_confirm_removal', 'twilio_aws_credential_sid')
    def _compute_connect_matches_twilio_aws_confirm_removal(self):
        for rec in self:
            rec.connect_matches_twilio_aws_confirm_removal = rec.twilio_aws_confirm_removal == rec.twilio_aws_credential_sid

    @api.model_create_multi
    def create(self, vals_list):
        if (any(BINDING.intersection(values) for values in vals_list)
                or any(self.env.context.get('default_' + key) for key in BINDING)):
            raise AccessError('Link a Twilio AWS credential using the S3 settings actions.')
        return super().create(vals_list)

    def write(self, vals):
        if BINDING.intersection(vals):
            raise AccessError('Only the S3 settings actions can change a Twilio credential binding.')
        return super().write(vals)

    def _bind_aws(self, current, pending=False):
        super().write({'twilio_aws_credential_sid': current, 'twilio_aws_pending_sid': pending,
                       'twilio_aws_credential_account': self.account_sid if current else False,
                       'twilio_aws_confirm_removal': False})
        return reload_form()

    def _lock_aws(self, *, keys=False, confirm=False):
        self.ensure_one()
        require_admin(self)
        self.env.cr.execute('SELECT id FROM connect_settings WHERE id = %s FOR UPDATE', (self.id,))
        if not self.env.cr.fetchone() or self != self.search([], limit=1):
            raise ValidationError('Open the active S3 settings before managing AWS credentials.')
        if not self.s3_recordings_enabled or not self.twilio_manage_aws_credentials:
            raise ValidationError('Enable S3 recording storage and AWS credential management first.')
        if keys and not (self.aws_access_key_id and self.sudo().aws_secret_access_key):
            raise ValidationError('Set the AWS access key and secret first.')
        if confirm and (not self.twilio_aws_credential_sid
                        or self.env.context.get('aws_current') != self.twilio_aws_credential_sid
                        or self.env.context.get('aws_pending') != self.twilio_aws_pending_sid):
            raise ValidationError('Reopen S3 settings and confirm the current credential SIDs.')

    def action_create_twilio_aws_credential(self):
        self._lock_aws(keys=True)
        if self.twilio_aws_pending_sid:
            raise ValidationError('A replacement is already pending.')
        registry = AwsCredentials(self)
        current = self.twilio_aws_credential_sid
        sid = registry.verify(NAME, current) if current else registry.create_or_find(self, NAME)
        return self._bind_aws(sid)

    def action_recreate_twilio_aws_credential(self):
        """Prepare only. Keep the existing RPC safe for callers using the old button."""
        self._lock_aws(keys=True)
        old = self.twilio_aws_credential_sid
        if not old or self.twilio_aws_pending_sid:
            raise ValidationError('Link a current credential and finish any pending rotation first.')
        registry = AwsCredentials(self)
        registry.verify(NAME, old)
        pending = registry.create_or_find(self, replacement_name(old))
        if pending == old:
            raise ValidationError('The replacement must have a different SID.')
        return self._bind_aws(old, pending)

    def action_twilio_finish_aws_rotation(self):
        self._lock_aws(confirm=True)
        old, pending = self.twilio_aws_credential_sid, self.twilio_aws_pending_sid
        if not pending or pending == old or self.twilio_aws_confirm_removal != old:
            raise ValidationError('Verify the replacement in the Console and type the old SID to retire it.')
        AwsCredentials(self).finish(old, pending)
        return self._bind_aws(pending)

    def action_twilio_forget_aws_credential(self):
        """Local recovery after an account switch or a manual repair in the Console."""
        self._lock_aws(confirm=True)
        return self._bind_aws(False)
