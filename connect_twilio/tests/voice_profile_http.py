"""Stateful Twilio fixtures behind the real Voice v2/v3 SDK."""

from copy import deepcopy
from urllib.parse import urlsplit
from uuid import uuid4

from .audio_common import AudioCommon
from .common import response
from ..models.voice_configuration_api import MODEL, PREFIXES

MISSING = {'code': 20404, 'message': 'Not found'}


class VoiceHTTP:
    def __init__(self, account):
        self.account = account
        self.items = {}
        self.default = None
        self.requests = []
        self.after_post = False
        self.after_delete = False
        self.batch_error = None
        self.reject = None
        self.default_busy = False
        self.jobs = {}
        self.speech = []
        self.next_page = False
        self.verbose = False

    def _echo(self, row):
        """Published responses label linked processors and may spell out unset options."""
        row = deepcopy(row)
        cfg = row.get('configuration')
        if self.verbose and cfg and cfg['configurationType'] == 'Recording':
            for key in ('features', 'mediaTransformations'):
                cfg[key] = [dict(item, description='Label') for item in cfg.get(key) or []] or None
            cfg['conferenceRecordingStatusCallback'] = {'url': None, 'method': None, 'events': None}
        elif self.verbose and cfg and cfg['configurationType'] == 'Transcription':
            cfg.setdefault('speechModel', 'twilio_managed')
            cfg.setdefault('conversationConfigurationId', None)
        return row

    def _find(self, kind, key):
        for (resource, ref), row in self.items.items():
            if resource == kind and key in (ref, row.get('unique_name')):
                return row

    def __call__(self, method, url, **kwargs):
        path = urlsplit(url).path
        data = kwargs.get('data') or {}
        headers = kwargs.get('headers') or {}
        params = kwargs.get('params') or {}
        self.requests.append((method, path, data, params, headers))
        if path.startswith('/v3/Transcriptions'):
            return self._batch(path, method, data, params)
        if path.endswith('/Communications'):
            return response({'communications': self.speech, 'meta': {'key': 'communications'}})
        if path == '/v2/AccountDefaultConfiguration/Recording':
            kind, key = 'Account', 'Recording'
        elif path.startswith('/v2/Configurations/'):
            kind, _, key = path.split('/v2/Configurations/')[1].partition('/')
        elif path.startswith('/v1/RedactionConfigurations'):
            kind, key = 'Redaction', path.split('/v1/RedactionConfigurations')[1].strip('/')
        else:
            raise AssertionError(path)
        if method != 'GET' and self.reject:
            return response({'code': self.reject[1], 'message': 'private'}, self.reject[0])
        if kind == 'Client' and key == 'Default':
            if method == 'GET':
                if self.default and self.default_busy:
                    return response({'code': 20429, 'message': 'private'}, 429)
                return (response(self.items[kind, self.default]) if self.default else response(MISSING, 404))
            self.default = data.get('configuration_id')
            return response(status=204)
        red = kind == 'Redaction'
        if method == 'GET' and not key:
            rows = [v for (k, _), v in self.items.items() if k == kind]
            first = self.next_page and not params.get('pageToken')
            return response({'items' if red else 'content': [] if first else rows,
                             'meta': {'nextToken' if red else 'next_token': 'second' if first else ''}})
        if method == 'POST':
            if kind == 'Account':
                row = dict(data, account_sid=self.account)
            else:
                key = PREFIXES[kind] + uuid4().hex[:26]
                row = (dict(data, id=key, accountId=self.account, version=1) if red else
                       dict(data, id=key, account_sid=self.account))
            self.items[kind, key] = deepcopy(row)
            if self.after_post:
                raise TimeoutError('private')
            return response(self._echo(row), 201)
        item = self._find(kind, key)
        if not item:
            return response(MISSING, 404)
        if method == 'GET':
            return response(self._echo(item))
        if red and headers.get('If-Match') != '"%d"' % item['version']:
            return response({'code': 20412}, 412)
        if method == 'DELETE':
            del self.items[kind, key]
            if self.after_delete:
                raise TimeoutError('private')
            return response(status=204)
        if red:
            item['version'] += 1
        item.update(deepcopy(data))
        return response(self._echo(item))

    def _batch(self, path, method, body, params):
        if method == 'POST':
            if self.batch_error:
                status, code = self.batch_error
                return response({'type': 'https://www.twilio.com/docs/errors/%s' % code, 'title': 'private',
                                 'status': status, 'code': code}, status)
            job = 'voice_transcription_' + uuid4().hex[:26]
            value = dict(body, id=job, accountId=self.account, status='PENDING')
            self.jobs[job] = value
            if self.after_post:
                raise TimeoutError('private')
            return response({'transcription': value, 'status': 'PENDING',
                             'statusUrl': 'https://voice.twilio.com' + path + '/' + job}, 202)
        if path == '/v3/Transcriptions':
            first = self.next_page and not params.get('pageToken')
            return response({'transcriptions': [] if first else list(self.jobs.values()),
                             'meta': {'nextToken': 'second' if first else ''}})
        value = self.jobs[path.split('/')[-1]]
        return response({'operationId': value['id'], 'status': value['status'],
                         'statusUrl': 'https://voice.twilio.com' + path, 'transcription': value})


class ProfileCommon(AudioCommon):
    def setUp(self):
        super().setUp()
        self.service = VoiceHTTP(self.account)
        self.http.side_effect = self.service
        self.profiles = self.env[MODEL]
        self.settings.write({'twilio_publish_voice_profiles': True, 'twilio_client_configurations': True,
                             'twilio_batch_mode': 'manual', 'twilio_batch_s3': False})

    def _profile(self, kind, **values):
        return self.profiles.create(dict({'name': kind.lower() + '_support', 'kind': kind,
                                          'description': 'Support team profile'}, **values))

    def _save(self, item, op='save'):
        item.write({'change_note': 'Team review 122', 'operation': op})
        item.action_review()
        item.with_context(twilio_review_revision=item.review_revision).action_publish()
        return item
