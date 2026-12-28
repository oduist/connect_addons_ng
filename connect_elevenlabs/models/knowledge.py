from odoo.addons.connect import compat
from urllib.parse import urlsplit

from odoo import api, fields, models, release
from odoo.exceptions import ValidationError

from ..api.client import ProviderError
from .conversation import display
from .settings import ADMIN, notice


class ElevenlabsKnowledge(models.Model):
    _name = 'connect.elevenlabs_knowledge'
    _description = 'ElevenLabs Knowledge Base Document'

    name = fields.Char(required=True)
    knowledge_id = fields.Char(copy=False, readonly=True, index=True)
    document_type = fields.Selection(selection=[('url', 'URL'), ('file', 'File'), ('text', 'Text'), ('folder', 'Folder')], required=True,
                                     default='url')
    file_name = fields.Char()
    file = fields.Binary(attachment=True)
    url = fields.Char()
    text = fields.Text()

    # Enhanced fields for better management
    description = fields.Text()
    created_at = fields.Datetime(readonly=True, copy=False)
    updated_at = fields.Datetime(readonly=True, copy=False)
    document_size = fields.Integer(readonly=True, copy=False, help="Size of the document in bytes")
    parent_id = fields.Many2one('connect.elevenlabs_knowledge', string='Folder', ondelete='set null')
    remote_name = fields.Char(readonly=True, copy=False)
    dependencies = fields.Text(readonly=True, copy=False, groups=ADMIN)
    rag_model = fields.Selection([
        ('multilingual_e5_large_instruct', 'Multilingual E5 Large'),
        ('e5_mistral_7b_instruct', 'E5 Mistral 7B'),
    ], default='multilingual_e5_large_instruct', groups=ADMIN)
    rag_info = fields.Text(readonly=True, copy=False, groups=ADMIN)
    crawl_id = fields.Char(readonly=True, copy=False, groups=ADMIN)
    crawl_info = fields.Text(readonly=True, copy=False, groups=ADMIN)
    crawl_depth = fields.Integer(default=1, groups=ADMIN)
    crawl_pages = fields.Integer(default=10, groups=ADMIN)
    auto_sync = fields.Boolean(groups=ADMIN)
    sync_days = fields.Integer(default=7, groups=ADMIN)
    # Status tracking
    state = fields.Selection([
        ('draft', 'Draft'),
        ('creating', 'Creating'),
        ('active', 'Active'),
        ('error', 'Error'), ('unknown', 'Check remote outcome')
    ], default='draft', readonly=True, copy=False)
    error_message = fields.Text(readonly=True, copy=False)

    # Agent relationships
    agent_ids = fields.Many2many(
        'connect.elevenlabs_agent',
        'agent_knowledge_rel',
        'knowledge_id',
        'agent_id',
        string='Agents Using This Knowledge', copy=False
    )
    agent_count = fields.Integer(compute='_compute_agent_count', string='Number of Agents')

    connect_matches_remote_name = fields.Boolean(compute='_compute_connect_matches_remote_name')

    @api.depends('name', 'remote_name')
    def _compute_connect_matches_remote_name(self):
        for rec in self:
            rec.connect_matches_remote_name = rec.remote_name == rec.name

    @api.depends('agent_ids')
    def _compute_agent_count(self):
        for record in self:
            record.agent_count = len(record.agent_ids)

    @api.constrains('file_name')
    def _check_knowledge_file_format(self):
        allowed = ('.epub', '.pdf', '.docx', '.txt', '.html', '.md')
        for knowledge in self:
            if not knowledge.file_name or isinstance(knowledge.file_name, bool):
                continue
            if not knowledge.file_name.lower().endswith(allowed):
                raise ValidationError('Invalid file type. Allowed formats: .epub, .pdf, .docx, .txt, .html and .md')

    @api.constrains('parent_id')
    def _check_folder(self):
        for rec in self:
            seen = set()
            parent = rec
            while parent:
                if parent.id in seen:
                    raise ValidationError('A folder cannot contain itself.')
                seen.add(parent.id)
                parent = parent.parent_id
                if parent and parent.document_type != 'folder':
                    raise ValidationError('Select a folder as parent.')

    def write(self, vals):
        if {'document_type', 'file', 'file_name', 'url', 'text'} & vals.keys() and any(self.mapped('knowledge_id')):
            raise ValidationError('Create a copy to replace linked content.')
        return super().write(vals)

    def _client(self, owned=False):
        self.ensure_one()
        settings = self.env['connect.settings']
        settings._check_elevenlabs_admin()
        compat.check_access(self, 'write')
        if owned and not settings._elevenlabs_owned('document', self.knowledge_id):
            raise ValidationError('Only locally created documents can be modified remotely.')
        return settings._elevenlabs_api()

    def _folder(self):
        if self.parent_id and not self.parent_id.knowledge_id:
            raise ValidationError('Upload the parent folder first.')
        return self.parent_id.knowledge_id or None

    def _public_url(self):
        url = urlsplit(self.url or '')
        if url.scheme not in ('http', 'https') or not url.hostname or url.username or url.password:
            raise ValidationError('Use a public website URL without credentials.')
        return self.url

    def _sync_options(self):
        return {'enable_auto_sync': self.auto_sync, 'minimum_frequency_days': self.sync_days if self.auto_sync else None}

    def action_upload(self):
        client = self._client()
        if self.knowledge_id or self.state == 'unknown':
            raise ValidationError('Check the existing resource before uploading another copy.')
        body = {'name': self.name, 'parent_folder_id': self._folder()}
        operation = 'create_%s_document_route' % self.document_type
        if self.document_type == 'folder':
            operation = 'create_folder_route'
            body.update(self._sync_options())
        elif self.document_type == 'url':
            body.update(url=self._public_url(), **self._sync_options())
        elif self.document_type == 'text':
            if not self.text:
                raise ValidationError('Enter the document text.')
            body['text'] = self.text
        else:
            body['file'] = {'filename': self.file_name, 'data': self.with_context(bin_size=False).file}
        self.env['connect.settings']._elevenlabs_check_conflict(self)
        try:
            result = client.request(operation, body=body)
        except ProviderError as error:
            self.write({'state': 'unknown' if error.uncertain else 'error', 'error_message': str(error)})
            return notice(str(error), 'warning')
        self.write({'state': 'active', 'knowledge_id': result['id'], 'error_message': False,
                    'remote_name': self.name, 'created_at': fields.Datetime.now()})
        self.env['connect.settings']._elevenlabs_owned('document', self.knowledge_id, add=True)
        return notice('Document uploaded. Publish the agent to activate its links.')

    def action_update(self):
        client = self._client(owned=True)
        body = {'name': self.name}
        if self.document_type in ('url', 'folder'):
            body.update(self._sync_options())
        client.request('update_document_route', {'documentation_id': self.knowledge_id}, body=body)
        self.write({'remote_name': self.name, 'updated_at': fields.Datetime.now()})
        return notice('Remote document updated.')

    def action_refresh_url(self):
        self._client(owned=True).request('refresh_url_document_route', {'documentation_id': self.knowledge_id})
        return notice('URL refresh requested.')

    def action_move(self):
        self._client(owned=True).request('post_knowledge_base_move_route', {'document_id': self.knowledge_id},
                                         body={'move_to': self._folder()})
        return notice('Remote folder updated.')

    def action_crawl(self):
        client = self._client()
        if self.crawl_id:
            raise ValidationError('Check the existing crawl first.')
        url = self._public_url()
        for job in client.pages('list_crawl_jobs_route', 'crawl_jobs', query={'page_size': 100}):
            # An earlier request without an answer may have started this crawl.
            if (job['seed_url'].rstrip('/') == url.rstrip('/')
                    and job.get('status', 'queued') in ('queued', 'processing')):
                values = {'crawl_id': job['id'], 'crawl_info': display(job)}
                # This job does not settle an upload without an answer.
                if self.state != 'unknown' or 'create_crawl_job_route' in (self.error_message or ''):
                    values.update(error_message=False, state='draft' if self.state == 'unknown' else self.state)
                self.write(values)
                return notice('ElevenLabs is already crawling this site. No second crawl was started.', 'warning')
        if self.state == 'unknown':
            raise ValidationError('No running crawl found. Check the earlier request in ElevenLabs. '
                                  'Copy this document to send a new one.')
        self.env['connect.settings']._elevenlabs_check_conflict(self)
        try:
            result = client.request('create_crawl_job_route', body={
                'url': url, 'max_depth': self.crawl_depth, 'max_pages': self.crawl_pages,
                'parent_folder_id': self._folder(), **self._sync_options(),
            })
        except ProviderError as error:
            if not error.uncertain:
                raise
            # Agents can still use a document that is already linked.
            self.write({'state': self.state if self.knowledge_id else 'unknown', 'error_message': str(error)})
            return notice(str(error), 'warning')
        self.write({'crawl_id': result['id'], 'crawl_info': display(result), 'error_message': False})
        self.env['connect.settings']._elevenlabs_owned('crawl', self.crawl_id, add=True)
        return notice('Crawl submitted.')

    def action_crawl_status(self):
        try:
            result = self._client().request('get_crawl_job_route', {'crawl_job_id': self.crawl_id})
        except ProviderError as error:
            if error.status_code != 404:
                raise
            # ElevenLabs no longer lists this job. It must not block the next crawl either.
            self.crawl_id = False
            return notice('ElevenLabs no longer has this crawl. You can start another one.', 'warning')
        self.crawl_info = display(result)
        if result.get('status') in ('succeeded', 'failed', 'skipped', 'cancelled'):
            # A finished job must not block the next crawl of this site.
            self.crawl_id = False
        return True

    def action_cancel_crawl(self):
        if not self.env['connect.settings']._elevenlabs_owned('crawl', self.crawl_id):
            raise ValidationError('Select a crawl started from this database.')
        self._client().request('cancel_crawl_job_route', {'crawl_job_id': self.crawl_id})
        return notice('Crawl cancellation requested.')

    def action_index(self):
        result = self._client().request('rag_index_status', {'documentation_id': self.knowledge_id},
                                        body={'model': self.rag_model})
        self.rag_info = display(result)
        return True

    def action_indexes(self):
        result = self._client().request('get_rag_indexes', {'documentation_id': self.knowledge_id})
        self.rag_info = display(result['indexes'])
        return True

    def _dependencies(self, client):
        return list(client.pages('get_knowledge_base_dependent_agents', 'agents',
                                 path={'documentation_id': self.knowledge_id}, query={'dependent_type': 'all'}))

    def action_dependencies(self):
        deps = self._dependencies(self._client())
        self.dependencies = '\n'.join(row.get('name') or row.get('id') or 'Restricted agent' for row in deps)
        if not deps:
            self.dependencies = 'No dependent agents'
        return True

    def action_delete_remote(self):
        client = self._client(owned=True)
        in_use = 'Remove local and remote dependencies before deleting this document.'
        if self.agent_ids:
            raise ValidationError(in_use)
        try:
            if self._dependencies(client):
                raise ValidationError(in_use)
            if self.document_type == 'folder':
                children = client.request('get_knowledge_base_list_route', query={
                    'parent_folder_id': self.knowledge_id, 'page_size': 1})
                if children['documents']:
                    raise ValidationError('Move the contents before deleting a folder.')
            self.env['connect.settings']._elevenlabs_check_conflict()
            client.request('delete_knowledge_base_document', {'documentation_id': self.knowledge_id})
        except ProviderError as error:
            # Already deleted in ElevenLabs. Release the local link.
            if error.status_code != 404:
                raise
        self.env['connect.settings']._elevenlabs_owned('document', self.knowledge_id, remove=True)
        self.write({'state': 'draft', 'knowledge_id': False, 'remote_name': False, 'dependencies': False})
        return notice('Remote document removed. Local draft retained.')

    @api.model
    def sync_with_elevenlabs(self, page_size=100, search_term=None):
        self.env['connect.settings']._check_elevenlabs_admin()
        compat.check_access(self, 'create')
        compat.check_access(self, 'write')
        client = self.env['connect.settings']._elevenlabs_api()
        known = {doc.knowledge_id: doc for doc in self.search([('knowledge_id', '!=', False)])}
        query = {'page_size': page_size, 'show_only_owned_documents': False}
        if search_term:
            query['search'] = search_term
        created = total = 0
        parents = {}
        for item in client.pages('get_knowledge_base_list_route', 'documents', query=query):
            uid, kind = item['id'], item['type']
            if kind not in ('text', 'url', 'file', 'folder'):
                continue
            total += 1
            doc = known.get(uid)
            vals = {
                'remote_name': item['name'], 'document_type': kind,
                'document_size': (item.get('metadata') or {}).get('size_bytes') or 0,
                'updated_at': fields.Datetime.now(), 'state': 'active', 'error_message': False,
            }
            if not doc or not doc.remote_name or doc.name == doc.remote_name:
                vals['name'] = item['name']
            if doc:
                super(ElevenlabsKnowledge, doc).write(vals)
            else:
                created += 1
                known[uid] = self.create(dict(vals, knowledge_id=uid, created_at=fields.Datetime.now(),
                                              url=item.get('url') or False))
            if 'folder_parent_id' in item:
                parents[uid] = item['folder_parent_id']
        moved = []
        for uid, parent in parents.items():
            if not parent or parent in known:
                folder = known[parent] if parent else self.browse()
                if known[uid].parent_id != folder:
                    moved.append((known[uid], folder))
        # Detach first. Folders that swapped places must not look like a cycle.
        for doc, _folder in moved:
            doc.parent_id = False
        for doc, folder in moved:
            if folder:
                doc.parent_id = folder
        return {'synced_count': created, 'total_found': total}

    def action_view_agents(self):
        """Action to view agents using this knowledge base document"""
        self.ensure_one()
        return {
            'name': f'Agents using "{self.name}"',
            'type': 'ir.actions.act_window',
            'res_model': 'connect.elevenlabs_agent',
            'view_mode': 'tree,form' if release.version_info[0] >= 18 else 'tree,form',
            'domain': [('knowledge_base', 'in', [self.id])],
            'context': {'default_knowledge_base': [(6, 0, [self.id])]}
        }

    def get_agents_using_document(self):
        """Get all agents that use this knowledge base document"""
        agents = self.env['connect.elevenlabs_agent'].search([
            ('knowledge_base', 'in', [self.id])
        ])
        return agents

    def add_to_agent(self, agent_id):
        """Add this knowledge document to an agent"""
        self.ensure_one()
        agent = self.env['connect.elevenlabs_agent'].browse(agent_id)
        if not agent.exists():
            raise ValidationError(f'Agent with ID {agent_id} not found')

        if self.id not in agent.knowledge_base.ids:
            agent.add_knowledge_documents(self.id)
            return True

        return False

    def remove_from_agent(self, agent_id):
        """Remove this knowledge document from an agent"""
        self.ensure_one()
        agent = self.env['connect.elevenlabs_agent'].browse(agent_id)
        if not agent.exists():
            raise ValidationError(f'Agent with ID {agent_id} not found')

        if self.id in agent.knowledge_base.ids:
            agent.remove_knowledge_documents(self.id)
            return True

        return False

    def add_to_agents(self, agent_ids):
        """Add this knowledge document to multiple agents"""
        self.ensure_one()
        if not agent_ids:
            return False

        # Convert to list if single ID
        if isinstance(agent_ids, int):
            agent_ids = [agent_ids]

        success_count = 0
        for agent_id in agent_ids:
            if self.add_to_agent(agent_id):
                success_count += 1

        return success_count > 0

    def remove_from_agents(self, agent_ids):
        """Remove this knowledge document from multiple agents"""
        self.ensure_one()
        if not agent_ids:
            return False

        # Convert to list if single ID
        if isinstance(agent_ids, int):
            agent_ids = [agent_ids]

        success_count = 0
        for agent_id in agent_ids:
            if self.remove_from_agent(agent_id):
                success_count += 1

        return success_count > 0
