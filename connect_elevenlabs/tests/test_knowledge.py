from types import SimpleNamespace
from unittest.mock import patch

from odoo.exceptions import AccessError, ValidationError
from odoo.tests import TransactionCase, new_test_user, tagged
from odoo.tools.binary import BinaryBytes


@tagged('post_install', '-at_install')
class TestKnowledge(TransactionCase):
    def setUp(self):
        super().setUp()
        self.docs = self.env['connect.elevenlabs_knowledge']
        client = patch.object(type(self.env['connect.settings']), 'get_elevenlabs_client')
        self.client = client.start()
        self.addCleanup(client.stop)
        self.remote = self.client.return_value.conversational_ai.knowledge_base

    def _active(self):
        return self.docs.with_context(skip_elevenlabs=True).create({
            'name': 'Notes', 'knowledge_id': 'doc1', 'state': 'active',
            'document_type': 'text', 'text': 'Test', 'description': 'Preserve me',
        }).with_context(skip_elevenlabs=False)

    def test_read_only_user_cannot_change_remote_documents(self):
        user = new_test_user(self.env, login='knowledge_reader', groups='connect.group_user')
        doc = self._active().with_user(user)
        self.assertEqual(doc.name, 'Notes')
        with self.assertRaises(AccessError):
            doc.unlink()
        with self.assertRaises(AccessError):
            doc.write({'name': 'Other'})
        with self.assertRaises(AccessError):
            doc.sync_with_elevenlabs()
        self.client.assert_not_called()

    def test_copy_and_content_do_not_share_remote_identity(self):
        doc = self._active()
        with self.assertRaises(ValidationError):
            doc.with_context(skip_elevenlabs=True).write({'text': 'Replacement'})
        self.remote.documents.create_from_text.return_value.id = 'doc2'
        clone = doc.copy()
        self.assertEqual(clone.knowledge_id, 'doc2')
        self.assertEqual(doc.knowledge_id, 'doc1')
        self.remote.documents.create_from_text.assert_called_once()

    def test_file_upload_preserves_original_content(self):
        self.remote.documents.create_from_file.return_value.id = 'doc-file'
        data = b'Quarterly update\n'
        doc = self.docs.create({
            'name': 'Notes', 'document_type': 'file',
            'file_name': 'notes.txt', 'file': BinaryBytes(data),
        })
        self.assertEqual(doc.knowledge_id, 'doc-file')
        uploaded = self.remote.documents.create_from_file.call_args.kwargs['file']
        self.assertEqual((uploaded.name, uploaded.getvalue()), ('notes.txt', data))

    def test_paginated_sync_preserves_local_description(self):
        doc = self._active()
        metadata = SimpleNamespace(size_bytes=23)
        self.remote.list.side_effect = [
            SimpleNamespace(has_more=True, next_cursor='p2', documents=[
                SimpleNamespace(id='doc1', name='Updated', type='text', metadata=metadata),
                SimpleNamespace(type='folder'),
            ]),
            SimpleNamespace(has_more=False, documents=[
                SimpleNamespace(id='doc2', name='Manual', type='file', metadata=metadata),
            ]),
        ]
        self.assertEqual(self.docs.sync_with_elevenlabs(), {'synced_count': 1, 'total_found': 2})
        self.assertEqual(self.remote.list.call_args.kwargs['cursor'], 'p2')
        self.assertEqual(doc.description, 'Preserve me')
        self.assertEqual(doc.name, 'Updated')
        manual = self.docs.search([('knowledge_id', '=', 'doc2')])
        self.assertEqual((manual.document_type, manual.document_size), ('file', 23))
        self.remote.documents.update.assert_not_called()

    def test_missing_remote_document_can_be_removed(self):
        doc = self._active()
        missing = Exception('not found')
        missing.status_code = 404
        self.remote.documents.delete.side_effect = missing
        doc.unlink()
        self.assertFalse(doc.exists())

    def test_unrelated_agent_update_keeps_remote_knowledge(self):
        agent = self.env['connect.elevenlabs_agent'].new({'prompt': 'Hello'})
        self.assertNotIn('knowledge_base', agent._compute_prompt_config())
        cleared = agent.with_context(sync_knowledge_links=True)._compute_prompt_config()
        self.assertEqual(cleared['knowledge_base'], [])
        doc = self._active()
        agent.knowledge_base = doc
        self.assertEqual(agent._compute_prompt_config()['knowledge_base'], [
            {'id': 'doc1', 'type': 'text', 'name': 'Notes'},
        ])
        self.client.assert_not_called()
