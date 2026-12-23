"""Handle a single, time-limited announcement from an authenticated idle poll."""
import re
import time


TOKEN = r'[0-9a-f]{32}'
CHANNEL = re.compile('pbx-notice-(' + TOKEN + ')')


def permissions(spec):
    if not any(r.announcement for r in spec.routes):
        return {}
    return dict(revision=spec.revision,
                internal=[d.number for d in spec.destinations] + [str(n) for n in spec.features.numbers],
                routes=[dict(prefix=r.match, length=r.length, strip=r.strip, trunk=r.trunk,
                             caller=r.caller, key=r.announcement.route if r.announcement else None)
                        for r in spec.routes if r.direction == 'out'])


def originate(policy, data, nonce):
    if (not policy or not nonce or not isinstance(data, dict)
            or set(data) != {'nonce', 'revision', 'ref', 'route', 'number', 'expires'}
            or data['nonce'] != nonce or type(data['revision']) is not int
            or data['revision'] != policy['revision'] or type(data['route']) is not int
            or type(data['expires']) is not int or not 0 < data['expires'] - time.time() <= 30
            or not isinstance(data['ref'], str) or not re.fullmatch(TOKEN, data['ref'])
            or not isinstance(data['number'], str) or not re.fullmatch(r'\+[1-9][0-9]{6,14}', data['number'])):
        return None
    digits = data['number']
    allowed = next((r for r in policy['routes'] if r['key'] == data['route']), None)
    if not allowed:
        return None
    value = digits if allowed['prefix'].startswith('+') else digits[1:]
    first = next((r for r in policy['routes'] if value.startswith(r['prefix'])
                  and (not r['length'] or len(digits) - 1 == r['length'])
                  and re.fullmatch('[0-9]*', value[len(r['prefix']):])), None)
    target = value[allowed['strip']:]
    if first != allowed or value in policy['internal'] or target.lstrip('+') != digits[1:]:
        return None
    return dict(Action='Originate', Channel=f"PJSIP/{target}@provider-{allowed['trunk']}",
                ChannelId='pbx-notice-' + data['ref'], CallerID=allowed['caller'],
                Context='pbx-announcement', Exten=str(allowed['key']), Priority='1',
                Async='true', Timeout='25000')


def outcome(ref, state):
    return dict(Event='PBXAnnouncement', Ref=ref, State=state, EventTime=time.time())


async def deliver(ami, client, policy, data, nonce):
    action = originate(policy, data, nonce)
    if not action or not client.reserve_announcement(data['ref']):
        return
    result = 'unknown'
    try:
        if (not ami.is_connected or client.outbox_depth() or
                await ami.action({'Action': 'CoreShowChannels'}, collect_events=True)
                or data['expires'] <= time.time()):
            result = 'failed'
        else:
            response = await ami.action(action)
            if response.get('Response') == 'Success':
                return
            result = 'failed'
    except Exception:
        # A timeout does not tell us whether Asterisk placed the call.
        pass
    client.enqueue_event(outcome(data['ref'], result))


def delivery_event(event):
    match = CHANNEL.fullmatch(event.get('Uniqueid') or '')
    if not match:
        return None
    name = event.get('Event')
    if name == 'VarSet' and event.get('Variable') == 'PBX_ANNOUNCEMENT':
        status = event.get('Value')
        if status in ('answered', 'confirmed', 'refused', 'played'):
            return outcome(match[1], status)
    if name == 'OriginateResponse' and event.get('Response') == 'Failure':
        return outcome(match[1], 'no_answer' if event.get('Reason') in ('3', '5') else 'failed')
    if name == 'Hangup':
        return outcome(match[1], 'ended' if event.get('Cause') in ('16', '17', '18', '19', '21') else 'failed')
    return {}
