"""Review a complete, read-only account snapshot before any local catalog write."""

import json
import time
from collections import defaultdict
from datetime import timedelta

from odoo import api, fields, models
from odoo.exceptions import AccessError, UserError, ValidationError

from .message_content_template import CONTENT_TYPES, approval_values, utc
from .twilio_api import account_sid, messaging_client, read_pages, reload_form, require_admin, revision, valid_sid
from .whatsapp import is_phone

ADMIN = 'connect.group_admin'
SCOPES = [('all', 'All supported catalogs'), ('numbers', 'Numbers and their caller IDs'),
          ('callerids', 'Verified caller IDs'), ('senders', 'WhatsApp senders'), ('content', 'Content templates')]
REVIEW_LIFETIME = timedelta(minutes=15)
NUMBER = 'connect.twilio.number'
CALLER = 'connect.twilio.outgoing_callerid'
SENDER = 'connect.whatsapp_sender'
TEMPLATE = 'connect.message_content_template'


def check_review(settings, prefix):
    require_admin(settings)
    settings.ensure_one()
    # Serialize confirmation before contacting Twilio. A second request
    # either retries on a new snapshot or sees the already-consumed review.
    settings.env.cr.execute('SELECT id FROM connect_settings WHERE id = %s FOR UPDATE', (settings.id,))
    checked = settings[prefix + '_checked']
    displayed = settings.env.context.get('twilio_review_revision')
    if (not displayed or displayed != settings[prefix + '_revision']
            or not checked or checked + REVIEW_LIFETIME < fields.Datetime.now()
            or settings[prefix + '_reviewer'] != settings.env.user or not settings[prefix + '_revision']):
        raise UserError('Preview these changes again using your account. Reviews expire after 15 minutes.')


def review_values(settings, prefix, digest, text):
    return {
        prefix + '_revision': digest,
        prefix + '_preview': text,
        prefix + '_checked': fields.Datetime.now() if digest else False,
        prefix + '_reviewer': settings.env.uid if digest else False,
    }


def check_rows(rows, prefix, account, label, sender=False):
    seen = set()
    for row in rows:
        if (not valid_sid(row.sid, prefix) or row.sid in seen
                or not sender and row.account_sid != account):
            raise UserError('Duplicate, invalid or foreign %s. No changes were applied.' % label)
        seen.add(row.sid)
    return sorted(rows, key=lambda row: row.sid)


