from . import models


def pre_init_hook(cr):
    from odoo.addons.connect.upgrade_bridges import adopt
    adopt(cr, 'connect_calendar_telnyx', 'connect_telnyx_calendar')


def post_init_hook(cr, registry=None):
    from odoo import api, SUPERUSER_ID
    env = cr if isinstance(cr, api.Environment) else api.Environment(cr, SUPERUSER_ID, {})
    # Initial XML import overwrites noupdate records, even with an adopted ID.
    if not env.ref('connect_telnyx_calendar.cron_telnyx_booking_sms', raise_if_not_found=False):
        from odoo.tools.convert import convert_file
        convert_file(env.cr, 'connect_telnyx_calendar', 'data/ir_cron.xml', {}, mode='init')
