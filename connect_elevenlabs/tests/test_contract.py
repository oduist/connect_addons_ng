from collections import Counter
from contextlib import contextmanager, nullcontext
from unittest.mock import patch

import httpx

from odoo.exceptions import ValidationError
from odoo.tests import TransactionCase

from ..api.client import BASE, Client, ProviderError, operations, prepare


def example(spec):
    """Minimal values for transport tests. The provider owns nested semantics."""
    if 'enum' in spec:
        return spec['enum'][0]
    if 'const' in spec:
        return spec['const']
    if 'example' in spec:
        return spec['example']
    if spec.get('pattern') == '^[1-9][0-9]*$':
        return '1'
    file = {'filename': 'sample.wav', 'data': 'YXVkaW8='}
    return {
        'integer': max(int(spec.get('minimum', 1)), int(spec.get('exclusiveMinimum', 0)) + 1),
        'number': spec.get('minimum', 1),
        'string': 'x' * max(1, spec.get('minLength', 1)), 'array': ['x'] * max(1, spec.get('minItems', 1)),
        'object': {}, 'boolean': True, 'file': file, 'files': [file], 'any': 'example', 'null': None,
    }[spec['type'].split('|')[0]]


def required(form):
    return {key: example(field) for key, field in form.items() if field.get('required') or 'const' in field}


@contextmanager
def response(code, payload=None):
    yield httpx.Response(code, json=payload or {'detail': 'never expose this'}, headers={'Retry-After': '0'})


