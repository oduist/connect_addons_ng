"""Read and review the exact Twilio sink, subscription and event set owned by one record."""

from odoo.exceptions import UserError, ValidationError

from .stream_payload import INBOUND, MESSAGE, SUMMARY, TYPES, VOICE
from .twilio_api import read_pages, request, revision, valid_sid

OPERATIONS = {
    'create_sink': 'Create webhook sink', 'test': 'Request test event', 'validate': 'Validate last test',
    'subscribe': 'Create subscription', 'add': 'Add event type', 'update': 'Change schema version',
    'remove': 'Remove event type', 'rename_sink': 'Rename sink', 'rename_sub': 'Rename subscription',
    'unsubscribe': 'Delete subscription', 'delete_sink': 'Delete unused sink',
}
PROFILES = [('messages', 'Message statuses and incoming messages'), ('progress', 'Call progress'),
            ('summary', 'Final call summaries'), ('all', 'Voice and Messaging'), ('one', 'One selected event')]
EVENT_CHANGES = ('add', 'update', 'remove')
MISMATCH = 'The sink, subscription or event does not match this record. Check Twilio before continuing.'
INVALID = 'Twilio returned an unexpected Event Streams result.'
EMPTY = {'sink_sid': False, 'sink_state': False, 'sink_label': False,
         'subscription_sid': False, 'subscription_label': False, 'subscribed': {}}


def _verify(ok, message=MISMATCH):
    if not ok:
        raise UserError(message)


def _label(record, row):
    value = row.description or ''
    _verify(value.startswith(record._marker()) and len(value) <= 128 and value.isprintable())
    return value


def sink_values(record, row, expected=None):
    config = row.sink_configuration
    _verify(valid_sid(row.sid, 'DG') and (not expected or row.sid == expected)
            and row.sink_type == 'webhook' and isinstance(config, dict)
            and config.get('method') == 'POST' and config.get('destination') == record._url()
            and row.status in ('initialized', 'validating', 'active', 'failed'))
    return dict(sink_sid=row.sid, sink_state=row.status, sink_label=_label(record, row))


def subscription_values(record, row, sink, expected=None):
    _verify(valid_sid(row.sid, 'DF') and (not expected or row.sid == expected)
            and row.account_sid == record.account_sid and row.sink_sid == sink)
    return dict(subscription_sid=row.sid, subscription_label=_label(record, row))


def _event(record, row, subscription):
    _verify(row.subscription_sid == subscription and row.account_sid == record.account_sid
            and isinstance(row.type, str) and row.type in TYPES and type(row.schema_version) is int
            and 1 <= row.schema_version <= TYPES[row.type][1])
    return row.type, row.schema_version


def _sink(record, api):
    rows = read_pages(api.sinks, 'Event Streams destinations', max_items=100)
    matches = [row for row in rows if row.sid == record.sink_sid or
               (isinstance(row.sink_configuration, dict) and row.sink_configuration.get('destination') == record._url())
               or (row.description or '').startswith(record._marker())]
    _verify(len(matches) <= 1)
    if not matches:
        if record.sink_sid:
            _verify(request('sink', api.sinks(record.sink_sid).fetch, allow_missing=True) is None)
        return None
    sid = matches[0].sid
    _verify(valid_sid(sid, 'DG') and (not record.sink_sid or sid == record.sink_sid))
    return sink_values(record, request('sink', api.sinks(sid).fetch), sid)