class Catalog:
    """Ephemeral diff. The settings record stores only the summary and a revision."""

    def __init__(self, settings):
        self.settings = settings
        self.env = settings.env
        self.account = account_sid(self.env)
        if not valid_sid(self.account, 'AC'):
            raise ValidationError('Enter a valid Twilio Account SID.')
        self.scope = settings.twilio_catalog_scope or 'all'
        self.deadline = time.monotonic() + 30
        self.changes = []
        self.evidence = []
        self.lines = []
        self.counts = defaultdict(int)
        self._indexes = {}
        self._accepted_numbers = set()
        self._seen_numbers = set()

    def _index(self, model, key):
        if model not in self._indexes:
            by_sid, by_number = defaultdict(list), defaultdict(list)
            for rec in self.env[model].search([], order='id'):
                if rec.sid:
                    by_sid[rec.sid].append(rec)
                if key:
                    by_number[rec[key]].append(rec)
                self.evidence.append((model, rec.id, rec.write_date, rec.sid, rec.twilio_account_sid,
                                      rec[key] if key else False))
            self._indexes[model] = (by_sid, by_number)
        return self._indexes[model]

    def _line(self, result, label, sid, detail=''):
        self.counts[result] += 1
        self.lines.append('%s · %s · %s%s' % (result, label, sid, ' · ' + detail if detail else ''))

    def _plan(self, model, label, values, key=None, create_only=None):
        sid = values['sid']
        number = values[key] if key else ''
        values['twilio_account_sid'] = self.account
        self.evidence.append((model, values, create_only))
        by_sid, by_number = self._index(model, key)
        matches = by_sid.get(sid, [])
        if key:
            matches = matches + [rec for rec in by_number.get(number, []) if rec not in matches]
        rec = matches[0] if matches else self.env[model]
        if len(matches) > 1 or (rec and (
                rec.sid and rec.sid != sid or key and rec[key] != number
                or rec.twilio_account_sid and rec.twilio_account_sid != self.account
                or model == CALLER and rec.callerid_type != values['callerid_type'])):
            self._line('Conflict', label, sid, number)
            return False
        if rec and (model == NUMBER and rec.is_ignored or model == SENDER and rec.no_sync):
            self._line('Ignored', label, sid, number)
            return False
        if rec:
            # Keep business-facing labels and template contents under local control.
            changes = {}
            for field, value in values.items():
                current = rec[field]
                if rec._fields[field].type == 'many2one':
                    current = current.id
                if (current or False) != (value or False):
                    changes[field] = value
        else:
            changes = dict(values, **(create_only or {}))
        link_number = False
        if model == SENDER and not rec.number_id:
            if self.scope == 'all':
                link_number = number in self._accepted_numbers
            else:
                _, by_phone = self._index(NUMBER, 'phone_number')
                matches = by_phone.get(number, [])
                link_number = (len(matches) == 1 and not matches[0].is_ignored
                               and matches[0].twilio_account_sid == self.account)
        if changes or link_number:
            self.changes.append((model, rec.id, changes, link_number))
            names = [rec._fields[key].string for key in sorted(changes)] if rec else []
            if link_number:
                names.append('Link number')
            self._line('Update' if rec else 'Add', label, sid,
                       ' · '.join(filter(None, [number, ', '.join(names)])))
        else:
            self.counts['Unchanged'] += 1
        return True

    def _absent(self, model, key, label, rows, caller_type=None):
        by_sid, _ = self._index(model, key)
        remote = {row.sid for row in rows}
        for sid in sorted(set(by_sid) - remote):
            for rec in by_sid[sid]:
                if caller_type and rec.callerid_type != caller_type:
                    continue
                self._line('Keep local', label, sid)

    def _numbers(self, client, incoming):
        endpoint = client.incoming_phone_numbers if incoming else client.outgoing_caller_ids
        label = 'Number' if incoming else 'Verified caller ID'
        caller_type = 'number' if incoming else 'outgoing_callerid'
        rows = read_pages(endpoint, label, deadline=self.deadline)
        for row in check_rows(rows, 'PN', self.account, label):
            phone = row.phone_number
            if not is_phone(phone) or phone in self._seen_numbers:
                raise UserError('Invalid or duplicate phone number. Preview the individual catalogs.')
            self._seen_numbers.add(phone)
            create = {'friendly_name': row.friendly_name or phone}
            if incoming:
                if not self._plan(NUMBER, label, {'sid': row.sid, 'phone_number': phone}, 'phone_number', create):
                    continue
                self._accepted_numbers.add(phone)
            values = {'sid': row.sid, 'number': phone, 'callerid_type': caller_type}
            if not incoming:
                values['status'] = 'validated'
            self._plan(CALLER, 'DID caller ID' if incoming else label, values, 'number', create)
        if incoming:
            self._absent(NUMBER, 'phone_number', label, rows)
        self._absent(CALLER, 'number', 'DID caller ID' if incoming else label, rows, caller_type)

    def _senders(self, client):
        # The Channels API omits account_sid. Authenticate as the selected account.
        if client.username != self.account:
            raise UserError('Use the account Auth Token to associate WhatsApp senders with this account.')
        rows = read_pages(client.messaging.v2.channels_senders, 'WhatsApp senders',
                          deadline=self.deadline, channel='whatsapp')
        phones = set()
        for row in check_rows(rows, 'XE', self.account, 'WhatsApp sender', sender=True):
            values = self.env[SENDER]._prepare_vals_from_api({
                'sid': row.sid, 'sender_id': row.sender_id, 'status': row.status,
                'profile': row.profile, 'properties': row.properties, 'offline_reasons': row.offline_reasons,
            })
            phone = values.get('number')
            if not is_phone(phone) or phone in phones or not row.status:
                raise UserError('Invalid or duplicate WhatsApp sender.')
            phones.add(phone)
            self._plan(SENDER, 'WhatsApp sender', values, 'number')
        self._absent(SENDER, 'number', 'WhatsApp sender', rows)

    def _templates(self, client):
        rows = read_pages(client.content.v1.content_and_approvals, 'Content templates', deadline=self.deadline)
        preferred = ['whatsapp/authentication', 'whatsapp/card', 'twilio/call-to-action']
        preferred.extend(key for key, _ in CONTENT_TYPES if key not in preferred)
        for row in check_rows(rows, 'HX', self.account, 'Content template'):
            types = row.types or {}
            if not isinstance(types, dict) or not isinstance(row.approval_requests or {}, dict):
                raise UserError('Invalid template or approval details. Check the Content catalog.')
            kind = next((name for name in preferred if name in types), None)
            if not kind or not isinstance(types[kind], dict):
                self._line('Unsupported', 'Content template', row.sid)
                continue
            payload = types[kind]
            language = self.env[TEMPLATE]._find_lang_by_code(row.language)
            if not language:
                self._line('Unknown language', 'Content template', row.sid)
                continue
            channel = (row.approval_requests or {}).get('whatsapp') or {}
            metadata = approval_values(channel)
            metadata.update(sid=row.sid, date_created=utc(row.date_created), date_updated=utc(row.date_updated))
            initial = {
                'friendly_name': row.friendly_name or row.sid, 'language': language.id, 'content_type': kind,
                'body': payload.get('body') or False, 'variables': json.dumps(row.variables or {}, sort_keys=True),
                'actions': json.dumps(payload['actions'], sort_keys=True) if payload.get('actions') else False,
            }
            self._plan(TEMPLATE, 'Content template', metadata, create_only=initial)
        self._absent(TEMPLATE, None, 'Content template', rows)

    def build(self):
        if self.scope in ('all', 'numbers', 'callerids'):
            client = self.settings.get_client()
            if self.scope in ('all', 'numbers'):
                self._numbers(client, True)
            if self.scope in ('all', 'callerids'):
                self._numbers(client, False)
        if self.scope in ('all', 'senders', 'content'):
            client = messaging_client(self.settings)
            if self.scope in ('all', 'senders'):
                self._senders(client)
            if self.scope in ('all', 'content'):
                self._templates(client)
        summary = ' · '.join('%s %s' % (key, value) for key, value in sorted(self.counts.items()))
        report = '\n'.join([dict(SCOPES)[self.scope] + ' · ' + self.settings.twilio_region,
                            summary or 'Empty catalog. No changes.', *self.lines])
        digest = revision(self.account, self.scope, self.settings.twilio_region, self.settings.twilio_edge,
                          self.settings.api_url, self.evidence, self.changes, report)
        return digest, report

    def apply(self):
        for model, record_id, changes, link_number in self.changes:
            records = self.env[model].with_context({}, skip_twilio_sync=True, skip_validation=True,
                                                   skip_twilio_create=True, skip_check=True)
            if record_id:
                record = records.browse(record_id)
                record.write(changes)
            else:
                record = records.create(changes)
            if link_number:
                number = self.env[NUMBER].search([
                    ('phone_number', '=', record.number), ('twilio_account_sid', '=', self.account),
                    ('is_ignored', '=', False)], limit=2)
                if len(number) != 1 or record.number_id:
                    raise UserError('The linked number changed. Preview the import again.')
                record.number_id = number.id


