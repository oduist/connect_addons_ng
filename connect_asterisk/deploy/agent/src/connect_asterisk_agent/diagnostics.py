"""Bounded observations of the running managed PBX. No external commands."""
import math
import os
from pathlib import Path
import re
import stat
import time


# PJSIP can print a truncated contact URI. Only the local AOR name matters.
CONTACT = re.compile(r'^\s*Contact:\s+([^/\s]+)/.*?\s+[a-fA-F0-9]{10}\s+'
                     r'(Avail|Unavail|NonQual|Unknown|Created|Unkn)\s+(\S+)\s*$', re.M)
REGISTRATION = re.compile(r'^\s*(provider-[0-9]+)/sips?:\S+\s+\S+\s+'
                          r'(Registered|Unregistered|Rejected|Stopped)\b', re.M)
LABELS = {'monitor': 'recordings', 'voicemail': 'voicemail'}


def _rows(text, pattern):
    text = re.sub(r'\x1b\[[0-9;]*m', '', text).strip()
    if text == 'No objects found.':
        return {}
    count = re.search(r'Objects found:\s*(\d+)$', text)
    rows = pattern.findall(text)
    if not count or len(rows) != int(count[1]):
        raise ValueError('Incomplete PJSIP response')
    return {key: values for key, *values in rows}


def peers(stable, contacts, registrations):
    """Derive presence from the applied peer list, never an unpublished draft."""
    import json
    checks = stable / 'checks.json'
    if not checks.exists():
        return None
    data = json.loads(checks.read_text())
    registered = data.get('registrations')
    if registered is None:
        # A previous image may have written the active revision.
        registered = re.findall(r'^\[(provider-\d+)\]\ntype=registration$',
                                (stable / 'pjsip.conf').read_text(), re.M)
    try:
        aors = _rows(contacts, CONTACT)
        regs = _rows(registrations, REGISTRATION)
    except ValueError:
        # A partial response must not turn every phone into a false outage.
        return None
    readings = []
    for key in data['peers']:
        status, rtt = aors.get(key, ('Missing', 'nan'))
        try:
            latency = float(rtt)
        except ValueError:
            latency = None
        if status != 'Avail' or latency is None or not math.isfinite(latency) or latency < 0:
            latency = None
        if key in registered:
            state = regs.get(key, ['Unregistered'])[0].lower()
        elif key.startswith('provider-'):
            state = 'reachable' if status == 'Avail' else 'unreachable'
            if status in ('NonQual', 'Unkn', 'Created', 'Unknown'):
                state = 'unmonitored'
        else:
            state = 'offline' if status == 'Missing' else 'registered'
        if status == 'Unavail' and state in ('reachable', 'registered'):
            state = 'unreachable'
        readings.append({'peer': key, 'state': state, 'latency_ms': latency})
    return readings


class DiskUsage:
    """Sample at most once per minute and never follow configuration symlinks."""
    def __init__(self, home, spool, logs=Path('/var/log/asterisk')):
        self.home, self.spool, self.logs = home, spool, logs
        self.last = None
        self.data = {}

    def sample(self, limit=50000, budget=2.0):
        start = time.monotonic()
        if self.last is not None and start - self.last < 60:
            return self.data
        totals = dict(config=0, events=0, recordings=0, voicemail=0, logs=0, partial=False)
        stack = [(self.home, 'config'), (self.logs, 'logs')]
        stack += [(self.spool / folder, key) for folder, key in LABELS.items()]
        while stack:
            folder, key = stack.pop()
            try:
                if folder.is_symlink() or not folder.exists():
                    continue
                with os.scandir(folder) as entries:
                    for entry in entries:
                        if limit <= 0 or time.monotonic() - start > budget:
                            totals['partial'] = True
                            stack.clear()
                            break
                        limit -= 1
                        if entry.is_dir(follow_symlinks=False):
                            stack.append((Path(entry.path), key))
                            continue
                        info = entry.stat(follow_symlinks=False)
                        if stat.S_ISREG(info.st_mode):
                            category = ('events' if folder == self.home and
                                        entry.name.startswith('events.sqlite') else key)
                            totals[category] += info.st_size
            except OSError:
                totals['partial'] = True
        self.data, self.last = totals, start
        return totals
