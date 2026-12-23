"""Simulate the exact Ethernet/IPv4/UDP framing written by res_pjsip_logger."""
import asyncio
import os
import struct
import threading
from unittest.mock import AsyncMock, MagicMock

import pytest

from connect_asterisk_agent import capture
from connect_asterisk_agent.trace import sip_key


def packet(data):
    header = struct.pack('<IHHIIII', 0xA1B2C3D4, 2, 4, 0, 0, 65535, 1)
    frame = (b'\0' * 12 + b'\x08\x00\x45' + b'\0' * 8 + b'\x11' + b'\0' * 2 +
             b'\xc0\x00\x02\x01' + b'\0' * 4 + struct.pack('!HHHH', 5060, 0, 8 + len(data), 0) + data)
    return header + struct.pack('<IIII', 1800000000, 123, len(frame), len(frame)) + frame


def test_minimal_packet_projection_and_truncation():
    raw = packet(b'INVITE sip:SECRET@pbx SIP/2.0\r\nAuthorization: Digest SECRET\r\n'
                 b'Call-ID: PRIVATE\r\nCSeq: 110 INVITE\r\n\r\nSECRET')
    out = capture.extract(raw)
    assert out == dict(skipped=0, truncated=False, packets=[
        dict(src='192.0.2.1', dst='0.0.0.0', sport=5060, dport=0, sec=1800000000, usec=123,
             method='INVITE', code=0, seq=110, dialog=sip_key(b'PRIVATE'))])
    assert capture.extract(raw[:-1])['truncated']
    assert capture.extract(raw + raw[24:] * 1001)['truncated']
    assert capture.extract(packet(b'OTHER bad SIP/2.0\r\nCSeq: 1 OTHER\r\ni: example\r\n\r\n'))['skipped'] == 1
    row = capture.extract(packet(b'SIP/2.0 403 SECRET\r\ni: PRIVATE\r\nCSeq: 1 REGISTER\r\n\r\n'))['packets'][0]
    assert row['code'] == 403 and row['method'] == 'REGISTER' and 'SECRET' not in str(row)
    with pytest.raises(ValueError):
        capture.extract(b'not a capture')


@pytest.mark.asyncio
async def test_one_offer_and_one_local_run(monkeypatch):
    agent = capture.Capture()
    odoo = MagicMock()
    odoo.post = AsyncMock(side_effect=[{'active': True}, {'active': False}])
    local = MagicMock(return_value={'packets': [], 'skipped': 0, 'truncated': False})
    monkeypatch.setattr(capture, 'collect', local)
    agent.offer(odoo, {'capture': 'invalid'})
    assert agent.task is None
    for _ in range(2):
        agent.offer(odoo, {'capture': 'a' * 32})
    await asyncio.wait_for(agent.task, 2)
    assert [c.args[1]['state'] for c in odoo.post.call_args_list] == ['begin', 'done']
    assert agent.stop.is_set()
    local.assert_called_once()


@pytest.mark.asyncio
async def test_expired_capture_never_touches_logger(monkeypatch):
    odoo = MagicMock()
    odoo.post = AsyncMock(return_value={'active': False})
    local = MagicMock()
    monkeypatch.setattr(capture, 'collect', local)
    await capture.Capture()._run(odoo, 'a' * 32)
    local.assert_not_called()


@pytest.mark.parametrize('message', [
    b'INVITE', b'SIP/2.0 700 unknown\r\nCSeq: 1 INVITE\r\ni: id', b'BYE sip:user SIP/2.0',
    b'ACK sip:user SIP/2.0\r\nCSeq: 2147483648 ACK\r\ni: id',
])
def test_skip_invalid_signaling_but_keep_following_packet(message):
    valid = packet(b'SIP/2.0 200 OK\r\nCSeq: 1 INVITE\r\ni: id\r\n\r\n')
    raw = packet(message + b'\r\n\r\n') + valid[24:] + bytes(32)
    parsed = capture.extract(raw)
    assert parsed['skipped'] == 1
    assert not parsed['truncated']
    assert [row['code'] for row in parsed['packets']] == [200]


def test_disable_logger_retries_transient_cli_failure(monkeypatch):
    disabled = MagicMock(stdout='PJSIP Logging disabled')
    cli = MagicMock(side_effect=[OSError(), MagicMock(stdout='Not ready'), disabled])
    monkeypatch.setattr(capture.subprocess, 'run', cli)
    capture._stop()
    assert [c.args[0] for c in cli.call_args_list] == [['asterisk', '-rx', 'pjsip set logger off']] * 3
    cli.side_effect = OSError()
    with pytest.raises(RuntimeError, match='disable'):
        capture._stop()
    assert cli.call_count == 6


@pytest.mark.skipif(not hasattr(os, 'memfd_create'), reason='Linux managed image only')
def test_capture_seals_buffer_and_disables_logger_on_exception(monkeypatch):
    actions = []
    descriptor = None

    def logger(operation, expected):
        nonlocal descriptor
        actions.append(operation)
        if operation.startswith('pcap '):
            descriptor = int(operation.rsplit('/', 1)[-1])
        elif operation == 'on':
            assert os.fstat(descriptor).st_size == capture.LIMIT
            with pytest.raises(OSError):
                os.ftruncate(descriptor, capture.LIMIT + 1)
            raise RuntimeError('logger test')

    monkeypatch.setattr(capture, '_logger', logger)
    with pytest.raises(RuntimeError, match='logger test'):
        capture.collect(threading.Event())
    assert actions[:2] == ['off', 'verbose off'] and actions[-2:] == ['on', 'off']
    with pytest.raises(OSError):
        os.fstat(descriptor)


async def test_capture_cancellation_shuts_down_active_worker(monkeypatch):
    agent = capture.Capture()
    started, finished = threading.Event(), threading.Event()

    def collect(stop):
        started.set()
        if stop.wait(3):
            finished.set()

    monkeypatch.setattr(capture, 'collect', collect)
    client = MagicMock(post=AsyncMock(return_value={'active': True}))
    agent.offer(client, {'capture': 'c' * 32})
    try:
        assert await asyncio.to_thread(started.wait, 2)
    finally:
        await agent.close()
    assert agent.task.cancelled()
    assert await asyncio.to_thread(finished.wait, 2)
    client.post.assert_awaited_once()


async def test_report_retries_without_restarting_capture(monkeypatch):
    client = MagicMock(post=AsyncMock(side_effect=[{'active': True}, OSError(), OSError(), OSError(), {}]))
    worker = MagicMock(return_value={'packets': [], 'skipped': 0, 'truncated': False})
    monkeypatch.setattr(capture, 'collect', worker)
    monkeypatch.setattr(capture.asyncio, 'sleep', AsyncMock())
    await capture.Capture()._run(client, 'd' * 32)
    worker.assert_called_once()
    assert [c.args[1]['state'] for c in client.post.await_args_list] == [
        'begin', 'done', 'done', 'done', 'failed']