class CatalogSettings(models.Model):
    _inherit = 'connect.settings'

    twilio_catalog_scope = fields.Selection(SCOPES, string='Import scope', default='all', groups=ADMIN)
    twilio_catalog_preview = fields.Text('Import review', groups=ADMIN, readonly=True)
    twilio_catalog_revision = fields.Char(groups=ADMIN, readonly=True)
    twilio_catalog_checked = fields.Datetime('Reviewed at', groups=ADMIN, readonly=True)
    twilio_catalog_reviewer = fields.Many2one('res.users', 'Reviewed by', groups=ADMIN, readonly=True)

    def write(self, vals):
        if set(vals).intersection({'twilio_catalog_' + key for key in ('preview', 'revision', 'checked', 'reviewer')}):
            raise AccessError('Use Preview import to refresh the catalog review.')
        if 'twilio_catalog_scope' in vals or {'account_sid', 'twilio_region', 'twilio_edge'}.intersection(vals):
            vals = dict(vals, **review_values(self, 'twilio_catalog', False, False))
        return super().write(vals)

    @api.model
    def _twilio_open_catalog(self, scope):
        require_admin(self)
        settings = self.search([], limit=1)
        settings.twilio_catalog_scope = scope
        settings.action_twilio_review_catalog()
        return self.open_settings_form('connect_twilio.connect_settings_form_twilio', 'Twilio settings')

    def action_twilio_review_catalog(self):
        self.ensure_one()
        require_admin(self)
        plan = Catalog(self)
        digest, report = plan.build()
        super().write(review_values(self, 'twilio_catalog', digest if plan.changes else False, report))
        return reload_form()

    def action_twilio_import_catalog(self):
        check_review(self, 'twilio_catalog')
        plan = Catalog(self)
        digest, report = plan.build()
        if digest != self.twilio_catalog_revision:
            raise UserError('The account or local catalog changed. Preview the import again.')
        with self.env.cr.savepoint():
            plan.apply()
            done = 'Imported into Odoo. No changes in Twilio.\n' + report
            super().write(review_values(self, 'twilio_catalog', False, done))
        return reload_form()
