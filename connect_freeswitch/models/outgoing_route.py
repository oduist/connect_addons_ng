import logging
import re
from odoo import api, fields, models
from odoo.exceptions import ValidationError

from .call import clean_dialstring_name
from .exten import plain_number

logger = logging.getLogger(__name__)


class FreeSwitchOutgoingRoute(models.Model):
    _name = 'connect.freeswitch.outgoing_route'
    _description = 'Outgoing Route'
    _order = 'priority, id'

    name = fields.Char(required=True)
    pattern = fields.Char(required=True, help='Regex pattern for destination number (e.g. ^\\+\\d{7,}$)')
    gateway = fields.Many2one('connect.freeswitch.gateway', required=True, ondelete='restrict')
    priority = fields.Integer(default=10)
    strip = fields.Integer(default=0, help='Number of digits to strip from the beginning')
    prefix = fields.Char(help='Prefix to add after stripping')
    active = fields.Boolean(default=True)

    @api.constrains('pattern')
    def _check_pattern(self):
        for route in self:
            try:
                re.compile(route.pattern)
            except re.error as exc:
                raise ValidationError("Invalid outgoing route pattern: %s" % exc) from exc

    @api.model
    def _matching_route(self, destination):
        routes = self.sudo().search([('active', '=', True), ('gateway.active', '=', True)])
        for route in routes:
            try:
                if re.match(route.pattern, destination):
                    return route
            except re.error:
                # A legacy invalid expression must not block later routes.
                logger.warning("Skipping invalid FreeSWITCH route %s", route.id)
        return self.browse()

    @classmethod
    def _build_bridge_data(cls, gateway_name, destination, strip=0, prefix=''):
        """Build bridge string with strip/prefix applied."""
        number = destination
        if strip > 0:
            number = destination[strip:]
        if prefix:
            number = prefix + number
        return 'sofia/gateway/{}/{}'.format(gateway_name, number)

    @api.private
    def generate_dialplan(self, params):
        """Generate outgoing route dialplan for matching routes. Returns XML string or empty string."""
        destination = params.get('Hunt-Destination-Number') or params.get(
            'Caller-Destination-Number', '')
        route = self._matching_route(destination)
        if not route:
            return ''
        if clean_dialstring_name(destination) != destination:
            # A pattern without a final $ also matches a trailing ${...} or a
            # second bridge target, which FreeSWITCH would execute (ADR-140).
            logger.warning("Refusing outgoing destination with dialstring metacharacters")
            return ''

        # Resolve the calling user's configured outgoing CallerID so the
        # called party sees the right number on PSTN. The directory entry
        # sets effective_caller_id_* to the extension; we override it here
        # only for the outbound leg so internal calls still show the
        # extension.
        #
        # We deliberately push only the NUMBER outwards. The display name is
        # always blanked on the trunk leg (see the template) so the outside
        # world never learns the internal caller's name. See ADR-139.
        #
        # Number resolution order: the user's own outgoing_callerid, else the
        # system-wide default DID (is_default), else nothing — in which case
        # the directory's extension stands (ADR-027, issue #96).
        cid_num = ''
        callerid = self.env['connect.freeswitch.outgoing_callerid']
        user = self.env['connect.user']
        connect_user_id = params.get('variable_odoo_connect_user_id')
        if connect_user_id:
            try:
                user = self.env['connect.user'].sudo().browse(int(connect_user_id))
            except ValueError:
                pass
            user = user.exists()
            if user.freeswitch_outgoing_callerid:
                callerid = user.freeswitch_outgoing_callerid
        if not callerid:
            callerid = self.env['connect.freeswitch.outgoing_callerid'].sudo().search(
                [('is_default', '=', True)], limit=1)
        if callerid:
            cid_num = callerid.number or ''
        elif (user and user.webrtc_enabled
                and not plain_number(user.freeswitch_exten_number)
                and not params.get('variable_odoo_endpoint_id')):
            # The directory gives a web phone without a plain extension number
            # the user's name instead, which must not reach the trunk (ADR-139).
            cid_num = 'anonymous'

        # An empty effective name falls back to the one the phone sent, so name
        # the FreeSWITCH value that sends no display name at all.
        bridge_data = '[origination_caller_id_name=_undef_]' + self._build_bridge_data(
            route.gateway.name, destination,
            strip=route.strip, prefix=route.prefix or '')

        return self.env['connect.freeswitch.template'].render('dialplan_outgoing_route', {
            'route_id': route.id,
            'pattern': route.pattern,
            'bridge_data': bridge_data,
            'cid_num': cid_num,
        })
