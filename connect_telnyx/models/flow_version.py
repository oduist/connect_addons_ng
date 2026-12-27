"""Editing and publication of Telnyx routing graphs."""
from odoo.addons.connect.compat import check_access, has_access
from copy import deepcopy

from odoo import api, fields, models, release
from odoo.exceptions import AccessError, UserError, ValidationError
if release.version_info[0] >= 19:
    from odoo.models import Constraint

from .flow_graph import (
    DEFAULT_GRAPH, DEFAULT_LAYOUT, E164, RESOURCES, check_shape, graph_errors,
    is_int, public_diagram,
)

ADMIN = 'connect.group_admin'
VERSION = 'connect.telnyx.flow.version'
PROTECTED = {'published_version_id', 'designer_revision', 'designer_company_id'}


class FlowVersion(models.Model):
    _name = VERSION
    _description = 'Telnyx call flow version'
    _order = 'number desc, id desc'

    flow_id = fields.Many2one('connect.telnyx.callflow', required=True, index=True,
                              ondelete='cascade', readonly=True)
    company_id = fields.Many2one('res.company', required=True, index=True, readonly=True)
    name = fields.Char(required=True, readonly=True)
    number = fields.Integer(required=True, readonly=True)
    state = fields.Selection([('draft', 'Draft'), ('published', 'Published')],
                             required=True, index=True, readonly=True)
    graph = fields.Json(groups=ADMIN, required=True, readonly=True)
    layout = fields.Json(groups=ADMIN, readonly=True)
    restored_from = fields.Many2one(VERSION, readonly=True, ondelete='set null')

    if release.version_info[0] >= 19:
        _one_version = Constraint('UNIQUE(flow_id,number)', 'The flow version already exists.')
    else:
        _sql_constraints = [('one_version', 'UNIQUE(flow_id,number)', 'The flow version already exists.')]

    @api.model_create_multi
    def create(self, vals_list):
        raise AccessError('Save and publish versions from the flow designer.')

    def write(self, vals):
        raise AccessError('Save and publish versions from the flow designer.')

    @api.ondelete(at_uninstall=False)
    def _protect_publication(self):
        if any(version.state == 'published' for version in self):
            raise UserError('Keep published versions for history and running calls.')

    def _save(self, flow, number, graph, layout, restored_from=False):
        """Only the locked designer may call this. Number zero is the draft."""
        vals = {'graph': graph, 'layout': layout}
        if self:
            self.ensure_one()
            if self.state != 'draft' or self.flow_id != flow or number:
                raise ValidationError('A published flow version cannot be edited.')
            super().write(vals)
            return self
        return super().create(dict(
            vals, name='Version %s' % number if number else 'Draft',
            state='published' if number else 'draft', number=number, flow_id=flow.id,
            company_id=flow.designer_company_id.id, restored_from=restored_from))

    def _resolve(self, node, flow):
        """Use a fixed model allowlist and recheck live resources at dispatch."""
        kind = node['type']
        if not node.get('ref') or kind not in RESOURCES:
            return False
        target = self.env[RESOURCES[kind]].browse(node['ref']).exists()
        if not target or not has_access(target, 'read') or ('active' in target and not target.active):
            return False
        company = flow.designer_company_id or self.env.company
        if kind == 'schedule' and target.calendar_id.company_id and target.calendar_id.company_id != company:
            return False
        if kind == 'employee' and (not target.user.active or target.user.share or company not in target.user.company_ids):
            return False
        if kind in ('mailbox', 'contact') and target.company_id and target.company_id != company:
            return False
        if kind in ('sound', 'menu') and not target.checksum:
            return False
        if kind == 'extension':
            dest = target._stored_dst()
            if not dest or dest == flow or not has_access(dest, 'read'):
                return False
            if dest._name == 'connect.telnyx.callflow':
                version = dest.sudo().published_version_id
                if version and not (len(version.graph) == 2 and any(n['type'] == 'form' for n in version.graph)):
                    # The call is already pinned to this graph, including its signed callbacks.
                    return False
            if dest._name == 'connect.telnyx.mailbox' and dest.company_id != company:
                return False
            if dest._name == 'connect.user' and company not in dest.user.company_ids:
                return False
        return target

    def _outgoing(self, number):
        if not E164.fullmatch(number or '') or self.env['connect.telnyx.number']._is_local_destination(number):
            return False
        cid = self.env['connect.telnyx.outgoing_callerid'].search([('is_default', '=', True)], limit=1)
        return cid.number if cid and cid.number != number else False

    def _routes_to_queue(self, destination):
        # Follow group exits too, including groups reached via extensions.
        pending, visited = [destination], set()
        while pending:
            target = pending.pop()
            if not target:
                continue
            if target._name == RESOURCES['queue']:
                return True
            if target._name != RESOURCES['group'] or target.id in visited:
                continue
            visited.add(target.id)
            exits = target.fallback_exten
            if target.schedule_id:
                exits |= target.closed_exten
            pending.extend(ext._stored_dst() for ext in exits)
        return False

    def _validate_document(self, flow, graph, layout):
        check_shape(graph, layout)
        issues, queue_extensions = [], set()
        for node in graph:
            kind = node['type']
            if kind in RESOURCES and (kind != 'menu' or node.get('ref')):
                resource = self._resolve(node, flow)
                if not resource:
                    issues.append({'node': node['id'], 'message': 'Choose an available resource in this company.'})
                    continue
                if kind in ('group', 'extension') and self._routes_to_queue(
                        resource._stored_dst() if kind == 'extension' else resource):
                    queue_extensions.add(node['id'])
            if kind in ('contact', 'number'):
                number = resource.phone_sanitized if kind == 'contact' else node.get('number')
                if not self._outgoing(number):
                    issues.append({'node': node['id'], 'message':
                                   'Choose a non-local E.164 destination and set a default caller ID.'})
        if any(n['type'] not in ('start', 'form') for n in graph) and not self.env[
                'connect.settings'].sudo().get_param('telnyx_verify_requests'):
            issues.append({'node': 'start', 'message': 'Enable Telnyx signature verification before publishing.'})
        return graph_errors(graph, queue_extensions) + issues


