# -*- coding: utf-8 -*-
import logging

from odoo import fields, models, api
from odoo.exceptions import ValidationError

logger = logging.getLogger(__name__)

# WhatsApp numbers that are not set up yet or cannot send any more.
WHATSAPP_UNUSABLE_STATUSES = (
    'preparing', 'awaiting_signup', 'failed', 'deleted', 'migrated')


class BirdNumber(models.Model):
    """Registry of Bird numbers / sender identities: every message send
    and call originate carries a ``from`` out of this registry. Synced
    read-only from GET /v1/numbers and GET /v1/whatsapp/numbers.
    """
    _name = 'connect.bird.number'
    _description = 'Bird Number'
    _order = 'number'

    sid = fields.Char('Number ID', index=True, readonly=True)
    number = fields.Char(
        'Number', required=True, index=True, readonly=True,
        help='E.164 number, alphanumeric sender ID or short code.')
    name = fields.Char(readonly=True)
    status = fields.Char(readonly=True)
    capabilities = fields.Char(
        readonly=True, help='Comma-separated: sms, whatsapp, voice, mms.')
    is_default = fields.Boolean(
        'Default',
        help='Default sender for outgoing messages and calls.')

    @api.model
    def _name_search(self, name='', args=None, operator='ilike', limit=100,
                     name_get_uid=None):
        # Odoo 15 has no _rec_names_search.
        domain = list(args or [])
        if name:
            negative = operator.startswith('not') or operator == '!='
            domain += ['&' if negative else '|',
                       ('name', operator, name), ('number', operator, name)]
        return self._search(domain, limit=limit, access_rights_uid=name_get_uid)

    def name_get(self):
        names = []
        for rec in self:
            if rec.name and rec.name != rec.number:
                label = '{} ({})'.format(rec.name, rec.number)
            else:
                label = rec.number
            names.append((rec.id, label))
        return names

    def has_capability(self, capability):
        self.ensure_one()
        if not self.capabilities:
            # Capabilities unknown (e.g. sparse API payload): do not block.
            return True
        return capability in [
            c.strip() for c in self.capabilities.split(',')]

    @api.model
    def get_default_number(self, capability=None):
        """Default number with the capability, else the first active one."""
        candidates = self.search([], order='is_default desc, id')
        for number in candidates:
            if number.status and number.status not in ('active', 'enabled'):
                continue
            if capability and not number.has_capability(capability):
                continue
            return number
        raise ValidationError(
            'No active Bird number{}. Run Sync in Bird Settings first!'.format(
                ' with {} capability'.format(capability) if capability else ''))

    @api.model
    def _map_remote_number(self, item):
        """GET /v1/numbers item -> field values. The exact payload shape
        is confirmed against the live platform; all assumptions live here.
        """
        capabilities = item.get('capabilities') or item.get('features') or []
        if isinstance(capabilities, str):
            capabilities = [capabilities]
        return {
            'sid': item.get('id'),
            'number': (item.get('number') or item.get('phone_number')
                       or item.get('identifier')),
            'name': item.get('name') or item.get('label'),
            'status': item.get('status'),
            'capabilities': ', '.join(
                str(c).lower() for c in capabilities),
        }

    @api.model
    def _add_whatsapp_numbers(self, rows, items):
        """Add the WhatsApp senders, which /v1/numbers does not mark.

        A WhatsApp number can be connected without being rented from Bird.
        """
        by_number = {row['number']: row for row in rows}
        for item in items:
            number = item.get('phone_number')
            # Bird selects its own senders and refuses them in a request.
            if (not number or item.get('scope') == 'system'
                    or item.get('status') in WHATSAPP_UNUSABLE_STATUSES):
                continue
            row = by_number.get(number)
            if not row:
                row = {
                    'sid': item.get('number_id') or item.get('id'),
                    'number': number,
                    'name': item.get('name'),
                    'status': 'active',
                    'capabilities': 'whatsapp',
                }
                by_number[number] = row
                rows.append(row)
            elif row['capabilities'] and 'whatsapp' not in row['capabilities']:
                row['capabilities'] += ', whatsapp'

    @api.model
    def sync(self):
        """Upsert numbers from the Bird API, drop vanished ones."""
        settings = self.env['connect.settings']
        settings._check_bird_admin()
        # A partial response is not evidence that the remaining numbers vanished.
        try:
            rows = [self._map_remote_number(item)
                    for item in settings._bird_paginate('/numbers')]
        except ValidationError as exc:
            logger.warning('Bird numbers sync failed: %s', exc)
            return False
        complete = True
        try:
            self._add_whatsapp_numbers(
                rows, settings._bird_paginate('/whatsapp/numbers'))
        except ValidationError as exc:
            # Keep the known WhatsApp senders until they can be listed.
            logger.warning('Bird WhatsApp numbers sync failed: %s', exc)
            complete = False
        if not rows:
            return complete
        if any(not row['number'] for row in rows):
            logger.warning('Bird number missing an identifier, preserving the registry.')
            return False
        seen_numbers = []
        for values in rows:
            seen_numbers.append(values['number'])
            record = self.search([('number', '=', values['number'])], limit=1)
            if record:
                if (not complete and record.capabilities and values['capabilities']
                        and record.has_capability('whatsapp')
                        and 'whatsapp' not in values['capabilities']):
                    values['capabilities'] += ', whatsapp'
                record.write(values)
            else:
                self.create(values)
        if not complete:
            return False
        stale = self.search([('number', 'not in', seen_numbers)])
        # Message routing requires its number, so such a number cannot be
        # deleted. Keep it, but stop offering it as a sender.
        routed = self.env['connect.bird.message_configuration'].search(
            [('number', 'in', stale.ids)]).number
        if routed:
            routed.write({'status': 'removed', 'is_default': False})
            stale -= routed
            settings.connect_notify(
                'Bird numbers gone remotely but still used in Message '
                'Configuration: {}'.format(', '.join(routed.mapped('number'))),
                title='Bird Sync', sticky=True, warning=True)
        if stale:
            names = ', '.join(stale.mapped('number'))
            stale.unlink()
            settings.connect_notify(
                'Bird numbers removed (gone remotely): {}'.format(names),
                title='Bird Sync', sticky=True, warning=True)
        return True
