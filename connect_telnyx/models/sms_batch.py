"""Use Odoo's SMS queue, template rendering, duplicate filtering and dispatch lifecycle."""
from datetime import timedelta
import logging

from psycopg2.errors import UniqueViolation
from psycopg2.extensions import TransactionRollbackError

from odoo.addons.connect.compat import check_access
from odoo import SUPERUSER_ID, api, fields, models, release, tools
from odoo.exceptions import UserError
from odoo.addons.sms.tools.sms_api import SmsApiBase

from .message import MASS_SMS


if release.version_info[0] >= 19:
    from odoo.models import Constraint


_logger = logging.getLogger(__name__)
REPLAY = 'Check this SMS in Telnyx before composing a new one.'


class SmsDispatch(models.Model):
    """Only the queue worker and validated Telnyx wizards reserve outbound requests."""
    _name = 'connect.telnyx.sms.dispatch'
    _description = 'Telnyx SMS dispatch reservation'
    _rec_name = 'sms_uuid'

    sms_uuid = fields.Char(required=True)
    intent_key = fields.Char()
    mailing_ref = fields.Integer(index=True)

    if release.version_info[0] >= 19:
        _intent_unique = Constraint('UNIQUE(intent_key)', REPLAY)
        _dispatch_unique = Constraint('UNIQUE(sms_uuid)', REPLAY)
    else:
        _sql_constraints = [('dispatch_unique', 'UNIQUE(sms_uuid)', REPLAY),
                            ('intent_unique', 'UNIQUE(intent_key)', REPLAY)]

    @api.model
    def _reserve_wizard(self, wizard):
        # Odoo can retry the whole RPC after the carrier accepted the request.
        # The transient record ID survives that retry, the local receipt does not.
        if not isinstance(wizard, models.BaseModel):
            return
        wizard.ensure_one()
        check_access(wizard, 'write')
        if not wizard.id:
            raise UserError('Save the request before submitting it.')
        key = 'wizard:%s:%s' % (wizard._name, wizard.id)
        self._reserve_request(key, 'Check this request in Telnyx before opening a new wizard.')

    @api.model
    def _reserve_request(self, key, warning, retry=None, profile=None):
        try:
            with self.env.registry.cursor() as cr:
                dispatch = api.Environment(cr, SUPERUSER_ID, {})[self._name]
                if retry:
                    if retry._retry_exclusions() == 'check':
                        dispatch._check_exclusions(retry.to_number, {})
                    if dispatch.env['connect.telnyx.sms.consent']._send_blocked(retry.to_number, profile):
                        raise UserError('The recipient opted out of SMS.')
                if dispatch.search_count([('sms_uuid', '=', key)], limit=1):
                    raise UserError(warning)
                dispatch.create({'sms_uuid': key})
        except UniqueViolation:
            raise UserError(warning) from None

    @api.model
    def _check_exclusions(self, recipient, route):
        if route.get('use_exclusion_list', True) and self.env['phone.blacklist'].search_count(
                [('number', '=', recipient)], limit=1):
            raise UserError('The recipient has blocked SMS in Odoo.')
        lists = route.get('lists')
        if lists and route.get('model') == 'mailing.contact':
            # Match SMS Marketing: one remaining subscribed list suffices.
            if not self.env['mailing.subscription'].search_count([
                    ('contact_id', '=', route['id']), ('list_id', 'in', lists), ('opt_out', '=', False)], limit=1):
                raise UserError('The recipient is no longer subscribed to the mailing.')

    @api.model
    def _reserve(self, recipient, profile):
        if self.env.context.get('telnyx_batch') is not MASS_SMS:
            retry = self.env.context.get('telnyx_retry')
            if isinstance(retry, models.BaseModel):
                retry.ensure_one()
                self._reserve_request('retry:%s' % retry.id, REPLAY, retry, profile)
                return None
            self._reserve_wizard(self.env.context.get('telnyx_single'))
            return None
        uuid = self.env.context['telnyx_sms_uuid']
        # Retrying the whole composer action or a failed marketing campaign
        # recreates sms.sms with a new UUID. Keep a stable per-recipient key.
        mailing = self.env.context.get('telnyx_mailing')
        composer = self.env.context.get('telnyx_composer')
        scope = ('mailing', mailing) if mailing else ('composer', composer)
        key = False
        if mailing or composer:
            key = tools.hmac(self.sudo().env, 'connect.telnyx.sms.dispatch', (scope, recipient))
        domain = [('sms_uuid', '=', uuid)]
        if key:
            domain = ['|', ('intent_key', '=', key)] + domain
        # The native batch shares one snapshot. See newly committed STOPs and
        # commit the guard independently before making the billable request.
        try:
            with self.env.registry.cursor() as cr:
                env = api.Environment(cr, SUPERUSER_ID, {})
                env[self._name]._check_exclusions(recipient, self.env.context['telnyx_exclusions'])
                if env['connect.telnyx.sms.consent']._send_blocked(recipient, profile):
                    raise UserError('The recipient opted out of SMS.')
                if not uuid or env[self._name].search_count(domain, limit=1):
                    raise UserError(REPLAY)
                env[self._name].create({'sms_uuid': uuid, 'intent_key': key, 'mailing_ref': mailing})
        except UniqueViolation:
            raise UserError(REPLAY) from None
        return uuid

    @api.autovacuum
    def _gc_dispatch(self):
        # No foreign key because an immediate send may still be uncommitted.
        active = self.env['sms.sms']._search([('uuid', '!=', False)]).subselect('uuid')
        # Retry is tied to the original ledger entry, not a queue UUID.
        originals = self.env['connect.message'].with_context(active_test=False)._search([])
        domain = [('create_date', '<', fields.Datetime.now() - timedelta(days=1)),
                  ('sms_uuid', 'not in', active),
                  ('sms_uuid', 'not in', originals.subselect("'retry:' || id"))]
        if 'mailing.mailing' in self.env:
            mailings = self.env['mailing.mailing'].with_context(active_test=False)._search([])
            domain += ['|', ('mailing_ref', '=', False), ('mailing_ref', 'not in', mailings)]
        self.search(domain, limit=5000).unlink()


