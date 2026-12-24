"""Use Odoo's SMS queue, template rendering, duplicate filtering and dispatch lifecycle."""
from datetime import timedelta

from psycopg2.errors import UniqueViolation

from odoo import SUPERUSER_ID, api, fields, models, release
from odoo.exceptions import UserError
from odoo.addons.sms.tools.sms_api import SmsApiBase

from .message import MASS_SMS


if release.version_info[0] >= 19:
    from odoo.models import Constraint


REPLAY = 'Check this SMS in Telnyx before composing a new one.'


class SmsDispatch(models.Model):
    """Only the queue worker may reserve an outbound request."""
    _name = 'connect.telnyx.sms.dispatch'
    _description = 'Telnyx SMS dispatch reservation'
    _rec_name = 'sms_uuid'

    sms_uuid = fields.Char(required=True)

    if release.version_info[0] >= 19:
        _dispatch_unique = Constraint('UNIQUE(sms_uuid)', REPLAY)
    else:
        _sql_constraints = [('dispatch_unique', 'UNIQUE(sms_uuid)', REPLAY)]

    @api.model
    def _reserve(self, recipient, profile):
        if self.env.context.get('telnyx_batch') is not MASS_SMS:
            return None
        uuid = self.env.context['telnyx_sms_uuid']
        # The native batch shares one snapshot. See newly committed STOPs and
        # commit the guard independently before making the billable request.
        try:
            with self.env.registry.cursor() as cr:
                env = api.Environment(cr, SUPERUSER_ID, {})
                if env['connect.telnyx.sms.consent']._send_blocked(recipient, profile):
                    raise UserError('The recipient opted out of SMS.')
                if not uuid or env[self._name].search_count([('sms_uuid', '=', uuid)], limit=1):
                    raise UserError(REPLAY)
                env[self._name].create({'sms_uuid': uuid})
        except UniqueViolation:
            raise UserError(REPLAY) from None
        return uuid

    @api.autovacuum
    def _gc_dispatch(self):
        # No foreign key because an immediate send may still be uncommitted.
        active = self.env['sms.sms']._search([('uuid', '!=', False)]).select('uuid')
        self.search([('create_date', '<', fields.Datetime.now() - timedelta(days=1)),
                     ('sms_uuid', 'not in', active)], limit=5000).unlink()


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
                else:
                    results.append({'uuid': row.uuid, 'state': 'delivered' if status == 'delivered' else 'success'})
        return results


class SmsSms(models.Model):
    _inherit = 'sms.sms'

    telnyx_route = fields.Json(copy=False, readonly=True, groups='base.group_no_one')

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
        if not user.active or route['company'] not in user.sudo().company_ids.ids:
            raise UserError('The original sender is unavailable.')
        # The cron runs as an administrator. Restore the composer account,
        # check its current route and honor STOP received while queued.
        env = self.with_user(user).with_context(
            {}, allowed_company_ids=[route['company']], telnyx_batch=MASS_SMS,
            telnyx_sms_uuid=self.uuid, telnyx_tracker_id=self.sudo().sms_tracker_id.id).env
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