class TestContract(TransactionCase):
    def test_all_reviewed_operations(self):
        catalog = operations()
        self.assertEqual(Counter(row['area'] for row in catalog.values()), {
            'account': 34, 'history': 27, 'tools': 69, 'quality': 72, 'channels': 67, 'speech': 79,
            'reception': 69, 'reseller': 31, 'support': 14, 'hold': 1,
            'training': 30, 'dubbing': 17, 'governance': 17,
        })
        client = Client('  test-data  ')
        for operation, spec in catalog.items():
            for form in spec.get('body', [None]):
                with self.subTest(operation=operation), patch.object(
                        httpx, 'stream', return_value=response(200, {'ok': True})) as stream:
                    result = client.request(operation, required(spec.get('path_params', {})),
                                            required(spec.get('query_params', {})),
                                            required(form) if form is not None else None,
                                            headers=required(spec.get('header_params', {})))
                    self.assertTrue((result[0] if isinstance(result, list) else result)['ok'])
                    args, kwargs = stream.call_args
                    self.assertEqual(args[0], spec['method'])
                    self.assertTrue(args[1].startswith(BASE + '/v'))
                    self.assertNotIn('{', args[1])
                    self.assertFalse(kwargs['follow_redirects'])
                    self.assertEqual(kwargs['headers']['xi-api-key'], 'test-data')
                    self.assertEqual('xi-workspace-id' in kwargs['headers'], spec['area'] == 'reception')
                    self.assertEqual('files' in kwargs, bool(spec.get('multipart')))

    def test_route_and_type_boundaries(self):
        with self.assertRaises(ValidationError):
            prepare('get_conversation_turn_route', {'conversation_id': 'conv', 'turn_id': 'invalid'})
        with self.assertRaises(ValidationError):
            prepare('get_library_voices', query={'category': 'other'})
        for path in ('..', '../settings', 'x?a=b', '/url', '%2f', 'trailing ', 'a\\b', ''):
            with self.assertRaises(ValidationError):
                prepare('get_agent_route', {'agent_id': path})
        for operation, args in [
            ('https://untrusted.example', {}), ('get_agents_route', {'query': {'page_size': True}}),
            ('get_agents_route', {'query': {'page_size': 101}}), ('get_models', {'body': {}}),
            ('get_agents_route', {'headers': {'xi-api-key': 'other'}}),
            ('create_agent_route', {'body': {}}), ('get_agent_route', {'path': {'wrong': 'a'}}),
        ]:
            with self.assertRaises(ValidationError):
                prepare(operation, **args)

    def test_delete_handles_empty_success_even_when_openapi_describes_json(self):
        for operation, spec in operations().items():
            if spec['method'] != 'DELETE':
                continue
            with self.subTest(operation=operation), patch.object(
                    httpx, 'stream', return_value=nullcontext(httpx.Response(204))) as request:
                result = Client('test').request(operation, required(spec.get('path_params', {})),
                                                required(spec.get('query_params', {})),
                                                body=required(spec['body'][0]) if spec.get('required') else None,
                                                headers=required(spec.get('header_params', {})))
                self.assertEqual(result, {})
                request.assert_called_once()
                if spec.get('required'):
                    self.assertEqual(request.call_args.kwargs['json'], {'email': 'x'})

    def test_product_access_denials_are_actionable_and_do_not_retry(self):
        for operation, status, hint in (
                ('list_tickets', 403, 'Customer Support'),
                ('smb_list_reseller_workspaces', 403, 'reseller API key'),
                ('get_projects', 403, 'Studio'),
                ('list_text_to_speech_generations', 402, 'asynchronous speech'),
                ('get_models', 402, 'available credits')):
            with self.subTest(operation=operation), patch.object(httpx, 'stream', return_value=response(status)) as req:
                with self.assertRaises(ProviderError) as error:
                    Client('test').request(operation)
                self.assertEqual(error.exception.status_code, status)
                self.assertIn(hint, str(error.exception))
                self.assertNotIn('never expose this', str(error.exception))
                self.assertFalse(error.exception.uncertain)
                req.assert_called_once()

    def test_only_instrumental_hold_music_and_no_creative_endpoints(self):
        body = {'prompt': 'Calm piano', 'force_instrumental': True, 'model_id': 'music_v2', 'music_length_ms': 30000}
        query = {'output_format': 'mp3_48000_128'}
        method, url, kwargs = prepare('generate', query=query, body=body)
        self.assertEqual((method, url, kwargs['json']), ('POST', BASE + '/v1/music', body))
        for bad in ({'lyrics_text': 'test'}, {'force_instrumental': False}, {'model_id': 'music_v1'},
                    {'music_length_ms': 180001}, {'music_length_ms': 2999}, {'composition_plan': {}}):
            with self.subTest(bad=bad), self.assertRaises(ValidationError):
                prepare('generate', query=query, body=dict(body, **bad))
        for name in ('create_podcast', 'compose_plan', 'stream_compose', 'create_finetune', 'video_to_music',
                     'create_image_generation', 'create_video_generation', 'create_auth_connection',
                     'public_submit_order', 'create_service_account_api_key', 'sound_generation'):
            with self.subTest(operation=name), self.assertRaises(ValidationError):
                prepare(name)

    def test_reception_header_and_localization_input_validation(self):
        for headers in ({}, {'xi-workspace-id': ''}, {'xi-workspace-id': 'a\nb'}, {'xi-workspace-id': ' a'}):
            with self.subTest(headers=headers), self.assertRaises(ValidationError):
                prepare('smb_list_products', headers=headers)
        with self.assertRaises(ValidationError):
            prepare('dubbing_target_transcript_segments_update', {'project_id': 'p', 'language_id': 'l'},
                    body={'segments': {}})
        with self.assertRaises(ValidationError):
            prepare('smb_create_service', headers={'xi-workspace-id': 'customer'}, body={'name': 'x'})

    def test_webhook_callers_bound_the_wait(self):
        body = {'agent_id': 'a', 'from_number': '+12125550101', 'to_number': '+12125550102'}
        with patch.object(httpx, 'stream', side_effect=lambda *args, **kwargs: response(200)) as stream:
            Client('test').request('register_twilio_call', body=body, binary=True, timeout=8)
            self.assertEqual(stream.call_args.kwargs['timeout'], httpx.Timeout(8, connect=4))
            Client('test').request('register_twilio_call', body=body, binary=True)
            self.assertEqual(stream.call_args.kwargs['timeout'], httpx.Timeout(90, connect=8))

    def test_errors_are_safe_and_writes_never_retry(self):
        for code in (401, 403, 404, 409, 422, 429, 500, 503):
            with patch.object(httpx, 'stream', return_value=response(code)) as request:
                with self.assertRaises(ProviderError) as err:
                    Client('test').request('create_agent_route', body={'conversation_config': {}})
                self.assertEqual(err.exception.status_code, code)
                self.assertNotIn('never expose', str(err.exception))
                request.assert_called_once()
        with patch.object(httpx, 'stream', side_effect=httpx.ReadTimeout('sensitive')) as request:
            with self.assertRaises(ProviderError) as err:
                Client('test').request('delete_agent_route', {'agent_id': 'a'})
            self.assertTrue(err.exception.uncertain)
            request.assert_called_once()

    def test_missing_workspace_campaign_config_keeps_status_and_hides_provider_detail(self):
        body = {'detail': {'status': 'outbound_campaign_config_not_found', 'message': 'private detail'}}
        with (
            patch.object(httpx, 'stream', return_value=response(404, body)) as request,
            self.assertRaises(ProviderError) as error,
        ):
            Client('test').request('get_workspace_config')
        request.assert_called_once()
        self.assertEqual(error.exception.status_code, 404)
        self.assertFalse(error.exception.uncertain)
        self.assertIn('Outbound campaign settings', str(error.exception))
        self.assertNotIn('private detail', str(error.exception))
        self.assertNotIn('Outbound campaign settings', str(ProviderError('get_agent_route', 404)))
        self.assertNotIn('Outbound campaign settings', str(ProviderError('get_workspace_config', 403)))

    def test_missing_response_test_can_be_archived(self):
        body = {'detail': {'status': 'test_archived', 'message': 'private detail'}}
        with (
            patch.object(httpx, 'stream', return_value=response(404, body)) as request,
            self.assertRaises(ProviderError) as error,
        ):
            Client('test').request('get_agent_response_test_route', {'test_id': 'archived'})
        request.assert_called_once()
        self.assertIn('archived', str(error.exception))
        self.assertNotIn('private detail', str(error.exception))
        self.assertNotIn('archived', str(ProviderError('get_agent_response_test_route', 403)))

    def test_retry_and_incomplete_page(self):
        client = Client('test')
        with patch.object(httpx, 'stream', side_effect=[response(429), response(200, {'ok': True})]):
            self.assertTrue(client.request('get_models')['ok'])
        for cursor in (None, 'repeat'):
            with patch.object(client, 'request', return_value={
                    'agents': [], 'has_more': True, 'next_cursor': cursor}):
                with self.assertRaises(ValidationError):
                    list(client.pages('get_agents_route', 'agents'))
