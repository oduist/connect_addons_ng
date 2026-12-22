from . import models


def pre_init_hook(env):
    from odoo.addons.connect.upgrade_bridges import adopt
    adopt(env.cr, 'connect_calendar_telnyx', 'connect_telnyx_calendar')


def post_init_hook(env):
    # Initial XML import overwrites noupdate records, even with an adopted ID.
    if not env.ref('connect_telnyx_calendar.cron_telnyx_booking_sms', raise_if_not_found=False):
        from odoo.tools.convert import convert_file
        convert_file(env, 'connect_telnyx_calendar', 'data/ir_cron.xml', {}, mode='init')
