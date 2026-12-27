from unittest.mock import AsyncMock, MagicMock

import pytest
from pydantic import ValidationError

from connect_asterisk_agent import pbx
from connect_asterisk_agent.constants import event_passes
from connect_asterisk_agent.dialplan import generate, Snapshot
from connect_asterisk_agent.sip import check_sources


def profile():
    return dict(protocol=1, revision=3, trunks=[
        dict(id=1, host='carrier.example', transport='tls', port=5061,
             login='account', password='testing1', register=True, did_source='to',
             caller_source='pai', did_strip=2, did_prepend='+', caller_strip=2, caller_prepend='+',
             options=dict(proxy='edge.example', codecs=['alaw', 'g722'], media='sdes',
                          qualify=45, dtmf='info', rewrite=False)),
        dict(id=2, host='carrier.example', ingress=1, transport='tcp')],
        routes=[dict(direction='in', trunk=1, match='+15550101', target='201'),
                dict(direction='in', trunk=2, match='+15550102', target='202')],
        destinations=[dict(number='201', kind='user', peers=[
            dict(login='desk', password='testlab', transport='tls', options=dict(media='sdes'))]),
            dict(number='202', kind='user', peers=[
                dict(login='web', password='testlab', transport='webrtc')])])


def test_sip_profile_and_shared_ingress(tmp_path):
    generate(Snapshot(**profile()), tmp_path)
    sip = (tmp_path / 'pjsip.conf').read_text()
    assert sip.count('type=identify') == 1
    assert 'identify_by=ip' in sip and 'match=edge.example' in sip
    assert sip.count(r'outbound_proxy=sip:edge.example:5061\;transport=tls\;lr') == 3
    assert 'allow=alaw,g722' in sip and 'qualify_frequency=45' in sip
    assert 'dtmf_mode=info' in sip and 'rewrite_contact=no' in sip
    assert 'webrtc=yes' in sip and 'dtls_auto_generate_cert=yes' in sip
    assert sip.count('media_encryption=sdes') == 2
    assert r'server_uri=sip:carrier.example:5061\;transport=tls' in sip
    plan = (tmp_path / 'extensions.conf').read_text()
    assert 'CHANNEL(pjsip,secure)' in plan
    assert '[in-2]' not in plan and '[in-1]\nexten => h,1,NoOp()' in plan
    assert 'PJSIP_HEADER(read,To)' in plan and 'PJSIP_HEADER(read,P-Asserted-Identity)' in plan
    assert 'PBX_RESULT=+${PBX_DIGITS:2}' in plan
    assert 'PBX_PROVIDER=provider-2' in plan and 'Goto(pbx,202,1)' in plan
    assert 'Goto(pbx,${' not in plan
    assert 'account' not in plan and 'testing1' not in plan


@pytest.mark.parametrize('bad', [
    {'transport': 'tcp'}, {'options': {'proxy': 'foo\n[bad]'}}, {'options': {'codecs': []}},
    {'options': {'codecs': ['ulaw', 'ulaw']}}, {'options': {'media': 'dtls'}},
    {'options': {'qualify': -1}}, {'options': {'dtmf': 'bogus'}}, {'ingress': 2},
    {'caller_source': 'Contact'}, {'did_prepend': '123,4'}, {'did_strip': 21}])
def test_bad_profiles(bad):
    data = profile()
    data['trunks'][0].update(bad)
    with pytest.raises(ValidationError):
        Snapshot(**data)


def test_did_conflict_and_dns_alias(monkeypatch):
    data = profile()
    data['routes'][0]['match'] = data['routes'][1]['match']
    with pytest.raises(ValidationError):
        Snapshot(**data)
    data = profile()
    data['trunks'][1].pop('ingress')
    monkeypatch.setattr('socket.getaddrinfo', lambda *args, **kw: [(None, None, None, None, ('192.0.2.1', 0))])
    with pytest.raises(ValueError):
        check_sources(Snapshot(**data).trunks)


def test_tls_opt_in_and_mandatory_verification(tmp_path, monkeypatch):
    (tmp_path / 'fullchain.pem').touch()
    assert not pbx.sip_tls(tmp_path, '')
    (tmp_path / 'sip').mkdir()
    for name in ('fullchain.pem', 'privkey.pem', 'ca.pem'):
        (tmp_path / 'sip' / name).touch()
    config = pbx.sip_tls(tmp_path, 'local_net=10.0.0.0/8\n')
    assert 'verify_server=yes' in config and 'bind=0.0.0.0:5061' in config
    assert 'method=tlsv1_2' in config and 'local_net=' in config
    monkeypatch.setattr(pbx, 'cli', lambda op: 'Transport:  transport-tls    tls 0 0 0.0.0.0:5061')
    assert pbx.tls_available()
    monkeypatch.setattr(pbx, 'cli', lambda op: 'Transport:  transport-wss    wss 0 0 0.0.0.0:5060')
    assert not pbx.tls_available()


def test_identity_markers_only_for_managed_calls():
    for variable in ('PBX_DID', 'PBX_CALLER', 'PBX_PROVIDER'):
        event = dict(Event='VarSet', Variable=variable, Value='123')
        assert event_passes(event, managed=True)
        assert not event_passes(event)
        assert not event_passes(dict(event, Value=''), managed=True)


@pytest.mark.asyncio
async def test_first_boot_without_revision(monkeypatch, tmp_path):
    monkeypatch.setattr(pbx, 'HOME', tmp_path)
    monkeypatch.setattr(pbx, 'MAIL', tmp_path)
    monkeypatch.setattr(pbx, 'cli', lambda op: 'No objects found.')
    client = MagicMock()
    client.get = AsyncMock()
    client.post = AsyncMock(return_value={'ok': True})
    await pbx.Publisher().sync(client, 0)
    client.get.assert_not_called()
    report = client.post.call_args.args[1]
    assert report['revision'] == 0 and not report['sip_tls']


@pytest.mark.parametrize('header,label', [('network', 'caller-done'), ('from', 'bad-number')])
def test_withheld_caller_survives_default_rewriting(tmp_path, header, label):
    data = profile()
    data['trunks'][0].update(caller_source=header, caller_strip=0)
    generate(Snapshot(**data), tmp_path)
    plan = (tmp_path / 'extensions.conf').read_text()
    rewrite = plan.split('Set(PBX_CALLER=)')[1].split('Set(CALLERID(num)=')[0]
    assert rewrite.count(']?' + label + ')') == 4