def snapshot(record, api):
    data = dict(EMPTY)
    sink = _sink(record, api)
    if not sink:
        return data
    data.update(sink)
    rows = read_pages(api.subscriptions, 'stream subscriptions', sink_sid=data['sink_sid'], max_items=100)
    _verify(len(rows) <= 1)
    if not rows:
        if record.subscription_sid:
            _verify(request('subscription', api.subscriptions(record.subscription_sid).fetch,
                            allow_missing=True) is None)
        return data
    sid = rows[0].sid
    _verify(valid_sid(sid, 'DF') and (not record.subscription_sid or sid == record.subscription_sid))
    sub = api.subscriptions(sid)
    data.update(subscription_values(record, request('subscription', sub.fetch), data['sink_sid'], sid))
    events = read_pages(sub.subscribed_events, 'subscribed events', max_items=100)
    selected = dict(_event(record, row, sid) for row in events)
    _verify(bool(selected) and len(selected) == len(events))
    data['subscribed'] = selected
    return data


def schema_info(api, kind, version, *, catalog=False):
    schema, latest = TYPES[kind]
    _verify(1 <= version <= latest, 'Choose a supported schema version between 1 and %d.' % latest)
    if catalog:
        names = read_pages(api.event_types, 'event types', schema_id=schema)
        _verify(any(row.type == kind and row.schema_id == schema for row in names))
    event = request('event type', api.event_types(kind).fetch)
    _verify(event.type == kind and event.schema_id == schema and event.status == 'available',
            'The selected event type is unavailable or deprecated.')
    resource = api.schemas(schema)
    info = request('event schema', resource.fetch)
    _verify(info.id == schema and type(info.latest_version) is int and info.latest_version >= version)
    versions = read_pages(resource.versions, 'schema versions')
    supported = sorted({row.schema_version for row in versions if row.id == schema
                        and type(row.schema_version) is int and 1 <= row.schema_version <= latest})
    _verify(version in supported, 'The requested version is not available on this account.')
    exact = request('event schema version', resource.versions(version).fetch)
    _verify(exact.id == schema and exact.schema_version == version)
    return '%s · %s\nTwilio latest v%d · Supported on both sides: %s' % (
        kind, schema, info.latest_version, ', '.join('v%d' % n for n in supported))


def initial(record):
    if record.profile == 'one':
        return {record.selected: record._version_number()}
    return {name: version for name, (_, version) in TYPES.items() if (
        record.profile == 'all' or record.profile == 'progress' and name.startswith(VOICE)
        or record.profile == 'summary' and name == SUMMARY
        or record.profile == 'messages' and (name == INBOUND or name.startswith(MESSAGE)))}


def describe(events):
    return '\n'.join('%s · v%d' % pair for pair in sorted(events.items()))


