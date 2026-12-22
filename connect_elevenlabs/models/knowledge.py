import base64
import io
import logging

from odoo import api, fields, models, release
from odoo.exceptions import ValidationError

logger = logging.getLogger(__name__)


class ElevenlabsKnowledge(models.Model):
    _name = 'connect.elevenlabs_knowledge'
    _description = 'ElevenLabs Knowledge Base Document'

    name = fields.Char(required=True)
    knowledge_id = fields.Char(copy=False)
    document_type = fields.Selection(selection=[('url', 'URL'), ('file', 'File'), ('text', 'Text')], required=True,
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
    force_delete = fields.Boolean(default=False, copy=False, help="Force delete even if used by agents")

    # Status tracking
    state = fields.Selection([
        ('draft', 'Draft'),
        ('creating', 'Creating'),
        ('active', 'Active'),
        ('error', 'Error')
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
            if not knowledge.file_name.endswith(allowed):
                raise ValidationError('Invalid file type. Allowed formats: .epub, .pdf, .docx, .txt, .html and .md')

    @api.model_create_multi
    def create(self, vals_list):
        res = super().create(vals_list)
        for rec in res:
            if not self.env.context.get('skip_elevenlabs'):
                rec._create_elevenlabs_knowledge_base()
        return res

    def _check_document_access(self, operation):
        if release.version_info[0] >= 18:
            self.check_access(operation)
        else:
            self.check_access_rights(operation)
            self.check_access_rule(operation)

    def write(self, vals):
        self._check_document_access('write')
        if {'document_type', 'file', 'file_name', 'url', 'text'} & vals.keys():
            if any(self.mapped('knowledge_id')):
                raise ValidationError(
                    'Create a new document to replace the content of a linked document.')
        sync = not self.env.context.get('skip_elevenlabs')
        previous = {doc.id: doc.agent_ids for doc in self} if sync and 'agent_ids' in vals else {}
        result = super().write(vals)
        affected = self.env['connect.elevenlabs_agent']
        for doc in self:
            if sync and 'name' in vals and doc.knowledge_id and doc.state == 'active':
                doc._update_document_name(vals['name'])
            if doc.id in previous:
                affected |= (doc.agent_ids - previous[doc.id]) | (previous[doc.id] - doc.agent_ids)
        for agent in affected:
            agent.with_context(sync_knowledge_links=True).update_elevenlabs_agent()
        return result

    def unlink(self):
        self._check_document_access('unlink')
        for rec in self:
            rec._delete_elevenlabs_knowledge_base()
        return super().unlink()

    def _create_elevenlabs_knowledge_base(self):
        """Create knowledge base document with enhanced error handling"""
        self.ensure_one()
        if self.knowledge_id:
            raise ValidationError('This document already exists in ElevenLabs.')
        self.write({'state': 'creating', 'error_message': False})

        try:
            client = self.env['connect.settings'].get_elevenlabs_client()
            if self.document_type == 'url':
                knowledge_base = client.conversational_ai.knowledge_base.documents.create_from_url(
                    name=self.name,
                    url=self.url,
                )
            elif self.document_type == 'text':
                knowledge_base = client.conversational_ai.knowledge_base.documents.create_from_text(
                    name=self.name,
                    text=self.text
                )
            else:
                file_bytes = base64.b64decode(self.file)
                file = io.BytesIO(file_bytes)
                file.name = self.file_name
                knowledge_base = client.conversational_ai.knowledge_base.documents.create_from_file(
                    name=self.name,
                    file=file
                )

            if knowledge_base:
                self.with_context(skip_elevenlabs=True).write({
                    'knowledge_id': knowledge_base.id,
                    'state': 'active',
                    'created_at': fields.Datetime.now(),
                    'updated_at': fields.Datetime.now()
                })
                logger.info('Created ElevenLabs knowledge document %s', knowledge_base.id)
            else:
                self.write({'state': 'error', 'error_message': 'Failed to create document - no response from API'})
                return False

        except Exception as e:
            error_msg = f'Error creating knowledge base document: {str(e)}'
            logger.error(error_msg)
            self.write({'state': 'error', 'error_message': error_msg})
            return False

        # Creation succeeded. An agent update failure must never send Retry
        # Creation back to ElevenLabs for a duplicate document.
        for agent in self.agent_ids:
            try:
                agent.update_elevenlabs_agent()
            except Exception:
                logger.warning('Could not link knowledge to agent %s', agent.id, exc_info=True)
                self.error_message = 'Document uploaded. Sync the linked agents again.'
        return True

    def _delete_elevenlabs_knowledge_base(self):
        """Delete knowledge base document with enhanced error handling and force option"""
        if self.knowledge_id:
            try:
                client = self.env['connect.settings'].get_elevenlabs_client()
                client.conversational_ai.knowledge_base.documents.delete(
                    documentation_id=self.knowledge_id,
                    force=self.force_delete
                )
                logger.info(f'Successfully deleted knowledge base document: {self.name} (ID: {self.knowledge_id})')
            except Exception as e:
                if getattr(e, 'status_code', None) == 404:
                    return
                raise ValidationError(f'Could not delete the ElevenLabs document: {e}') from e

    def _update_document_name(self, new_name):
        """Update the document name using the latest API"""
        if not self.knowledge_id:
            raise ValidationError('Cannot update document: not yet created in ElevenLabs')

        try:
            client = self.env['connect.settings'].get_elevenlabs_client()
            client.conversational_ai.knowledge_base.documents.update(
                documentation_id=self.knowledge_id,
                name=new_name
            )
            self.with_context(skip_elevenlabs=True).write({
                'updated_at': fields.Datetime.now()
            })
            logger.info(f'Successfully updated document name to: {new_name} (ID: {self.knowledge_id})')
            return True

        except Exception as e:
            error_msg = f'Error updating document name: {str(e)}'
            logger.error(error_msg)
            raise ValidationError(error_msg)

    @api.model
    def sync_with_elevenlabs(self, page_size=30, search_term=None):
        """Sync local records with ElevenLabs knowledge base using the list API"""
        self._check_document_access('create')
        self._check_document_access('write')
        api = self.env['connect.settings'].get_elevenlabs_client().conversational_ai.knowledge_base
        synced_count = total = 0
        cursor = None
        seen = set()
        while True:
            response = api.list(page_size=page_size, search=search_term,
                                show_only_owned_documents=True, cursor=cursor)
            for doc in response.documents:
                if doc.type not in ('file', 'url', 'text'):
                    continue
                total += 1
                existing = self.search([('knowledge_id', '=', doc.id)], limit=1)
                vals = {
                    'name': doc.name,
                    'document_size': doc.metadata.size_bytes,
                    'updated_at': fields.Datetime.now(),
                    'state': 'active',
                    'error_message': False,
                }
                if existing:
                    # Repair the type of legacy imports without sending content.
                    existing._check_document_access('write')
                    super(ElevenlabsKnowledge, existing).write(dict(vals, document_type=doc.type))
                else:
                    self.with_context(skip_elevenlabs=True).create(dict(
                        vals, knowledge_id=doc.id, document_type=doc.type,
                        created_at=fields.Datetime.now(),
                        url=getattr(doc, 'url', False),
                    ))
                    synced_count += 1
            if not response.has_more:
                break
            cursor = response.next_cursor
            if not cursor or cursor in seen:
                raise ValidationError('ElevenLabs did not return a new page cursor.')
            seen.add(cursor)
        return {'synced_count': synced_count, 'total_found': total}

    def action_retry_creation(self):
        """Retry creating the knowledge base document"""
        if self.state == 'error':
            return self._create_elevenlabs_knowledge_base()
        else:
            raise ValidationError('Document is not in error state')



    def action_view_agents(self):
        """Action to view agents using this knowledge base document"""
        self.ensure_one()
        return {
            'name': f'Agents using "{self.name}"',
            'type': 'ir.actions.act_window',
            'res_model': 'connect.elevenlabs_agent',
            'view_mode': 'list,form' if release.version_info[0] >= 18 else 'tree,form',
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
            logger.info(f'Added knowledge document "{self.name}" to agent "{agent.name}"')
            return True

        logger.info(f'Knowledge document "{self.name}" already linked to agent "{agent.name}"')
        return False

    def remove_from_agent(self, agent_id):
        """Remove this knowledge document from an agent"""
        self.ensure_one()
        agent = self.env['connect.elevenlabs_agent'].browse(agent_id)
        if not agent.exists():
            raise ValidationError(f'Agent with ID {agent_id} not found')

        if self.id in agent.knowledge_base.ids:
            agent.remove_knowledge_documents(self.id)
            logger.info(f'Removed knowledge document "{self.name}" from agent "{agent.name}"')
            return True

        logger.info(f'Knowledge document "{self.name}" not linked to agent "{agent.name}"')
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
