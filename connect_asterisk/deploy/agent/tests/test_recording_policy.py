from unittest.mock import AsyncMock, MagicMock

import pytest
from pydantic import ValidationError

from connect_asterisk_agent.__main__ import ami_loop
from connect_asterisk_agent.dialplan import generate, Snapshot


def test_selective_bridged_policy(tmp_path):
    phone = dict(number='201', kind='user', recording='never',
                 peers=[dict(login='desk', transport='udp', password='pass')])
    queue = dict(number='700', kind='queue', members=['201'])
    spec = dict(protocol=1, revision=5, record=True, record_default=False,
                destinations=[phone, queue], trunks=[dict(id=1, host='example.org'),
                dict(id=2, ingress=1, host='sip.example.org', recording='always')],
                routes=[dict(direction='in', trunk=2, target='700'),
                        dict(direction='out', trunk=1, backup=2)])
    generate(Snapshot(**spec), tmp_path)
    sip = (tmp_path / 'pjsip.conf').read_text()
    plan = (tmp_path / 'extensions.conf').read_text()
    assert 'set_var=PBX_DEVICE_RECORD=never' in sip and 'set_var=PBX_DEVICE_RECORD=always' in sip
    assert 'Set(__PBX_FROM_RECORD=always)' in plan.split('[in-1]')[1]
    assert plan.count('U(pbx-record)') == 3 and ',,pbx-record)' in plan
    assert plan.count('MixMonitor(') == 1
    decision = plan.split('[pbx-record]')[1]
    assert decision.index('never') < decision.index('always') < decision.index('MixMonitor(')
    generate(Snapshot(**dict(spec, record=False)), tmp_path)
    assert 'MixMonitor(' not in (tmp_path / 'extensions.conf').read_text()
    phone['recording'] = 'bad'
    with pytest.raises(ValidationError):
        Snapshot(**spec)


async def test_scoped_recording_stops_at_bridge_leave():
    async def events():
        for i in [1, 2, 3]:
            event = dict(Uniqueid=str(i), Channel='PJSIP/desk-0000000' + str(i))
            if i != 3:
                yield dict(event, Event='VarSet', Variable='PBX_SCOPED_RECORD', Value='1')
            if i == 2:
                yield dict(event, Event='Hangup')
            yield dict(event, Event='BridgeLeave')
            yield dict(event, Event='BridgeLeave')
    ami = MagicMock(action=AsyncMock(), events=events)
    handler = MagicMock(managed=True)
    await ami_loop(handler, ami)
    ami.action.assert_awaited_once_with(dict(Action='StopMixMonitor', Channel='PJSIP/desk-00000001'), timeout=2)
    ami.action.reset_mock()
    await ami_loop(MagicMock(managed=False), ami)
    assert not ami.action.called
