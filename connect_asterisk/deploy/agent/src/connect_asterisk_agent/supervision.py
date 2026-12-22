"""A supervisor can join only one eligible, already bridged employee leg."""
import re
import time

REF = re.compile(r'pbx-coach-([0-9a-f]{32})')
PHONE = re.compile(r'PJSIP/([a-zA-Z0-9][a-zA-Z0-9_.-]{0,62})-[0-9a-fA-F]{8,}')
CARRIER = re.compile(r'PJSIP/provider-[0-9]+-[0-9a-fA-F]{8,}')
UID = re.compile(r'[a-zA-Z0-9.-]{1,80}')


def permissions(spec):
    return {p.login: {'owner': d.owner, 'listen': d.supervisor, 'target': d.coachable}
            for d in spec.destinations if d.kind == 'user' and (d.supervisor or d.coachable)
            for p in d.peers}


async def request_session(ami, meta, data):
    if (not isinstance(data, dict) or set(data) != {'ref', 'revision', 'actor', 'phone', 'target', 'mode'}
            or data['mode'] not in ('listen', 'whisper') or type(data['revision']) is not int
            or data['revision'] != meta.get('revision') or type(data['actor']) is not int
            or not all(isinstance(data[k], str) for k in ('phone', 'ref', 'target'))
            or not re.fullmatch(r'[0-9a-f]{32}', data['ref']) or not UID.fullmatch(data['target'])):
        return False
    phones = meta.get('supervision', {})
    source = phones.get(data['phone'], {})
    if not source.get('listen') or source.get('owner') != data['actor']:
        return False
    rows = await ami.action({'Action': 'CoreShowChannels'}, collect_events=True)
    target = next((r for r in rows if r.get('Uniqueid') == data['target']), {})
    match = PHONE.fullmatch(target.get('Channel', ''))
    bridge = target.get('BridgeId')
    if not match or not bridge or target.get('ChannelStateDesc') != 'Up':
        return False
    binding = phones.get(match[1], {})
    if not binding.get('target') or binding.get('owner') == data['actor']:
        return False
    peers = [r for r in rows if r.get('BridgeId') == bridge and r is not target]
    if len(peers) != 1 or not CARRIER.fullmatch(peers[0].get('Channel', '')):
        return False
    flag = await ami.action(dict(Action='Getvar', Channel=target['Channel'], Variable='SPYGROUP'))
    if flag.get('Response') != 'Success' or flag.get('Value') != 'oduist-coaching':
        return False
    response = await ami.action(dict(Action='Originate', Channel='PJSIP/' + data['phone'],
                                     CallerID='Oduist ' + data['mode'], ChannelId='pbx-coach-' + data['ref'],
                                     Context='pbx-coach', Priority='1', Exten=data['mode'], Async='true',
                                     Timeout='15000', Variable='PBX_WATCH=' + data['target']))
    return response.get('Response') == 'Success'


def session_event(event):
    match = REF.fullmatch(event.get('SpyerUniqueid') or event.get('Uniqueid') or '')
    if not match:
        return None
    state = {'Newchannel': 'ringing', 'ChanSpyStart': 'active', 'ChanSpyStop': 'ended',
             'Hangup': 'ended'}.get(event.get('Event'))
    if event.get('Event') == 'OriginateResponse' and event.get('Response') == 'Failure':
        state = 'failed'
    if not state:
        return {}
    return {'Event': 'PBXSupervision', 'Ref': match[1], 'State': state, 'EventTime': time.time()}