def plan(record, api):
    data = snapshot(record, api)
    # Twilio advances the sink status after a test and validation. It is not a
    # configuration change. The live status still guards the subscription below.
    if any((data[key] or False) != (record[key] or False) for key in EMPTY if key != 'sink_state'):
        raise UserError('The remote configuration changed. Read Twilio and review it again.')
    sink, sub, op = record.sink_sid, record.subscription_sid, record.operation
    label = record._marker() + record.name.strip()
    if not label.isprintable() or not record.name.strip() or len(label) > 100:
        raise ValidationError('Use a short description without personal data or control characters.')
    after = dict(data['subscribed'])
    if op == 'create_sink':
        _verify(not sink and record.enabled, 'Enable the receiver and check that this destination is unused.')
    else:
        _verify(sink, 'Create or read the destination first.')
    if op == 'validate':
        _verify(record.enabled and record._recent_test(), 'Request and receive a new test event before validation.')
    elif op == 'test':
        _verify(record.enabled, 'Enable the receiver before requesting a test.')
    elif op == 'subscribe':
        _verify(not sub and data['sink_state'] == 'active' and record.enabled and record.validated_at,
                'Validate an active destination with no subscription before subscribing.')
        after = initial(record)
        if record.profile == 'one':
            schema_info(api, record.selected, after[record.selected])
    elif op in EVENT_CHANGES:
        _verify(sub, 'Create a subscription first.')
        kind = record.selected
        if op == 'add':
            _verify(kind not in after, 'Already subscribed to this event.')
        else:
            _verify(kind in after, 'The event is not in this subscription.')
            row = request('subscribed event', api.subscriptions(sub).subscribed_events(kind).fetch)
            _verify(_event(record, row, sub) == (kind, after[kind]))
        if op == 'remove':
            _verify(len(after) > 1, 'Delete the subscription to stop the last event.')
            del after[kind]
        else:
            version = record._version_number()
            _verify(after.get(kind) != version, 'This schema version is already selected.')
            schema_info(api, kind, version)
            after[kind] = version
    elif op in ('rename_sub', 'unsubscribe'):
        _verify(sub, 'Create or read the subscription first.')
        if op == 'unsubscribe':
            after = {}
    elif op == 'delete_sink':
        _verify(not sub, 'Delete the subscription before removing its destination.')
    title = OPERATIONS[op]
    preview = '%s\nAccount %s\nPOST %s\nSink %s · Subscription %s' % (
        title, record.account_sid, record._url(), sink or '—', sub or '—')
    if op in ('create_sink', 'rename_sink', 'subscribe', 'rename_sub'):
        preview += '\nLabel: ' + label
    if op in EVENT_CHANGES:
        before = data['subscribed'].get(record.selected)
        updated = after.get(record.selected)
        preview += '\n%s\n%s → %s' % (record.selected, 'v%d' % before if before else 'Off',
                                        'v%d' % updated if updated else 'Off')
    elif op in ('subscribe', 'unsubscribe'):
        preview += '\nCurrent:\n%s\nAfter:\n%s' % (describe(data['subscribed']) or '—', describe(after) or '—')
    if op == 'validate':
        preview += '\nReceived: %s UTC' % record.test_at
    return dict(digest=revision(record.id, data, preview, record.enabled, record.test_id, record.validated_at),
                preview=preview, after=after, label=label)


def apply(record, api, change):
    op, sid, sub = record.operation, record.sink_sid, record.subscription_sid
    label, after = change['label'], change['after']
    if op in ('create_sink', 'rename_sink'):
        if op == 'create_sink':
            row = request('create sink', api.sinks.create, description=label, sink_type='webhook',
                          sink_configuration={'destination': record._url(), 'method': 'POST'})
        else:
            row = request('rename sink', api.sinks(sid).update, description=label)
        result = sink_values(record, row, sid)
        _verify(result['sink_label'] == label)
        return result
    if op == 'test':
        row = request('sink test', api.sinks(sid).sink_test.create)
        _verify(row.result == 'submitted', INVALID)
        return {}
    if op == 'validate':
        row = request('sink validation', api.sinks(sid).sink_validate.create, test_id=record.test_id)
        _verify(row.result == 'valid', INVALID)
        return {}
    if op == 'delete_sink':
        _verify(request('delete sink', api.sinks(sid).delete) is True, INVALID)
        return dict(EMPTY)
    if op == 'unsubscribe':
        _verify(request('delete subscription', api.subscriptions(sub).delete) is True, INVALID)
        return dict(subscription_sid=False, subscription_label=False, subscribed={})
    if op in ('subscribe', 'rename_sub'):
        if op == 'subscribe':
            types = [{'type': key, 'schema_version': version} for key, version in sorted(after.items())]
            row = request('create subscription', api.subscriptions.create, description=label, sink_sid=sid, types=types)
        else:
            row = request('rename subscription', api.subscriptions(sub).update, description=label)
        result = subscription_values(record, row, sid, sub)
        _verify(result['subscription_label'] == label)
        return dict(result, subscribed=after)
    events = api.subscriptions(sub).subscribed_events
    kind = record.selected
    if op == 'remove':
        _verify(request('remove subscribed event', events(kind).delete) is True, INVALID)
    else:
        if op == 'add':
            row = request('add event', events.create, type=kind, schema_version=after[kind])
        else:
            _verify(op == 'update')
            row = request('update subscribed event', events(kind).update, schema_version=after[kind])
        _verify(_event(record, row, sub) == (kind, after[kind]))
    return dict(subscribed=after)
