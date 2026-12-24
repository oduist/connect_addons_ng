"""Use Odoo's SMS queue, template rendering, duplicate filtering and dispatch lifecycle."""
from odoo import fields, models
from odoo.exceptions import UserError
from odoo.addons.sms.tools.sms_api import SmsApiBase

from .message import MASS_SMS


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
        user = self.create_uid
        if not user.active or route['company'] not in user.sudo().company_ids.ids:
            raise UserError('The original sender is unavailable.')
        # The cron runs as an administrator. Restore the composer account,
        # check its current route and honor STOP received while queued.
        env = self.with_user(user).with_context(
            {}, allowed_company_ids=[route['company']], telnyx_batch=MASS_SMS,
            telnyx_tracker_id=self.sudo().sms_tracker_id.id).env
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
