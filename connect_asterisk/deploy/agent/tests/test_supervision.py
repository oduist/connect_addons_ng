from unittest.mock import AsyncMock, MagicMock

import pytest
from pydantic import ValidationError

from connect_asterisk_agent import supervision as sup
from connect_asterisk_agent.constants import event_passes
from connect_asterisk_agent.dialplan import generate, Snapshot
from connect_asterisk_agent.http_server import managed_action


META = dict(revision=4, supervision={'101': dict(owner=1, listen=True), '102': dict(owner=2, target=True)})
REF = 'ab' * 16
DATA = dict(ref=REF, revision=4, actor=1, phone='101', target='1234.1', mode='whisper')
EMPLOYEE = dict(Uniqueid='1234.1', Channel='PJSIP/102-00000001', ChannelStateDesc='Up', BridgeId='1')
CARRIER = dict(Uniqueid='1234.2', Channel='PJSIP/provider-3-00000002', ChannelStateDesc='Up', BridgeId='1')


async def test_exact_session():
    ami = MagicMock(action=AsyncMock(side_effect=[[EMPLOYEE, CARRIER],
                        dict(Response='Success', Value='oduist-coaching'), dict(Response='Success')]))
    assert await sup.request_session(ami, META, DATA)
    action = ami.action.await_args.args[0]
    assert action['Variable'] == 'PBX_WATCH=1234.1' and action['Channel'] == 'PJSIP/101'
    assert action['ChannelId'] == 'pbx-coach-' + REF and action['Exten'] == 'whisper'
    assert action['Context'] == 'pbx-coach' and not managed_action(action)


async def test_unauthorized_or_changed_calls_never_originate():
    ami = MagicMock(action=AsyncMock())
    for change in [dict(phone='102'), dict(actor=2), dict(revision=5), dict(mode='barge'),
                   dict(target='x\n'), dict(ref='x'), dict(Variable='args'), dict(actor=True)]:
        assert not await sup.request_session(ami, META, dict(DATA, **change))
    assert not ami.action.called
    for rows in [[], [EMPLOYEE], [EMPLOYEE, CARRIER, CARRIER], [EMPLOYEE, dict(CARRIER, BridgeId='2')],
                 [dict(EMPLOYEE, ChannelStateDesc='Ringing'), CARRIER],
                 [dict(EMPLOYEE, Channel='PJSIP/101-00000001'), CARRIER],
                 [dict(EMPLOYEE, Channel='PJSIP/103-00000001'), CARRIER],
                 [EMPLOYEE, dict(CARRIER, Channel='PJSIP/101-00000002')], [EMPLOYEE, CARRIER]]:
        ami.action = AsyncMock(side_effect=[rows, dict(Response='Success', Value='')])
        assert not await sup.request_session(ami, META, DATA)
        assert not any(c.args[0]['Action'] == 'Originate' for c in ami.action.await_args_list)


def test_lifecycle_and_dialplan(tmp_path):
    uid = 'pbx-coach-' + REF
    assert sup.session_event(dict(Uniqueid='1234.1')) is None
    assert sup.session_event(dict(Uniqueid=uid, Event='Newstate')) == {}
    assert sup.session_event(dict(SpyerUniqueid=uid, Event='ChanSpyStart'))['State'] == 'active'
    assert sup.session_event(dict(Uniqueid=uid, Event='Hangup'))['State'] == 'ended'
    for var in ['PBX_RATING', 'PBX_REVIEWING', 'PBX_MONITOR_OK']:
        event = dict(Event='VarSet', Variable=var, Value='1')
        assert event_passes(event, managed=True) and not event_passes(event)
    phone = dict(number='101', kind='user', owner=1, supervisor=True,
                 peers=[dict(login='101', password='pass', transport='udp')])
    params = dict(protocol=1, revision=3, destinations=[phone])
    with pytest.raises(ValidationError):
        Snapshot(**dict(params, destinations=[dict(phone, owner=None)]))
    spec = Snapshot(**params)
    assert sup.permissions(spec)['101']['listen']
    generate(spec, tmp_path)
    plan = (tmp_path / 'extensions.conf').read_text()
    assert '[pbx-coach]' in plan and plan.count('ChanSpy(') == 2 and 'include => pbx-coach' not in plan
    assert '[pbx-review]' not in plan


def test_notices_gate_coaching_and_cascades(tmp_path, monkeypatch):
    from connect_asterisk_agent import dialplan
    monkeypatch.setattr(dialplan, 'audio', lambda data: b'content')
    params = dict(protocol=1, revision=3, media={'1': 'sound'},
                  destinations=[dict(number='101', kind='user', owner=1, coachable=True,
                                     peers=[dict(login='101', password='pass', transport='udp')])],
                  trunks=[dict(id=1, host='example.org')],
                  routes=[dict(direction='in', trunk=1, target='101', cascade=True, notice=1, survey=1),
                          dict(direction='in', trunk=1, target='101', closed='101', windows=[[1, 2]]),
                          dict(direction='out', trunk=1, notice=1)])
    generate(Snapshot(**params), tmp_path)
    plan = (tmp_path / 'extensions.conf').read_text()
    assert plan.count('Set(PBX_MONITOR_OK=0)') == 2 and plan.count('Set(PBX_REVIEW=)') == 2
    assert plan.rindex('Set(PBX_REVIEW=)') < plan.index('EPOCH')
    assert 'U(pbx-notice^1)' in plan
    notice = plan.split('[pbx-notice]')[1]
    assert notice.index('PLAYBACKSTATUS') < notice.index('MASTER_CHANNEL(SPYGROUP)') < notice.index('PBX_MONITOR_OK')
    assert 'Read(PBX_VOTE' in plan
