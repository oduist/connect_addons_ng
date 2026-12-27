"""Synthetic responses for the official Voice Insights v1/v2 SDK."""

from urllib.parse import urlsplit
from uuid import uuid4

from .common import response
from .service_http import values


class InsightsHTTP:
    def __init__(self, account, sid, room=None):
        self.features = dict(account_sid=account, advanced_features=True, voice_trace=False)
        self.account, self.sid = account, sid
        self.call = dict(account_sid=account, call_sid=sid)
        self.summary = dict(self.call, processing_state='complete', tags=['high_packet_loss', 'high_jitter'],
                            properties={'pdd_ms': 210, 'last_sip_response_num': 200},
                            sdk_edge={'properties': {'external_media_ip': '192.0.2.77'},
                                      'metrics': {'inbound': {'packets_loss_percentage': 6.28, 'mos': 3.2,
                                                              'jitter': {'avg': 28.5, 'max': 170}}}})
        self.feedback = dict(self.call, call_score=3, comment='secret', incident='secret', spam=False)
        self.event = dict(self.call, timestamp='2026-12-20T14:35:12Z', edge='sdk_edge', level='ERROR',
                          name='error', sdk_edge={'error': {'code': 31600}, 'metadata': {'city': 'secret'}})
        self.metric = dict(self.call, edge='sdk_edge', direction='both', timestamp='2026-12-20T14:35:12Z',
                           sdk_edge={'interval': {'mos': {'value': 3.2}, 'jitter': {'value': 42},
                                                  'rtt': {'value': 87}, 'packets_lost': 4}})
        self.room = dict(account_sid=account, conference_sid=room, processing_state='complete',
                         detected_issues={'call_quality': 1}, tags=['high_jitter'])
        self.member = dict(self.call, conference_sid=room, participant_sid='CP' + uuid4().hex,
                           processing_state='complete', events={'mute': [171], 'secret': [121]},
                           metrics={'outbound': {'jitter': {'avg': 12}, 'packet_loss_percentage': 0.3}})
        self.requests = []
        self.timeout = False
        self.reject = None
        self.jobs = {}
        self.empty = False
        self.meta_url = None
        self.second_page = False
        self.query = None
        self.phone = dict(handle='+12025550131', total_calls=42, call_answer_score=82.3,
                          silent_calls_percentage=0.25, call_state_percentage={'completed': 84.4, 'busy': 1.8})
        self.extra_phone = dict(self.phone, handle='+12025550132', total_calls=12)
        self.metrics = {'total_calls': 324, 'call_answer_score': 82.4, 'call_type': {'client': 13},
                        'network_issues': {'sdk': {'high_latency_percentage': 8.2}}, 'note': 'secret'}

    def _page(self, url, key, rows, params):
        first = self.second_page and not params.get('PageToken')
        current = url + '?Page=0&PageSize=50'
        following = (self.query or url + '?Page=1&PageToken=second&PageSize=50') if first else None
        if self.second_page:
            rows = rows[:-1] if first else rows[-1:]
        meta = {'page': int(params.get('Page', 0)), 'key': key, 'url': self.meta_url or current,
                'next_page_url': following, 'page_size': params.get('PageSize')}
        return response({'meta': meta, key: rows})

    def _post(self, row, status=200):
        if self.timeout:
            raise TimeoutError('secret')
        if self.reject:
            return response({'code': 20001, 'message': 'secret'}, self.reject)
        return response(row, status)

    def __call__(self, method, url, **kwargs):
        path = urlsplit(url).path
        if urlsplit(url).netloc != 'insights.twilio.com':
            raise AssertionError('Unexpected host')
        params, data = kwargs.get('params') or {}, kwargs.get('data') or {}
        self.requests.append((method, path, data, params))
        if path == '/v1/Voice/Settings':
            if method == 'POST':
                self.features.update(values(data))
                return self._post(self.features)
            return response(self.features)
        if path == '/v1/Voice/Summaries':
            return self._page(url, 'call_summaries', [self.summary], params)
        if path == '/v1/Voice/' + self.sid:
            return response({'sid': self.sid, 'links': {'events': 'https://other.invalid/private'}})
        if path == '/v1/Voice/%s/Summary' % self.sid:
            return response(self.summary)
        if path == '/v1/Voice/%s/Annotation' % self.sid:
            if method == 'POST':
                updates = values(data)
                if 'quality_issues' in updates:
                    updates['quality_issues'] = updates['quality_issues'].split(',')
                if 'call_score' in updates:
                    updates['call_score'] = int(updates['call_score'])
                self.feedback.update(updates)
                return self._post(self.feedback)
            return response(self.feedback)
        if path == '/v1/Voice/%s/Events' % self.sid:
            return self._page(url, 'events', [self.event, dict(self.event, name='secret')], params)
        if path == '/v1/Voice/%s/Metrics' % self.sid:
            return self._page(url, 'metrics', [self.metric], params)
        if path == '/v1/Conferences':
            return self._page(url, 'conferences', [self.room], params)
        room = '/v1/Conferences/' + str(self.room['conference_sid'])
        if path == room:
            return response(self.room)
        if path == room + '/Participants':
            return self._page(url, 'participants', [self.member], params)
        if path == room + '/Participants/' + self.member['participant_sid']:
            return response(self.member)
        if method == 'POST' and path in ('/v2/Voice/Reports', '/v2/Voice/Reports/PhoneNumbers/Inbound',
                                         '/v2/Voice/Reports/PhoneNumbers/Outbound'):
            key = 'voiceinsights_report_' + uuid4().hex[:26]
            meta = dict(data['time_range'], filters=data['filters'])
            receipt = dict(account_sid=self.account, report_id=key, status='created', request_meta=meta)
            self.jobs[path + '/' + key] = dict(receipt, status='completed', report=self.metrics)
            return self._post(receipt, 201)
        if method == 'GET' and path in self.jobs:
            if '/PhoneNumbers/' in path:
                return self._page(url, 'reports', [] if self.empty else [self.phone, self.extra_phone], params)
            return response(self.jobs[path])
        raise AssertionError(path)
