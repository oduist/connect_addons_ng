from datetime import timedelta
from unittest.mock import patch

from odoo import fields
from odoo.exceptions import AccessError, ValidationError
from odoo.tests import tagged

from ..models.settings import Settings
from .test_ai_assistant import TelnyxAssistantCommon


@tagged('post_install', '-at_install')
class TestTelnyxKnowledge(TelnyxAssistantCommon):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.Article = cls.env['connect.telnyx.knowledge_article']
        cls.lang = cls.env.ref('base.lang_en')
        cls.assistant.write({'knowledge_enabled': True, 'default_lang': cls.lang.id, 'language_mode': 'fixed'})
        cls.call = cls.env['connect.call'].create({
            'caller': '+12025550129', 'called': '+12025550112', 'direction': 'incoming',
            'status': 'in-progress', 'routing_company_id': cls.env.company.id,
            'telnyx_ai_assistant': cls.assistant.id,
        })
        cls.sid = 'test-knowledge-leg'
        cls.env['connect.channel'].create({'sid': cls.sid, 'call': cls.call.id})
        cls.values = {
            'name': 'What does the brake inspection cover?', 'answer': 'We check the pads and cables.',
            'keywords': 'workshop service', 'assistant_id': cls.assistant.id,
            'company_id': cls.env.company.id, 'lang_id': cls.lang.id,
        }
        cls.article = cls.Article.create(cls.values)

    def _find(self, query='brake inspection'):
        return self.assistant._execute_tool('search_approved_answers', {'query': query}, self.sid)

    def test_phone_match_reflects_pending_contact_changes(self):
        country = self.env.ref('base.uk')
        number = '+447700900936'
        first, second = self.env['res.partner'].create([
            {'name': 'First buyer', 'phone': number, 'country_id': country.id},
            {'name': 'Second buyer', 'country_id': country.id},
        ])
        match = self.assistant._strict_partner_match
        self.assertEqual(match(number, self.env.company), (first, 1))
        second.phone = number
        self.assertEqual(match(number, self.env.company)[1], 2)
        first.phone = False
        self.assertEqual(match(number, self.env.company), (second, 1))

    def test_short_caller_id_matches_nobody(self):
        for caller in ('1', '10', ' 7 '):
            self.assertEqual(self.assistant._strict_partner_match(caller, self.env.company),
                             (self.env['res.partner'], 0))
            self.assertFalse(self.env['connect.call']._telnyx_scoped_partner(caller, self.env.company))

    def test_reassigned_number_does_not_select_another_customers_language(self):
        first, second = self.env['res.partner'].create([
            {'name': 'Original customer', 'phone': self.call.caller}, {'name': 'New subscriber'}])
        self.call.partner = first
        first.phone = False
        second.phone = self.call.caller
        self.assertEqual(self.assistant._strict_partner_match(self.call.caller, self.env.company), (second, 1))
        with patch.object(type(self.assistant), '_language_values',
                          return_value={'conversation_language': 'en-US'}) as language:
            self.assertTrue(self._find()['ok'])
        self.assertFalse(language.call_args.args[0])

    def test_only_published_answers_are_available_and_edits_require_approval(self):
        self.assertEqual(self._find()['answers'], [])
        self.article.action_publish()
        found = self._find('workshop')['answers']
        self.assertEqual(found, [{'question': self.article.name, 'answer': self.article.answer}])
        self.assertFalse(self._find('unrelated')['answers'])
        self.article.answer = 'We also inspect the rotor.'
        self.assertFalse(self.article.approved_by)
        self.assertFalse(self._find()['answers'])
        self.article.action_publish()
        self.assertEqual(self._find('rotor')['answers'][0]['answer'], self.article.answer)
        self.article.action_withdraw()
        self.assertFalse(self._find('rotor')['answers'])

    def test_words_with_combining_marks_are_found(self):
        for title, query in (
            ('हिन्दी सेवा का समय', 'हिन्दी, सेवा'),
            ('தமிழ் சேவை', 'சேவை?'),
            ('Straße und Café', 'STRASSE café'),
        ):
            with self.subTest(query=query):
                self.article.write({'name': title, 'keywords': False})
                self.article.action_publish()
                self.assertEqual([row['question'] for row in self._find(query)['answers']], [title])

    def test_unanswered_employee_does_not_end_the_callers_knowledge_search(self):
        self.article.action_publish()
        employee = self._create_web_phone_user('kb_fallback')
        self.assistant.write({'manager': employee.id, 'record_calls': True})
        employee.write({'telnyx_no_answer_action': 'ai_assistant', 'telnyx_fallback_assistant': self.assistant.id})
        self.call.write({'telnyx_call_sid': self.sid, 'telnyx_ai_assistant': False})
        root = self.call.channels
        root.write({'status': 'in-progress', 'technical_direction': 'inbound',
                    'caller': self.call.caller, 'called': self.call.called})
        self.call._on_telnyx_call_status({
            'CallSid': 'unanswered-employee', 'ParentCallSid': self.sid,
            'Direction': 'outbound-dial', 'CallStatus': 'no-answer',
            'From': self.call.caller, 'To': 'sip:employee@example.test'})
        response = employee._telnyx_on_call_action(employee.id, {
            'CallSid': self.sid, 'CallStatus': 'in-progress', 'Caller': self.call.caller,
            'DialCallSid': 'unanswered-employee', 'DialCallStatus': 'no-answer'})
        self.assertIn('<AIAssistant', response)
        self.assertEqual(root.status, 'in-progress')
        self.assertEqual(self.assistant._voice_tool_call(self.sid), self.call)
        self.assertEqual(self._find()['answers'][0]['answer'], self.article.answer)
        root.status = 'completed'
        self.assertFalse(self._find()['ok'])

    def test_expiry_duplicate_and_draft_default(self):
        self.article.action_publish()
        copy = self.article.with_context(default_state='published').copy()
        self.assertEqual(copy.state, 'draft')
        self.assertFalse(copy.approved_at)
        with self.assertRaises(AccessError):
            copy.state = 'published'
        self.article.expires_at = fields.Datetime.now() - timedelta(minutes=2)
        with self.assertRaises(ValidationError):
            self.article.action_publish()
        self.assertFalse(self._find()['answers'])

    def test_scope_and_language_are_not_supplied_by_the_model(self):
        peer = self.env['res.company'].create({'name': 'Another workshop'})
        other = self.Article.sudo().create(dict(self.values, company_id=peer.id, answer='Other company'))
        other.action_publish()
        self.assertEqual(self._find()['answers'], [])
        self.article.action_publish()
        self.assertEqual(len(self._find()['answers']), 1)
        with patch.object(type(self.assistant), '_language_values', return_value={'conversation_language': 'fr-FR'}):
            self.assertFalse(self._find()['answers'])
        response = self.assistant._execute_tool('search_approved_answers', {
            'query': 'workshop', 'company_id': peer.id}, self.sid)
        self.assertFalse(response['ok'])
        self.call.telnyx_ai_assistant = False
        self.assertFalse(self._find()['ok'])
        self.assertFalse(self.assistant._execute_tool('search_approved_answers', {'query': 'brake'}, 'unknown')['ok'])

    def test_bounded_search_and_non_admin_denied(self):
        self.assistant.knowledge_results = 1
        self.article.action_publish()
        self.Article.create(dict(self.values, name='Brake inspections')).action_publish()
        self.assertEqual(len(self._find('brake')['answers']), 1)
        self.assertFalse(self._find('x' * 257)['ok'])
        person = self._create_web_phone_user('kb_agent', originate_provider='telnyx').user
        with self.assertRaises(AccessError):
            self.article.with_user(person).read(['answer'])
        with self.assertRaises(AccessError):
            self.article.with_user(person).action_withdraw()
        with self.assertRaises(AccessError):
            self.assistant.with_user(person).action_check_public_buckets()

    def test_public_retrieval_uses_one_tool_for_reviewed_bucket_ids(self):
        def retrieval():
            return [tool for tool in self.assistant._tool_payload() if tool['type'] == 'retrieval']
        self.assistant.public_buckets = 'public-repairs, public-bikes'
        self.assertFalse(retrieval())
        self.assistant.public_sources_approved = True
        self.assertEqual(retrieval(), [{'type': 'retrieval', 'retrieval': {
            'bucket_ids': ['public-repairs', 'public-bikes'], 'max_num_results': 3}}])
        with patch.object(type(self.env['connect.settings']), '_telnyx_check_binding', return_value=True), \
                patch.object(Settings, '_telnyx_api_request', return_value={'data': {'buckets': ['public-repairs']}}) as req:
            with self.assertRaises(ValidationError):
                self.assistant._push_remote('ai/assistants/assistant-test')
            req.assert_called_once_with('GET', 'ai/embeddings/buckets')
            req.return_value = {'data': {'buckets': ['public-repairs', 'public-bikes']}}
            self.assertEqual(self.assistant.action_check_public_buckets()['tag'], 'display_notification')
        self.assistant.public_buckets = 'public-repairs'
        self.assertFalse(self.assistant.public_sources_approved)
        self.assertFalse(retrieval())
        with self.assertRaises(ValidationError):
            self.assistant.public_buckets = 'public-repairs,public-repairs'

    def test_search_keeps_letters_that_casefold_would_expand(self):
        self.article.write({'name': 'Wo ist die Werkstatt?', 'keywords': 'Hauptstraße'})
        self.article.action_publish()
        for query in ('Hauptstraße', 'hauptstraße OR'):
            with self.subTest(query=query):
                self.assertEqual(len(self._find(query)['answers']), 1)
