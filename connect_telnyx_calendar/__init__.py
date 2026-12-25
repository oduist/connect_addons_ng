from . import models


def pre_init_hook(cr):
    from odoo.addons.connect.upgrade_bridges import adopt
    adopt(cr, 'connect_calendar_telnyx', 'connect_telnyx_calendar')


def post_init_hook(cr, registry):
    from odoo.addons.connect.hooks import install_environment
    env = install_environment(cr, registry)
    # Initial XML import overwrites noupdate records, even with an adopted ID.
    if not env.ref('connect_telnyx_calendar.cron_telnyx_booking_sms', raise_if_not_found=False):
        from odoo.tools.convert import convert_file
        convert_file(env.cr, 'connect_telnyx_calendar', 'data/ir_cron.xml', {}, mode='init')
