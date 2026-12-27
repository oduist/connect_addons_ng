"""Phone-call activities scoped to the current employee and source records."""
from odoo.addons.connect import compat
from collections import defaultdict
from datetime import date

from odoo import api, fields, models, tools
from odoo.exceptions import AccessError, UserError, ValidationError


ADMIN = 'connect.group_admin'
SOURCE_FIELDS = {
    'connect.telnyx.callback': None,
    'res.partner': 'partner', 'crm.lead': 'lead', 'project.task': 'task',
    'project.project': 'project', 'sale.order': 'sale_order', 'helpdesk.ticket': 'ticket',
    'hr.employee': 'employee', 'hr.applicant': 'applicant', 'account.move': 'invoice',
}
PHONE_FIELDS = ('phone', 'mobile', 'partner_phone', 'partner_mobile', 'work_phone', 'mobile_phone')
UNAVAILABLE = 'This phone activity is no longer available to you.'


def _deadline(value):
    try:
        return date.fromisoformat(value)
    except (TypeError, ValueError):
        raise ValidationError('Choose a valid date.') from None


def _feedback(value):
    if not isinstance(value, str) or not 1 <= len(value.strip()) <= 5000:
        raise ValidationError('Enter a call result of up to 5,000 characters.')
    return value.strip()


def _set_source(call, document):
    """Pin only an existing bridge field of the correct target type."""
    values = {'origin_model': document._name, 'origin_res_id': document.id}
    name = SOURCE_FIELDS.get(document._name)
    if name and name in call._fields and call._fields[name].comodel_name == document._name:
        values[name] = document.id
    return values


class Channel(models.Model):
    _inherit = 'connect.channel'

    telnyx_agenda_source = compat.Json(readonly=True, copy=False, groups=ADMIN)


class Call(models.Model):
    _inherit = 'connect.call'

    telnyx_manual = fields.Boolean('Logged manually', copy=False, readonly=True)
    telnyx_agenda_ref = fields.Integer(index='btree_not_null', copy=False, readonly=True, groups=ADMIN)

    def _assign_originate_origin(self):
        # A number can be dialled from multiple documents before the first
        # callback arrives. Only other transports need the per-user fallback.
        pinned = self.sudo().filtered(lambda call: call.channels.filtered(
            lambda leg: leg._telnyx_api_origin()))
        super(Call, self - pinned)._assign_originate_origin()
        for call in pinned:
            if call.origin_model or call.direction != 'outgoing':
                continue
            parent = call.channels.filtered('telnyx_agenda_source')[:1]
            source = parent.telnyx_agenda_source
            if (not source or source.get('user') != call.caller_user.id
                    or source.get('model') not in self.env
                    or source['activity'] and source['model'] not in SOURCE_FIELDS):
                continue
            document = self.env[source['model']].with_user(call.caller_user).browse(source['id']).exists()
            if document and compat.has_access(document, 'read'):
                call.write(dict(_set_source(call, document), telnyx_agenda_ref=source['activity']))


