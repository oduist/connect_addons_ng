"""Combine button conditions of several providers on Odoo 15."""
from ast import literal_eval

from odoo import models
from odoo.osv.expression import OR

HIDE = 'twilio_hide_'


class View(models.Model):
    _inherit = 'ir.ui.view'

    # An inheriting view can only replace the whole attrs value, which would
    # drop the condition of another provider. The web client also ignores
    # containers in a form header. Twilio views therefore set a separate
    # twilio_hide_* domain, and it is added to the existing condition here.
    def postprocess_and_fields(self, node, model=None):
        for element in node.xpath("//*[@*[starts-with(name(), '%s')]]" % HIDE):
            names = sorted(name for name in element.attrib if name.startswith(HIDE))
            domains = [literal_eval(element.attrib.pop(name).strip()) for name in names]
            attrs = literal_eval((element.get('attrs') or '{}').strip())
            current = attrs.get('invisible')
            if current is True:
                continue
            attrs['invisible'] = OR(([current] if current else []) + domains)
            element.set('attrs', repr(attrs))
        return super().postprocess_and_fields(node, model)
