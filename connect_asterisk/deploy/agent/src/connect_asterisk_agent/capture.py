"""One bounded, administrator-requested PJSIP capture. Linux managed image only."""
import asyncio
import fcntl
import ipaddress
import logging
import os
import re
import struct
import subprocess
import threading
import time

from .trace import sip_key


LOG = logging.getLogger(__name__)
PATH = '/asterisk/api/capture'
LIMIT = 4 * 1024 * 1024
MAX_PACKETS = 1000
SECONDS = 30
METHODS = {'INVITE', 'ACK', 'BYE', 'CANCEL', 'OPTIONS', 'REGISTER', 'PRACK',
           'UPDATE', 'INFO', 'MESSAGE', 'NOTIFY', 'SUBSCRIBE', 'REFER', 'PUBLISH'}


def _packet(frame):
    # Asterisk renders PJSIP packets as Ethernet/IP/UDP irrespective of transport.
    if len(frame) < 42 or frame[12:15] != b'\x08\x00\x45' or frame[23] != 17:
        return None
    src = str(ipaddress.IPv4Address(frame[26:30]))
    dst = str(ipaddress.IPv4Address(frame[30:34]))
    sport, dport = struct.unpack_from('!HH', frame, 34)
    header = frame[42:].partition(b'\r\n\r\n')[0]
    first = header.partition(b'\r\n')[0].split()
    if len(first) < 2:
        return None
    response = first[0] == b'SIP/2.0'
    if response and not re.fullmatch(rb'[1-6]\d\d', first[1]):
        return None
    seq = re.search(rb'^CSeq:[ \t]*(\d{1,10})[ \t]+([A-Z]+)[ \t]*\r?$', header, re.I | re.M)
    call = re.search(rb'^(?:Call-ID|i):[ \t]*([^\r\n]{1,512})\r?$', header, re.I | re.M)
    if not seq or not call:
        return None
    method = seq[2].decode().upper()
    if method not in METHODS or (not response and first[0] != method.encode()):
        return None
    if int(seq[1]) > 2 ** 31 - 1:
        return None
    return dict(src=src, dst=dst, sport=sport, dport=dport, method=method, seq=int(seq[1]),
                code=int(first[1]) if response else 0, dialog=sip_key(call[1]))


def extract(raw):
    """Emit only typed signaling metadata, never a body, URI or header value."""
    if len(raw) < 24 or raw[:4] != b'\xd4\xc3\xb2\xa1' or struct.unpack_from('<I', raw, 20)[0] != 1:
        raise ValueError('Unsupported PJSIP capture format')
    pos = 24
    rows = []
    skipped = 0
    truncated = False
    while pos + 16 <= len(raw):
        sec, usec, length, original = struct.unpack_from('<IIII', raw, pos)
        pos += 16
        if not length:
            break
        if pos + length > len(raw) or len(rows) >= MAX_PACKETS:
            truncated = True
            break
        if length == original and length <= 65535 and usec < 1000000:
            row = _packet(raw[pos:pos + length])
        else:
            row = None
        if row:
            rows.append(dict(row, sec=sec, usec=usec))
        else:
            skipped += 1
        pos += length
    return {'packets': rows, 'skipped': skipped, 'truncated': truncated}


def _logger(operation, expected):
    result = subprocess.run(['asterisk', '-rx', 'pjsip set logger ' + operation],
                            capture_output=True, timeout=3, text=True, check=True)
    if expected not in result.stdout.lower():
        raise RuntimeError('PJSIP logger unavailable')


def _stop():
    for _ in range(3):
        try:
            _logger('off', 'logging disabled')
            return
        except (RuntimeError, subprocess.SubprocessError, OSError):
            pass
    raise RuntimeError('Could not disable the PJSIP logger')


def collect(stop):
    """The PBX and its agent have the same UID. Never create a raw file on disk."""
    fd = os.memfd_create('oduist-signaling', os.MFD_CLOEXEC | os.MFD_ALLOW_SEALING)
    try:
        try:
            _stop()
            _logger('verbose off', 'verbose has been disabled')
            _logger(f'pcap /proc/{os.getpid()}/fd/{fd}', 'logging to pcap file')
            # The logger opened the file with wb. Seal growth before enabling it.
            os.ftruncate(fd, LIMIT)
            fcntl.fcntl(fd, fcntl.F_ADD_SEALS, fcntl.F_SEAL_GROW)
            deadline = time.monotonic() + SECONDS
            if not stop.is_set():
                _logger('on', 'logging enabled')
                stop.wait(max(0, deadline - time.monotonic()))
        finally:
            _stop()
        return extract(os.pread(fd, LIMIT, 0))
    finally:
        os.close(fd)


class Capture:
    def __init__(self):
        self.task = None
        self.stop = threading.Event()

    def offer(self, odoo, reply):
        key = reply.get('capture') if isinstance(reply, dict) else None
        if (isinstance(key, str) and re.fullmatch(r'[0-9a-f]{32}', key)
                and (self.task is None or self.task.done())):
            self.stop.clear()
            self.task = asyncio.create_task(self._run(odoo, key), name='sip-capture')

    async def close(self):
        self.stop.set()
        if self.task and not self.task.done():
            self.task.cancel()
            await asyncio.gather(self.task, return_exceptions=True)

    async def _run(self, odoo, key):
        async def report(state, **data):
            return await odoo.post(PATH, dict(key=key, state=state, **data))

        try:
            if not (await report('begin')).get('active'):
                return
            worker = asyncio.create_task(asyncio.to_thread(collect, self.stop))
            try:
                while not worker.done():
                    if (await asyncio.wait([worker], timeout=3))[0]:
                        break
                    try:
                        if not (await report('check')).get('active'):
                            self.stop.set()
                    except Exception:
                        # The worker deadline does not depend on network availability.
                        continue
                result = await worker
            finally:
                self.stop.set()
            for attempt in range(3):
                try:
                    await report('done', **result)
                    return
                except Exception:
                    if attempt == 2:
                        raise
                    await asyncio.sleep(2)
        except Exception as exc:
            LOG.warning('PJSIP capture failed (%s)', type(exc).__name__)
            try:
                await report('failed')
            except Exception:
                pass