class Agenda(models.Model):
    _inherit = 'connect.user'

    @api.model
    def _agenda_sources(self, activities):
        """Check model and record access before reading a title or a phone number."""
        by_model = defaultdict(set)
        for row in activities:
            if row.res_model in SOURCE_FIELDS and row.res_model in self.env:
                by_model[row.res_model].add(row.res_id)
        documents = {}
        for model, ids in by_model.items():
            collection = self.env[model]
            if compat.has_access(collection, 'read'):
                for doc in collection.search([('id', 'in', list(ids))]):
                    documents[model, doc.id] = doc
        return documents

    @api.model
    def _agenda_party(self, document):
        partner = self.env['res.partner']
        if document._name == 'res.partner':
            partner = document
        elif 'partner_id' in document._fields and document.partner_id and compat.has_access(partner, 'read'):
            partner = partner.search([('id', '=', document.partner_id.id)], limit=1)
        number = ''
        for obj in (document, partner):
            if not obj:
                continue
            allowed = obj.fields_get(allfields=list(PHONE_FIELDS), attributes=['type'])
            number = next((obj[field] for field in PHONE_FIELDS if field in allowed and obj[field]), '')
            if number:
                break
        if number:
            try:
                region = self._telnyx_document_country(obj, number)
                country = region.code if region else False
                country = country or partner.country_id.code or self.env.company.country_id.code
                number = self._telnyx_normal_number(number, country or None)
            except ValidationError:
                number = ''
        return partner, number

    @api.model
    def _agenda_revision(self, activity, document, partner, number):
        return tools.hmac(self.sudo().env, 'connect.telnyx.agenda', (
            activity.id, activity.user_id.id, activity.activity_type_id.id, activity.summary,
            str(activity.date_deadline), str(activity.write_date), document._name, document.id, partner.id, number))

    @api.model
    def _agenda_domain(self):
        return [('user_id', '=', self.env.uid), ('activity_type_id.category', '=', 'phonecall'),
                ('res_model', 'in', list(SOURCE_FIELDS))]

    @api.model
    def _agenda_activities(self, domain=None, **options):
        # Before Odoo 17 an assignee cannot read an activity without write access to its
        # document. The domain keeps only the user's own activities, and every caller
        # checks read access to the document in _agenda_sources before using them.
        return self.env['mail.activity'].sudo().search(self._agenda_domain() + (domain or []), **options)

    @api.model
    def _agenda_current(self, key, revision):
        employee = self._telnyx_operator()
        if type(key) is not int:
            raise AccessError(UNAVAILABLE)
        row = self._agenda_activities([('id', '=', key)], limit=1)
        if not row:
            raise AccessError(UNAVAILABLE)
        row.flush()
        self.env.cr.execute('SELECT id FROM mail_activity WHERE id = %s FOR UPDATE', [row.id])
        if not self.env.cr.fetchone():
            raise AccessError(UNAVAILABLE)
        compat.invalidate_recordset(row)
        document = self._agenda_sources(row).get((row.res_model, row.res_id))
        if not document or row.user_id != self.env.user or not row.exists():
            raise AccessError(UNAVAILABLE)
        partner, number = self._agenda_party(document)
        if revision != self._agenda_revision(row, document, partner, number):
            raise UserError('This call activity changed. Refresh the agenda before continuing.')
        return employee, row, document, partner, number

    @api.model
    def _agenda_recent(self, activities):
        result = {}
        if activities:
            # This private integer survives the normal deletion of the activity.
            candidates = self.env['connect.call'].sudo().search([
                ('telnyx_agenda_ref', 'in', activities.ids),
                # An unanswered incoming manual entry has no answering user.
                '|', '|', ('caller_user', '=', self.env.uid), ('answered_user', '=', self.env.uid),
                '&', ('telnyx_manual', '=', True), ('create_uid', '=', self.env.uid),
            ], order='id desc')
            accessible = self.env['connect.call'].search([('id', 'in', candidates.ids)], order='id desc')
            for call in accessible:
                # An activity can survive a change of customer or phone. A
                # callback's channel already knows the party before the call
                # has been matched to a partner by the provider.
                partner = call.partner
                if call.sudo().origin_model == 'connect.telnyx.callback':
                    # The request identifies the caller by number alone, even
                    # if the provider subsequently matched a contact.
                    partner = self.env['res.partner']
                elif not call.telnyx_manual:
                    parent = call.sudo().channels.filtered('telnyx_agenda_source')[:1]
                    source = parent.telnyx_agenda_source or {}
                    if 'partner' in source and not source['partner']:
                        # A lead with no contact may later match a customer
                        # in the call ledger. Its activity was number-only.
                        partner = self.env['res.partner']
                    elif not partner:
                        partner = parent.partner
                key = (call.sudo().telnyx_agenda_ref, partner.id, call._get_contact_number())
                result.setdefault(key, call)
        return result

    @api.model
    def _agenda_task_action(self, call, partner):
        if not call or call.status != 'completed' or not partner or call.partner != partner:
            return False
        docs = partner._connect_contact_documents('tasks', create_only=True)
        if not docs:
            return False
        # A project may have a broader audience than the source activity.
        return {'model': docs[0]['model'], 'context': {'default_partner_id': partner.id}}

    @api.model
    def telnyx_agenda_task(self, key, revision, call_id):
        _, row, _, partner, number = self._agenda_current(key, revision)
        call = self._agenda_recent(row).get((row.id, partner.id, number))
        if type(call_id) is not int or not call or call.id != call_id:
            raise AccessError(UNAVAILABLE)
        action = self._agenda_task_action(call, partner)
        if not action:
            raise AccessError(UNAVAILABLE)
        return action

    @api.model
    def _agenda_followups(self, rows):
        allowed = set()
        if compat.has_access(self.env['mail.activity'], 'create'):
            by_model = defaultdict(set)
            for row in rows:
                by_model[row['model']].add(row['res_id'])
            for model, ids in by_model.items():
                operation = self.env['mail.thread']._get_mail_message_access(list(ids), 'create', model)
                eligible = compat.filtered_access(self.env[model].browse(ids), operation)
                allowed.update((model, key) for key in eligible.ids)
        return allowed

    @api.model
    def telnyx_agenda(self, query='', period='all', offset=0):
        self._telnyx_operator()
        if (period not in ('all', 'overdue', 'today', 'later') or type(offset) is not int
                or offset < 0 or not isinstance(query, str) or len(query) > 120):
            raise ValidationError('Check the agenda filters.')
        query = query.strip().casefold()
        today = fields.Date.context_today(self)
        activities = self._agenda_activities(order='date_deadline, id')
        sources = self._agenda_sources(activities)
        counts = dict.fromkeys(('all', 'overdue', 'today', 'later'), 0)
        rows = []
        parties = {}
        for row in activities:
            doc = sources.get((row.res_model, row.res_id))
            if not doc:
                continue
            if doc not in parties:
                parties[doc] = self._agenda_party(doc)
            partner, phone = parties[doc]
            title = row.summary or row.activity_type_id.name
            name = doc.display_name or ''
            if query and query not in ' '.join((title, name, partner.name or '', phone)).casefold():
                continue
            due = row.date_deadline
            bucket = 'overdue' if due < today else ('today' if due == today else 'later')
            counts[bucket] += 1
            counts['all'] += 1
            if period not in ('all', bucket) or counts[period] <= offset or len(rows) >= 50:
                continue
            rows.append({
                'id': row.id, 'date': str(due), 'period': bucket, 'title': title,
                'model': doc._name, 'res_id': doc.id, 'document': name, 'number': phone,
                'contact': partner.name or '', 'partner_id': partner.id or False,
                'revision': self._agenda_revision(row, doc, partner, phone),
            })
        recent = self._agenda_recent(activities.browse([row['id'] for row in rows]))
        allowed = self._agenda_followups(rows)
        for row in rows:
            call = recent.get((row['id'], row['partner_id'], row['number']))
            row['call'] = {
                'id': call.id, 'status': call.status, 'duration': call.duration_human,
                'summary': tools.html2plaintext(call.summary or '').strip()[:5000],
            } if call else None
            partner = self.env['res.partner'].browse(row['partner_id'])
            row['can_create_task'] = bool(self._agenda_task_action(call, partner))
            row['can_follow'] = (row['model'], row['res_id']) in allowed
        try:
            methods = self.telnyx_call_methods(True)
        except UserError:
            # Missing provider selection disables calls, not activity management.
            methods = []
        return {'rows': rows, 'counts': counts, 'today': str(today), 'methods': methods}

    @api.model
    def telnyx_agenda_reschedule(self, key, revision, deadline):
        _, row, _, _, _ = self._agenda_current(key, revision)
        row.write({'date_deadline': _deadline(deadline)})
        return True

    @api.model
    def telnyx_agenda_call(self, key, revision, method):
        employee, row, document, _, number = self._agenda_current(key, revision)
        if not number or number.startswith('*') or method not in employee._telnyx_call_methods():
            raise ValidationError('Select a phone and check the number on the source record.')
        settings = self.env['connect.settings']
        if settings._get_originate_provider() != 'telnyx':
            raise UserError('Select Telnyx as your click-to-call provider.')
        settings.originate_call(number, res_model=document._name, res_id=document.id,
                                telnyx_method=method, telnyx_activity=row)
        return True

    @api.model
    def telnyx_agenda_finish(self, key, revision, feedback, followup=None, deadline=None):
        _, row, document, _, _ = self._agenda_current(key, revision)
        feedback = _feedback(feedback)
        if followup:
            if not isinstance(followup, str) or not 1 <= len(followup.strip()) <= 200:
                raise ValidationError('Enter a follow-up title of up to 200 characters.')
            document.activity_schedule('mail.mail_activity_data_todo', date_deadline=_deadline(deadline),
                                       summary=followup.strip(), user_id=self.env.uid)
        row.action_feedback(feedback=feedback)
        return True

    @api.model
    def telnyx_log_call(self, number, direction, result, duration, summary, *,
                        activity_id=None, revision=None, partner_id=None):
        employee = self._telnyx_operator()
        if (direction not in ('incoming', 'outgoing') or result not in ('completed', 'busy', 'no-answer')
                or type(duration) is not int or not 0 <= duration <= 86400
                or (result != 'completed' and duration != 0)):
            raise ValidationError('Check the direction, result and duration.')
        summary = _feedback(summary)
        number = self._telnyx_normal_number(number)
        if number.startswith('*'):
            raise ValidationError('Enter a phone number or extension.')
        partner = self._telnyx_visible_contact(number, partner_id)
        document = partner
        if activity_id:
            _, row, document, partner, expected = self._agenda_current(activity_id, revision)
            if expected != number or (row.id, partner.id, number) in self._agenda_recent(row):
                raise UserError('Use the call already linked to this activity or check the source number.')
            # Serialize two simultaneous attempts to log the same call.
            self.env.cr.execute('UPDATE mail_activity SET write_date = write_date WHERE id = %s', [row.id])
        elif partner_id and not partner:
            raise AccessError('You cannot open this contact.')
        incoming = direction == 'incoming'
        extension = employee.telnyx_exten_number or ''
        values = {
            'telnyx_manual': True, 'telnyx_logged': True, 'direction': direction, 'status': result,
            'duration': duration, 'summary': tools.plaintext2html(summary), 'partner': partner.id or False,
            'caller': number if incoming else extension, 'called': extension if incoming else number,
        }
        if incoming:
            values.update(called_users=[(4, self.env.uid)], called_pbx_users=[(4, employee.id)])
            if result == 'completed':
                values.update(answered_user=self.env.uid, answered_pbx_user=employee.id)
        else:
            values.update(caller_user=self.env.uid, caller_pbx_user=employee.id)
        call = self.env['connect.call'].create(values)
        if document:
            source = _set_source(call, document)
            if activity_id:
                source['telnyx_agenda_ref'] = activity_id
            call.sudo().write(source)
        return call.id