class FlowDesigner(models.Model):
    _inherit = 'connect.telnyx.callflow'

    published_version_id = fields.Many2one(
        VERSION, readonly=True, copy=False, index=True, ondelete='set null', groups=ADMIN)
    # Employees may view a published diagram, but not the version records.
    has_published_version = fields.Boolean(compute='_compute_has_published_version', compute_sudo=True)
    designer_revision = fields.Integer(default=0, copy=False, readonly=True, groups=ADMIN)
    designer_company_id = fields.Many2one(
        'res.company', readonly=True, copy=False, groups=ADMIN, ondelete='restrict')

    @api.model_create_multi
    def create(self, vals_list):
        if any(PROTECTED.intersection(vals) for vals in vals_list):
            raise AccessError('Use the flow designer to manage versions.')
        return super().create(vals_list)

    def write(self, vals):
        if PROTECTED.intersection(vals):
            raise AccessError('Use the flow designer to manage versions.')
        return super().write(vals)

    @api.ondelete(at_uninstall=False)
    def _protect_published_flow(self):
        if any(self.sudo().mapped('published_version_id')):
            raise UserError('Keep published flows for history and running calls.')

    def _check_designer(self, edit=False):
        self.ensure_one()
        check_access(self, 'write' if edit else 'read')
        admin = self.env.su or self.env.user.has_group(ADMIN)
        if not admin and (edit or not self.env.user.has_group('connect.group_user')):
            raise AccessError('Only Connect administrators can edit call flows.')
        company = self.sudo().designer_company_id
        if company and company not in self.env.companies:
            raise AccessError('Select the company that owns this call flow.')
        return admin

    def _lock_designer(self, revision):
        self._check_designer(edit=True)
        self.flush_recordset()
        self.env.cr.execute('SELECT id FROM connect_telnyx_callflow WHERE id=%s FOR UPDATE', [self.id])
        self.invalidate_recordset()
        self._check_designer(edit=True)
        if not is_int(revision, 0) or revision != self.designer_revision:
            raise UserError('Another change was saved. Reload the designer before continuing.')
        if not self.designer_company_id:
            super().write({'designer_company_id': self.env.company.id})

    def _draft_version(self):
        return self.env[VERSION].search([('flow_id', '=', self.id), ('state', '=', 'draft')], limit=1)

    @api.depends('published_version_id')
    def _compute_has_published_version(self):
        for flow in self:
            flow.has_published_version = bool(flow.published_version_id)

    def action_open_designer(self):
        admin = self._check_designer()
        if not admin and not self.sudo().published_version_id:
            raise UserError('This call flow has no published version yet.')
        return {'type': 'ir.actions.client', 'tag': 'connect_telnyx.flow_designer',
                'name': self.name, 'params': {'flow_id': self.id}}

    def designer_state(self, version_id=False):
        admin = self._check_designer()
        versions = self.env[VERSION].search([('flow_id', '=', self.id), ('state', '=', 'published')])
        active = self.sudo().published_version_id
        if version_id:
            if not is_int(version_id) or version_id not in versions.ids:
                raise AccessError('Choose a published version of this call flow.')
            selected = versions.browse(version_id)
        else:
            selected = (self._draft_version() if admin else False) or active
        if not selected and not admin:
            raise AccessError('There is no published version of this flow.')
        graph = deepcopy(selected.sudo().graph if selected else DEFAULT_GRAPH)
        layout = deepcopy((selected.sudo().layout or {}) if selected else DEFAULT_LAYOUT)
        data = {
            'name': self.name, 'editable': admin, 'active': active.id or False,
            'selected': selected.id if selected and selected.state == 'published' else False,
            'versions': [{'id': v.id, 'number': v.number, 'date': fields.Datetime.to_string(v.create_date),
                          'restored': v.restored_from.number or False} for v in versions],
        }
        if admin:
            labels = {}
            for node in graph:
                target = self.env[VERSION]._resolve(node, self)
                if target:
                    labels[node['id']] = target.display_name
            data.update(revision=self.designer_revision, models=RESOURCES, labels=labels,
                        draft=bool(self._draft_version()),
                        company=(self.designer_company_id or self.env.company).name)
        else:
            graph, layout = public_diagram(graph, layout)
        return dict(data, graph=graph, layout=layout)

    def designer_validate(self, graph, layout):
        self._check_designer(edit=True)
        return self.env[VERSION]._validate_document(self, graph, layout)

    def designer_save(self, graph, layout, revision):
        self._lock_designer(revision)
        check_shape(graph, layout)
        self._draft_version()._save(self, 0, graph, layout)
        super().write({'designer_revision': revision + 1})
        return self.designer_state()

    def designer_discard(self, revision):
        self._lock_designer(revision)
        self._draft_version().unlink()
        super().write({'designer_revision': revision + 1})
        return self.designer_state()

    def designer_publish(self, revision, restore_id=False):
        self._lock_designer(revision)
        draft = self._draft_version()
        if restore_id:
            if not is_int(restore_id):
                raise ValidationError('Invalid version.')
            source = self.env[VERSION].search([('id', '=', restore_id), ('flow_id', '=', self.id),
                                               ('state', '=', 'published')], limit=1)
        else:
            source = draft
        if not source:
            raise UserError('Save a draft or choose a published version of this flow.')
        issues = self.designer_validate(source.graph, source.layout or {})
        if issues:
            raise ValidationError('\n'.join('%s — %s' % (i['node'], i['message']) for i in issues))
        version = self.env[VERSION]._save(self, self.published_version_id.number + 1,
                                          source.graph, source.layout or {}, restore_id or False)
        super().write({'published_version_id': version.id, 'designer_revision': revision + 1})
        if draft and not restore_id:
            draft.unlink()
        return self.designer_state(version.id)
