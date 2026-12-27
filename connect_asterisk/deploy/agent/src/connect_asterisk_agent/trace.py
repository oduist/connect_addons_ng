"""Reduce diagnostic data before it reaches logs, disk queues or the network."""
import asyncio
from collections import OrderedDict
import hashlib
import logging
from pathlib import Path
import re
import time


LOG = logging.getLogger(__name__)
APPS = {'Answer', 'Background', 'BackGround', 'ConfBridge', 'Dial', 'Echo', 'ExecIf',
        'Goto', 'GotoIf', 'Hangup', 'Park', 'Pickup', 'Playback', 'Queue', 'Read',
        'ReadExten', 'SayDigits', 'Wait', 'MusicOnHold', 'Record', 'WaitExten',
        'MixMonitor', 'StopMixMonitor'}
VARIABLES = {'PBX_LOGID', 'PBX_SIPID', 'RTPAUDIOQOS', 'DIALSTATUS'}
LOG_ENTRY = re.compile(rb'\] (NOTICE|WARNING|ERROR)\[\d+\]\[C-([0-9a-fA-F]{8})\]:? '
                       rb'([A-Za-z0-9_./-]{1,80}\.c)(?::(\d{1,8}))?[: ]')
MESSAGES = {
    b'unable to create channel': 'Channel unavailable',
    b'no application': 'Application unavailable',
    b'unable to request': 'Channel request failed',
    b'no route': 'Route unavailable',
    b'no such file': 'Missing file',
    b'does not exist': 'Missing resource',
    b'failed to authenticate': 'Authentication failed',
    b'unable to negotiate': 'Media negotiation failed',
    b'timed out': 'Timeout',
}


def sip_key(value):
    return hashlib.sha256(value.strip()).hexdigest()[:32]


def technical_event(event):
    """Return a safe diagnostic projection. Never send application arguments."""
    name = event.get('Event')
    data = {k: event[k] for k in ('Uniqueid', 'Linkedid', 'Channel') if k in event}
    data['Event'] = name
    if name == 'Newexten':
        if event.get('Application') not in APPS:
            return None
        context = event.get('Context', '')
        if not re.fullmatch(r'(?:from-internal|in-\d+|pbx|outbound|parkedcalls|rounds-\d+)', context):
            return None
        data.update(Application=event['Application'], Context=context,
                    Priority=event.get('Priority', ''))
    else:
        variable, value = event.get('Variable'), event.get('Value', '')
        if not value:
            return None
        if variable == 'PBX_SIPID':
            value = sip_key(value.encode())
        elif variable == 'PBX_LOGID':
            if not re.fullmatch(r'\[C-[0-9a-fA-F]{8}\]', value):
                return None
        elif variable == 'DIALSTATUS':
            if not re.fullmatch(r'[A-Z]{2,20}', value):
                return None
        elif variable == 'RTPAUDIOQOS':
            # Accept only known, finite numeric fields. Asterisk reports seconds.
            params = {}
            for part in value[:1024].split(';'):
                key, _, raw = part.partition('=')
                if key in {'lp', 'rlp', 'rxcount', 'txcount', 'rxjitter', 'txjitter', 'rtt'}:
                    if re.fullmatch(r'\d{1,10}(?:\.\d{1,10})?', raw):
                        params[key] = raw
            if not params:
                return None
            value = ';'.join(f'{key}={number}' for key, number in params.items())
        else:
            return None
        data.update(Variable=variable, Value=value)
    data['EventTime'] = time.time()
    return data


class CallLogs:
    """Forward only source locations and fixed categories for known call tags."""
    def __init__(self, path=Path('/var/log/asterisk/oduist')):
        self.path = path
        self.channels = OrderedDict()
        self.offset = 0

    def link(self, event):
        key = event['Value'][3:-1]
        self.channels[key] = (time.monotonic(), event['Uniqueid'])
        self.channels.move_to_end(key)
        if len(self.channels) > 4096:
            self.channels.popitem(last=False)

    def read(self):
        if not self.path.is_file():
            return []
        rows = []
        with self.path.open('r+b') as stream:
            size = stream.seek(0, 2)
            if size < self.offset:
                self.offset = 0
            position = stream.seek(max(self.offset, size - 256 * 1024))
            for line in stream.readlines(256 * 1024):
                if not line.endswith(b'\n'):
                    break
                position += len(line)
                match = LOG_ENTRY.search(line[:256])
                if not match:
                    continue
                level, tag, source, number = match.groups()
                linked = self.channels.get(tag.decode())
                if not linked or time.monotonic() - linked[0] > 21600:
                    continue
                message = line[:2048].lower()
                category = next((title for needle, title in MESSAGES.items() if needle in message), '')
                rows.append(dict(Event='AsteriskLog', Uniqueid=linked[1], EventTime=time.time(),
                                 Level=level.decode(), Source=source.decode(), LogID=tag.decode(),
                                 Line=(number or b'').decode(), Category=category))
                if len(rows) == 100:
                    break
            # readlines() is ahead of the last processed line after a full batch.
            self.offset = position
            if size >= 1024 * 1024 and (position >= size or size >= 4 * 1024 * 1024):
                # The logger appends. Keep the private scratch copy bounded,
                # but finish a burst first unless it outpaces the reader.
                stream.truncate(0)
                self.offset = 0
        return rows

    async def run(self, odoo):
        while True:
            try:
                for event in await asyncio.to_thread(self.read):
                    odoo.enqueue_event(event)
            except Exception as exc:
                LOG.warning('PBX log collection unavailable (%s)', type(exc).__name__)
            await asyncio.sleep(1)