class TelnyxSmsApi(SmsApiBase):
    def __init__(self, rows):
        super().__init__(rows.env)
        self.rows = {row.uuid: row for row in rows}

    def _send_sms_batch(self, messages, delivery_reports_url=False):
        results = []
        for message in messages:
            for target in message['numbers']:
                row = self.rows[target['uuid']]
                try:
                    with self.env.cr.savepoint():
                        status = row._send_telnyx_batch_item()
                except UserError:
                    results.append({'uuid': row.uuid, 'state': 'server_error'})
                except TransactionRollbackError:
                    raise
                except Exception as error:
                    # Odoo marks the entire batch as failed if one recipient raises here.
                    # Error text can include the recipient or message.
                    _logger.error('Cannot send queued Telnyx SMS %s: %s', row.id, type(error).__name__)
                    results.append({'uuid': row.uuid, 'state': 'server_error'})
                else:
                    results.append({'uuid': row.uuid, 'state': 'delivered' if status == 'delivered' else 'success'})
        return results


class SmsSms(models.Model):
    _inherit = 'sms.sms'

    telnyx_route = fields.Json(copy=False, readonly=True, groups='base.group_no_one')

    def copy_data(self, default=None):
        check_access(self, 'read')
        if any(row.telnyx_route for row in self.sudo()):
            raise UserError('Queued Telnyx messages cannot be duplicated. Start a new message instead.')
        return super().copy_data(default=default)

    def write(self, vals):
        if 'number' in vals:
            check_access(self, 'write')
            if any(row.telnyx_route and row.number != vals['number'] for row in self.sudo()):
                raise UserError('Start a new message to change the recipient of a queued Telnyx SMS.')
        return super().write(vals)

    def _split_by_api(self):
        batch = self.filtered(lambda sms: sms.sudo().telnyx_route)
        if batch:
            yield TelnyxSmsApi(batch), batch
        if self - batch:
            yield from super(SmsSms, self - batch)._split_by_api()

    def _send_telnyx_batch_item(self):
        self.ensure_one()
        route = self.sudo().telnyx_route
        if route.get('excluded'):
            raise UserError('This recipient was excluded from the mailing.')
        user = self.create_uid
        if user.id == SUPERUSER_ID and route.get('mailing') and route.get('sender_user'):
            user = self.env['res.users'].sudo().browse(route['sender_user']).exists()
        if not user:
            raise UserError('The original sender is unavailable.')
        if not user.active or route['company'] not in user.sudo().company_ids.ids:
            raise UserError('The original sender is unavailable.')
        # The cron runs as an administrator. Restore the composer account,
        # check its current route and honor STOP received while queued.
        env = self.with_user(user).with_context(
            {}, allowed_company_ids=[route['company']], telnyx_batch=MASS_SMS,
            telnyx_composer=route.get('composer'), telnyx_mailing=route.get('mailing') or (
                self.sudo().mailing_id.id if 'mailing_id' in self._fields else False),
            telnyx_sms_uuid=self.uuid, telnyx_tracker_id=self.sudo().sms_tracker_id.id).env
        check_access(env['connect.message'], 'create')
        if mailing := env.context['telnyx_mailing']:
            if 'mailing.mailing' not in env or not env['mailing.mailing'].browse(mailing).exists():
                raise UserError('The original SMS campaign is no longer available.')
            check_access(env['mailing.mailing'].browse(mailing), 'read')
        # Include legacy queued campaigns created before we stored list IDs.
        if 'lists' not in route and 'mailing_id' in self._fields and self.sudo().mailing_id:
            route = dict(route, lists=self.sudo().mailing_id.contact_list_ids.ids)
        self.env['connect.telnyx.sms.dispatch'].sudo()._check_exclusions(self.number, route)
        env = env['connect.message'].with_context(telnyx_exclusions=route).env
        profile = env['connect.telnyx.sms.profile']._current()
        if (env['connect.settings']._get_message_provider() != 'telnyx'
                or profile._private() or profile._sid() != route['profile']
                or (route['default_sender'] and
                    route['default_sender'] != env['connect.message']._telnyx_default_sms_sender())
                or (route['sender'] and route['sender'] not in dict(env['sms.composer']._list_all_numbers()))):
            raise UserError('Review the Telnyx sender before resending.')
        return env['connect.message'].send(
            self.number, self.body, route['id'], route['model'],
            None if route['pool'] else route['sender'] or route['default_sender'], telnyx_pool=route['pool'])
