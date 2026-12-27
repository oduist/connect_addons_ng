# Connect Hindsight — base module. Odoo is the event emitter into
# connect.memory.outbox; an external service drives the memory engine and
# writes answers back into connect.memory.inbox.


from . import models
from . import controllers


def pre_init_hook(cr):
    from odoo.addons.connect.upgrade_bridges import adopt
    adopt(cr, 'connect_memory', 'connect_hindsight')
