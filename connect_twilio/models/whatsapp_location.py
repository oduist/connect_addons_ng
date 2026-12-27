"""WhatsApp session locations. Keep the point out of chatter and generic exports."""

from odoo.addons.connect import compat
import re
from decimal import Decimal

from odoo import api, fields, models
from odoo.exceptions import ValidationError

from .twilio_api import verified_callbacks

ADMIN = 'connect.group_admin'
MARKER = 'WhatsApp location'


def coordinate(value, limit):
    text = value.strip() if isinstance(value, str) else ''
    if not re.fullmatch(r'[+-]?[0-9]{1,3}(?:\.[0-9]{1,14})?', text) or abs(Decimal(text)) > limit:
        raise ValidationError('Use decimal degrees with latitude from -90 to 90 and longitude from -180 to 180.')
    # Canonical decimal notation, including the valid point (0, 0).
    return format(Decimal(text).normalize(), 'f') if Decimal(text) else '0'


def place_text(value, *, required=False):
    if not value and not required:
        return ''
    if not isinstance(value, str) or not value.strip() or len(value) > 512 or re.search(r'[\x00-\x1f\x7f|]', value):
        raise ValidationError('Enter a single line of up to 512 characters without a vertical bar.')
    return value.strip()


def outbound_location(env, company, name, location):
    verified_callbacks(env)
    if company != env.company or not env['connect.settings'].sudo().get_param('twilio_wa_locations'):
        raise ValidationError('Enable WhatsApp locations for the active document company first.')
    if not isinstance(location, dict) or set(location) - {'latitude', 'longitude', 'label'}:
        raise ValidationError('Enter the latitude and longitude of the place to share.')
    data = {
        'name': place_text(name, required=True),
        'latitude': coordinate(location.get('latitude'), 90),
        'longitude': coordinate(location.get('longitude'), 180),
        'label': place_text(location.get('label')),
    }
    action = 'geo:%s,%s' % (data['latitude'], data['longitude'])
    if data['label']:
        action += '|' + data['label']
    return data, [action]


def inbound_text(value):
    # A provider address can span several lines. Unusable optional labels
    # must not suppress a valid location or propagate control characters.
    if not isinstance(value, str) or len(value) > 1024:
        return ''
    return ' '.join(re.sub(r'[\x00-\x1f\x7f]', ' ', value).split())[:512]


def inbound_location(env, values, params, trusted):
    if 'Latitude' not in params and 'Longitude' not in params:
        return
    # Never use the body as a fallback for an untrusted place or share it
    # with followers of a related record.
    values.update(body=MARKER, twilio_has_location=True)
    if not trusted or values.get('twilio_unmatched'):
        return
    company = env['res.company'].browse(values['twilio_company_id'])
    if not env['connect.settings'].sudo().with_company(company).get_param('twilio_wa_locations'):
        return
    try:
        values['twilio_location_data'] = {
            'latitude': coordinate(params.get('Latitude'), 90),
            'longitude': coordinate(params.get('Longitude'), 180),
            'name': inbound_text(params.get('Label') or params.get('Body')),
            'label': inbound_text(params.get('Address')),
        }
    except ValidationError:
        # Keep the received message, without a partial or malformed point.
        return


class LocationSettings(models.Model):
    _inherit = 'connect.settings'

    twilio_wa_locations = fields.Boolean(
        'WhatsApp location sharing', company_dependent=True, groups=ADMIN,
        help='Store verified incoming locations and let operators share places in active WhatsApp conversations. '
             'Only enable this for companies that may retain precise coordinates.')


class LocationMessage(models.Model):
    _inherit = 'connect.message'

    twilio_has_location = fields.Boolean('WhatsApp location', readonly=True, copy=False)
    twilio_location_data = compat.Json('Private location details', groups=ADMIN, readonly=True, copy=False)
    twilio_place_name = fields.Char('Place', compute='_compute_twilio_location', compute_sudo=False)
    twilio_coordinates = fields.Char('Latitude, longitude', compute='_compute_twilio_location', compute_sudo=False)
    twilio_place_label = fields.Char('Address or label', compute='_compute_twilio_location', compute_sudo=False)

    @api.depends_context('uid', 'company')
    @api.depends('account_sid', 'res_model', 'res_id', 'twilio_company_id', 'twilio_unmatched',
                 'twilio_has_location', 'twilio_location_data')
    def _compute_twilio_location(self):
        for msg in self:
            data = {}
            if msg.id and msg.twilio_has_location and msg._twilio_can_read_files():
                data = msg.sudo().twilio_location_data or {}
            msg.twilio_place_name = data.get('name') or False
            msg.twilio_place_label = data.get('label') or False
            msg.twilio_coordinates = '%s, %s' % (data['latitude'], data['longitude']) if data else False
