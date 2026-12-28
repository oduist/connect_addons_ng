import base64
from unittest.mock import patch

from psycopg2.extensions import TransactionRollbackError

from odoo.exceptions import AccessError, ValidationError
from odoo.tests import TransactionCase, new_test_user, tagged
from odoo.tools.binary import BinaryBytes

from ..api.client import ProviderError


@tagged('post_install', '-at_install')
class TestKnowledge(TransactionCase):
    def setUp(self):
        super().setUp()
        self.docs = self.env['connect.elevenlabs_knowledge']
        client = patch.object(type(self.env['connect.settings']), '_elevenlabs_api')
        self.client = client.start()
        self.addCleanup(client.stop)
        self.remote = self.client.return_value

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
        clone = doc.copy()
        self.assertFalse(clone.knowledge_id)
        self.remote.request.assert_not_called()
        self.remote.request.return_value = {'id': 'doc2'}
        clone.action_upload()
        self.assertEqual(clone.knowledge_id, 'doc2')
        self.assertEqual(doc.knowledge_id, 'doc1')
        self.remote.request.assert_called_once_with('create_text_document_route', body={
            'name': clone.name, 'text': 'Test', 'parent_folder_id': None})

    def test_file_upload_preserves_original_content(self):
        self.remote.request.return_value = {'id': 'doc-file'}
        data = b'Quarterly update\n'
        doc = self.docs.create({
            'name': 'Notes', 'document_type': 'file',
            'file_name': 'notes.txt', 'file': BinaryBytes(data),
        })
        doc.action_upload()
        self.assertEqual(doc.knowledge_id, 'doc-file')
        self.remote.request.assert_called_once_with('create_file_document_route', body={
            'name': 'Notes', 'parent_folder_id': None,
            'file': {'filename': 'notes.txt', 'data': base64.b64encode(data).decode('ascii')},
        })

    def test_paginated_sync_preserves_local_description(self):
        doc = self._active()
        self.remote.pages.return_value = [
            {'id': 'doc1', 'name': 'Updated', 'type': 'text', 'metadata': {'size_bytes': 23}},
            {'id': 'doc2', 'name': 'Manual', 'type': 'file', 'metadata': {'size_bytes': 23}, 'folder_parent_id': 'f'},
            {'id': 'f', 'name': 'Folder', 'type': 'folder'},
        ]
        self.assertEqual(self.docs.sync_with_elevenlabs(), {'synced_count': 2, 'total_found': 3})
        self.assertEqual(self.docs.sync_with_elevenlabs(), {'synced_count': 0, 'total_found': 3})
        self.assertEqual(doc.description, 'Preserve me')
        self.assertEqual(doc.name, 'Updated')
        manual = self.docs.search([('knowledge_id', '=', 'doc2')])
        self.assertEqual(manual.parent_id.knowledge_id, 'f')
        self.assertEqual((manual.document_type, manual.document_size), ('file', 23))
        self.remote.request.assert_not_called()

    def test_external_document_is_local_only(self):
        doc = self._active()
        with self.assertRaises(ValidationError):
            doc.action_delete_remote()
        doc.unlink()
        self.assertFalse(doc.exists())
        self.remote.request.assert_not_called()

    def test_document_deleted_in_elevenlabs_can_be_released(self):
        doc = self.docs.create({'name': 'Notes', 'document_type': 'text', 'text': 'Test'})
        self.remote.request.return_value = {'id': 'gone'}
        doc.action_upload()
        self.remote.pages.side_effect = ProviderError('get_knowledge_base_dependent_agents', 503)
        with self.assertRaises(ProviderError):
            doc.action_delete_remote()
        self.assertEqual(doc.knowledge_id, 'gone')
        self.remote.pages.side_effect = ProviderError('get_knowledge_base_dependent_agents', 404)
        doc.action_delete_remote()
        self.assertFalse(doc.knowledge_id)
        self.assertEqual(doc.state, 'draft')

    def test_sync_accepts_folders_that_swapped_places(self):
        outer, inner = self.docs.create([
            {'name': uid, 'knowledge_id': uid, 'document_type': 'folder', 'state': 'active'} for uid in ('f1', 'f2')])
        inner.parent_id = outer
        self.remote.pages.return_value = [
            {'id': 'f1', 'name': 'f1', 'type': 'folder', 'folder_parent_id': 'f2'},
            {'id': 'f2', 'name': 'f2', 'type': 'folder', 'folder_parent_id': None},
        ]
        self.docs.sync_with_elevenlabs()
        self.assertEqual(outer.parent_id, inner)
        self.assertFalse(inner.parent_id)

    def test_unconfirmed_crawl_keeps_linked_document_publishable(self):
        doc = self.docs.create({'name': 'Site', 'knowledge_id': 'site', 'state': 'active',
                                'document_type': 'url', 'url': 'https://example.com'})
        self.remote.request.side_effect = ProviderError('create_crawl_job_route')
        doc.action_crawl()
        self.assertEqual(doc.state, 'active')
        self.assertTrue(doc.error_message)
        # The first request started a job after all. An import must not hide that.
        self.remote.pages.return_value = [{'id': 'site', 'name': 'Site', 'type': 'url'}]
        self.docs.sync_with_elevenlabs()
        self.remote.pages.return_value = [
            {'id': 'old', 'seed_url': 'https://example.com', 'status': 'succeeded'},
            {'id': 'running', 'seed_url': 'https://example.com/', 'status': 'processing'}]
        doc.action_crawl()
        self.assertEqual(doc.crawl_id, 'running')
        self.assertFalse(doc.error_message)
        self.remote.request.assert_called_once()

    def test_unconfirmed_crawl_of_a_draft_is_found_again(self):
        doc = self.docs.create({'name': 'Site', 'document_type': 'url', 'url': 'https://example.com'})
        self.remote.request.side_effect = ProviderError('create_crawl_job_route')
        doc.action_crawl()
        self.assertEqual(doc.state, 'unknown')
        self.remote.pages.return_value = []
        with self.assertRaises(ValidationError):
            doc.action_crawl()
        self.remote.pages.return_value = [
            {'id': 'running', 'seed_url': 'https://example.com', 'status': 'queued'}]
        doc.action_crawl()
        self.assertEqual(doc.crawl_id, 'running')
        self.assertEqual(doc.state, 'draft')
        self.assertFalse(doc.error_message)
        self.remote.request.assert_called_once()

    def test_running_crawl_does_not_settle_an_unconfirmed_upload(self):
        doc = self.docs.create({'name': 'Site', 'document_type': 'url', 'url': 'https://example.com'})
        self.remote.request.side_effect = ProviderError('create_url_document_route')
        doc.action_upload()
        self.remote.pages.return_value = [
            {'id': 'running', 'seed_url': 'https://example.com', 'status': 'queued'}]
        doc.action_crawl()
        self.assertEqual((doc.crawl_id, doc.state), ('running', 'unknown'))
        self.assertTrue(doc.error_message)

    def test_crawl_missing_in_elevenlabs_is_released(self):
        doc = self.docs.create({'name': 'Site', 'document_type': 'url', 'url': 'https://example.com',
                                'crawl_id': 'gone'})
        self.remote.request.side_effect = ProviderError('get_crawl_job_route', 503)
        with self.assertRaises(ProviderError):
            doc.action_crawl_status()
        self.assertEqual(doc.crawl_id, 'gone')
        self.remote.request.side_effect = ProviderError('get_crawl_job_route', 404)
        doc.action_crawl_status()
        self.assertFalse(doc.crawl_id)

    def test_database_conflict_is_found_before_a_document_is_sent(self):
        text = self.docs.create({'name': 'Notes', 'document_type': 'text', 'text': 'Test'})
        site = self.docs.create({'name': 'Site', 'document_type': 'url', 'url': 'https://example.com'})
        self.remote.pages.return_value = []
        with patch.object(type(self.env['connect.settings']), '_elevenlabs_check_conflict', autospec=True,
                          side_effect=TransactionRollbackError()):
            for action in (text.action_upload, site.action_crawl):
                with self.assertRaises(TransactionRollbackError):
                    action()
        self.remote.request.assert_not_called()
        self.remote.request.return_value = {'id': 'doc_new'}
        text.action_upload()
        self.assertEqual(text.knowledge_id, 'doc_new')

    def test_leftover_message_does_not_block_a_crawl(self):
        doc = self.docs.create({'name': 'Site', 'knowledge_id': 'site', 'state': 'active', 'document_type': 'url',
                                'url': 'https://example.com', 'error_message': 'Sync the linked agents again.'})
        self.remote.request.return_value = {'id': 'crawl1', 'status': 'queued'}
        doc.action_crawl()
        self.assertEqual(doc.crawl_id, 'crawl1')
        self.assertFalse(doc.error_message)

    def test_finished_crawl_allows_another_one(self):
        doc = self.docs.create({'name': 'Site', 'document_type': 'url', 'url': 'https://example.com'})
        self.remote.request.return_value = {'id': 'crawl1', 'status': 'queued'}
        doc.action_crawl()
        self.remote.request.return_value = {'id': 'crawl1', 'status': 'processing'}
        doc.action_crawl_status()
        with self.assertRaises(ValidationError):
            doc.action_crawl()
        self.remote.request.return_value = {'id': 'crawl1', 'status': 'failed'}
        doc.action_crawl_status()
        self.assertIn('failed', doc.crawl_info)
        self.remote.request.return_value = {'id': 'crawl2', 'status': 'queued'}
        doc.action_crawl()
        self.assertEqual(doc.crawl_id, 'crawl2')

    def test_rag_query_and_dependencies(self):
        doc = self.docs.create({'name': 'Notes', 'document_type': 'text', 'text': 'Open at noon'})
        self.remote.request.return_value = {'id': 'notes'}
        doc.action_upload()
        self.remote.pages.return_value = [{'id': 'agent_notes', 'name': 'Reception'}]
        doc.action_dependencies()
        self.assertIn('Reception', doc.dependencies)
        with self.assertRaises(ValidationError):
            doc.action_delete_remote()
        agent = self.env['connect.elevenlabs_agent'].create({
            'name': 'Reception', 'agent_uid': 'agent_notes', 'retrieval_query': 'Hours?'})
        self.remote.request.return_value = {'chunks': [{'text': 'Open at noon', 'vector_distance': 0.1}]}
        agent.action_test_retrieval()
        self.assertIn('Open at noon', agent.retrieval_results)
        self.assertEqual(self.remote.request.call_args.args[0], 'query_agent_knowledge_base_rag_route')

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
