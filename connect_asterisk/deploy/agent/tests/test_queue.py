from unittest.mock import AsyncMock, MagicMock

import pytest
from pydantic import ValidationError

from connect_asterisk_agent import queue_status
from connect_asterisk_agent.dialplan import generate, Snapshot
from connect_asterisk_agent.http_server import managed_action


async def test_queue_status_matches_only_static_observed_devices():
    ami = MagicMock(is_connected=True)
    member = dict(Event='QueueMember', Queue='q700', Membership='static', Location='PJSIP/101',
                  Status='1', InCall='0', Paused='0', CallsTaken='3')
    ami.action = AsyncMock(side_effect=[[
        dict(Event='QueueParams', Queue='q700', Calls='2', Completed='3'),
        member, dict(member, Location='PJSIP/provider-1'), dict(member, Location='Local/x'),
        dict(member, Location='PJSIP/102', Membership='dynamic'),
        dict(member, Location='PJSIP/x\r\n'), dict(member, Queue='sales')],
        {'Response': 'Success'}])
    data = await queue_status.observe(ami)
    assert list(data) == ['700'] and data['700']['waiting'] == 2
    assert list(data['700']['members']) == ['101']
    await queue_status.reconcile(ami, data, {'700': {'101': 'ready', '102': 'offline'}})
    assert ami.action.await_count == 1
    await queue_status.reconcile(ami, data, {'700': {'101': 'break'}, '999': {'101': 'offline'}})
    action = dict(Action='QueuePause', Queue='q700', Interface='PJSIP/101', Paused='true', Reason='Oduist break')
    ami.action.assert_awaited_with(action)
    assert not managed_action(action)
    ami.is_connected = False
    assert await queue_status.observe(ami) is None


def test_queue_timers_and_escalation(tmp_path):
    queue = dict(kind='queue', number='700', members=['101'], wrap=30, ring_in_use=True,
                 announce=60, estimate=True, rounds=2, escalation='400', callback='101')
    spec = dict(protocol=1, revision=3, destinations=[
        dict(number='101', kind='user', owner=1, peers=[dict(login='101', password='pass', transport='udp')]),
        dict(number='400', kind='conference'), queue])
    generate(Snapshot(**spec), tmp_path)
    plan = (tmp_path / 'extensions.conf').read_text()
    cfg = (tmp_path / 'queues.conf').read_text()
    assert 'wrapuptime=30' in cfg and 'ringinuse=yes' in cfg and 'announce-holdtime=yes' in cfg
    assert 'PBX_QUEUE_INFO=3-700' in plan and 'Set(QUEUESTATUS=ESCALATED)' in plan
    assert 'Gosub(rounds-700' in plan and 'Queue(q700,tnb(' in plan
    for changes in (dict(rounds=0), dict(frequency=5), dict(announce=0), dict(callback='400'),
                    dict(escalation='700'), dict(wrap=-1)):
        with pytest.raises(ValidationError):
            Snapshot(**dict(spec, destinations=spec['destinations'][:-1] + [dict(queue, **changes)]))
