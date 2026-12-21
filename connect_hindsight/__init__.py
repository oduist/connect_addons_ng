# Connect Hindsight — base module. Odoo is the event emitter into
# connect.hindsight.outbox; an external service drives the memory engine and
# writes answers back into connect.hindsight.inbox.


from . import models
from . import controllers
