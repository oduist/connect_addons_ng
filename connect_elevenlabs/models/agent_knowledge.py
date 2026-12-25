from odoo import fields, models
from odoo.exceptions import ValidationError

from .conversation import display
from .settings import ADMIN


class ElevenlabsAgent(models.Model):
    _inherit = 'connect.elevenlabs_agent'

    knowledge_base = fields.Many2many(
        'connect.elevenlabs_knowledge',
        'agent_knowledge_rel',
        'agent_id',
        'knowledge_id',
        string='Knowledge Base Documents'
    )

    retrieval_query = fields.Char(groups=ADMIN, copy=False)
    retrieval_strategy = fields.Selection([('semantic', 'Semantic'), ('keyword', 'Keyword')],
                                           groups=ADMIN, default='semantic')
    retrieval_results = fields.Text(groups=ADMIN, copy=False, readonly=True)

    def action_test_retrieval(self):
        self.ensure_one()
        client = self.env['connect.settings']._elevenlabs_api()
        if not self.retrieval_query or not self.agent_uid:
            raise ValidationError('Select a published agent and enter a search query.')
        data = client.request('query_agent_knowledge_base_rag_route', {'agent_id': self.agent_uid},
                              query={'branch_id': self.branch_id or None}, body={
                                  'strategy': self.retrieval_strategy, 'query': self.retrieval_query,
                                  'use_agent_defaults': True,
                              })
        self.retrieval_results = display(data.get('chunks') or data)
        return True

    def _compute_prompt_config(self):
        """Override to include knowledge base in agent prompt configuration"""
        prompt_dict = super()._compute_prompt_config()
        # Do not clear remote-only knowledge on unrelated agent updates.
        if self.knowledge_base or self.env.context.get('sync_knowledge_links'):
            prompt_dict['knowledge_base'] = [{
                "type": doc.document_type,
                "name": doc.name,
                "id": doc.knowledge_id,
            } for doc in self.knowledge_base if doc.knowledge_id and doc.state == 'active']
        return prompt_dict

    def add_knowledge_documents(self, knowledge_ids):
        """Add knowledge documents to this agent"""
        self.ensure_one()
        if not knowledge_ids:
            return False

        # Convert to list if single ID
        if isinstance(knowledge_ids, int):
            knowledge_ids = [knowledge_ids]

        # Add knowledge documents
        self.write({'knowledge_base': [(4, kid) for kid in knowledge_ids]})

        return True

    def remove_knowledge_documents(self, knowledge_ids):
        """Remove knowledge documents from this agent"""
        self.ensure_one()
        if not knowledge_ids:
            return False

        # Convert to list if single ID
        if isinstance(knowledge_ids, int):
            knowledge_ids = [knowledge_ids]

        # Remove knowledge documents
        self.write({'knowledge_base': [(3, kid) for kid in knowledge_ids]})

        return True

    def clear_knowledge_base(self):
        """Remove all knowledge documents from this agent"""
        self.ensure_one()
        self.write({'knowledge_base': [(5, 0, 0)]})

        return True
