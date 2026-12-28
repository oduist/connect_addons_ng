# -*- coding: utf-8 -*-
import json
import logging
import re

from odoo import fields, models, api
from odoo.exceptions import ValidationError

logger = logging.getLogger(__name__)


class BirdMessageTemplate(models.Model):
    """Message templates synced read-only from the Bird platform.

    The platform is template-first: WhatsApp accepts ONLY template sends
    and free-form SMS is not generally available yet, so templates are
    the primary way to send. Two products are synced:

    - SMS templates (GET /v1/sms/templates): ``smt_`` ids, named typed
      variables ({{ code }}, {{ date_time }}, ...);
    - WhatsApp templates (GET /v1/whatsapp/templates): one record per
      sendable language, identified by slug + language. ``name`` holds
      the slug, which is what a send refers to.

    The lists carry no text or variables. Those are read from the live
    version of each template.
    """
    _name = 'connect.bird.message_template'
    _description = 'Bird Message Template'
    _rec_name = 'name'
    _order = 'product, name, locale'

    sid = fields.Char('Template ID', index=True, readonly=True)
    product = fields.Selection([
        ('sms', 'SMS'),
        ('whatsapp', 'WhatsApp'),
    ], required=True, readonly=True, index=True)
    name = fields.Char(required=True, readonly=True)
    locale = fields.Char('Language', readonly=True)
    status = fields.Char(readonly=True)
    category = fields.Char(readonly=True)
    scope = fields.Char(readonly=True)
    variables = fields.Text(
        readonly=True,
        help='JSON list of template variable descriptors: '
             '[{"key", "type", "required", "constraint"}].')
    body_preview = fields.Text(readonly=True)

    def name_get(self):
        return [(row.id, row.display_name) for row in self]

    @api.depends('name', 'locale')
    def _compute_display_name(self):
        for rec in self:
            rec.display_name = ('{} ({})'.format(rec.name, rec.locale)
                                if rec.locale else rec.name)

    def get_variable_keys(self):
        self.ensure_one()
        try:
            keys = []
            for item in json.loads(self.variables or '[]'):
                if isinstance(item, dict) and item.get('key'):
                    keys.append(str(item['key']))
                elif isinstance(item, str):
                    keys.append(item)
            return keys
        except ValueError:
            return []

    def _get_missing_variables(self, params):
        """Keys of the required variables that have no value in params."""
        self.ensure_one()
        try:
            items = json.loads(self.variables or '[]')
        except ValueError:
            return []
        # Bird fills the system variables itself.
        optional = {str(item.get('key')) for item in items
                    if isinstance(item, dict)
                    and (item.get('required') is False or item.get('system'))}
        return [key for key in self.get_variable_keys()
                if key not in optional and params.get(key) in (None, '')]

    @api.model
    def _with_remote_content(self, item, product):
        """Yield the list item with its text and variables, one per record."""
        version_id = item.get('live_version_id')
        version = {}
        if version_id and not item.get('body') and not item.get('components'):
            version = self.env['connect.settings']._bird_request(
                'GET', '/{}/templates/{}/versions/{}'.format(
                    product, item['id'], version_id)) or {}
        contents = version.get('languages') or {}
        if product == 'sms':
            # The default language of the list item belongs to the draft.
            language = version.get('default_language') or item.get('default_language')
            if contents and language not in contents:
                language = next(iter(contents))
            content = contents.get(language) or {}
            yield dict(item, default_language=language,
                       body=item.get('body') or content.get('text'),
                       variables=item.get('variables') or version.get('variables'))
        elif item.get('language') or 'available_languages' not in item:
            yield item
        else:
            states = item.get('languages') or {}
            for language in item['available_languages'] or []:
                yield dict(
                    item, language=language,
                    status=(states.get(language) or {}).get('status') or item.get('status'),
                    components=(contents.get(language) or {}).get('components'),
                    variables=self._get_language_variables(
                        version.get('variables'), contents, language))

    @api.model
    def _get_language_variables(self, variables, contents, language):
        """Drop the variables that only other languages use.

        A WhatsApp version lists the variables of all its languages together.
        A value without a placeholder, such as a header file, is kept.
        """
        def uses(content, key):
            # Parameter bindings can also read a variable in a {% %} tag.
            return re.search(
                r'{[{%][^{}]*\b' + re.escape(key) + r'\b[^{}]*[}%]}', json.dumps(content))

        return [item for item in variables or []
                if uses(contents.get(language), str(item.get('key')))
                or not any(uses(content, str(item.get('key')))
                           for content in contents.values())]

    @api.model
    def _map_remote_sms_template(self, item):
        """GET /v1/sms/templates item -> field values."""
        languages = item.get('available_languages') or []
        return {
            'sid': item.get('id'),
            'product': 'sms',
            'name': item.get('name') or item.get('id'),
            'locale': item.get('default_language') or (languages[0] if languages else ''),
            'status': item.get('status'),
            'category': item.get('category'),
            'scope': item.get('scope'),
            'variables': json.dumps(item.get('variables') or []),
            'body_preview': item.get('body') or '',
        }

    @api.model
    def _map_remote_whatsapp_template(self, item):
        """GET /v1/whatsapp/templates item -> field values.

        Slug + language identify the record. Without variable descriptors
        they are derived from the positional {{1}} placeholders of the body.
        """
        name = item.get('slug') or item.get('name')
        language = item.get('language') or 'en'
        body_text = ''
        for component in item.get('components') or []:
            if component.get('type') == 'body':
                body_text = component.get('text') or ''
                break
        placeholders = sorted(
            {int(n) for n in re.findall(r'{{\s*(\d+)\s*}}', body_text)})
        variables = item.get('variables') or [
            {'key': str(n), 'type': 'text', 'required': True}
            for n in placeholders
        ]
        return {
            'sid': 'wa:{}:{}'.format(name, language),
            'product': 'whatsapp',
            'name': name,
            'locale': language,
            'status': item.get('status'),
            'category': item.get('category'),
            'scope': item.get('scope'),
            'variables': json.dumps(variables),
            'body_preview': body_text,
        }

    @api.model
    def sync(self):
        """Upsert templates of both products, drop vanished ones.
        Tolerates missing scopes on the access key (logged, no failure).
        """
        settings = self.env['connect.settings']
        settings._check_bird_admin()
        complete = True
        sources = [
            ('/sms/templates', self._map_remote_sms_template, 'sms'),
            ('/whatsapp/templates', self._map_remote_whatsapp_template,
             'whatsapp'),
        ]
        for path, mapper, product in sources:
            try:
                rows = [mapper(content) for item in settings._bird_paginate(path)
                        for content in self._with_remote_content(item, product)]
            except ValidationError as exc:
                logger.warning('Bird %s template sync failed: %s', product, exc)
                complete = False
                continue
            if any(not row['sid'] or not row['name'] for row in rows):
                logger.warning('Invalid Bird %s template, preserving templates.', product)
                complete = False
                continue
            remote_sids = []
            for values in rows:
                remote_sids.append(values['sid'])
                template = self.search([('sid', '=', values['sid'])], limit=1)
                if template:
                    template.write(values)
                else:
                    self.create(values)
            stale = self.search([
                ('product', '=', product),
                ('sid', 'not in', remote_sids),
            ])
            stale.unlink()
        return complete
