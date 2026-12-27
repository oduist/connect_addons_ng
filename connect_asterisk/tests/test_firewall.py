"""SIP filtering uses no Odoo privileges and never touches the test host firewall."""
import asyncio
from ipaddress import IPv4Address
import json
from pathlib import Path
import tempfile
from unittest.mock import MagicMock, patch

from odoo.tests import TransactionCase, tagged

from ..deploy.firewall import firewall


def event(kind='ChallengeResponseFailed', ip='192.0.2.10', **fields):
    return dict({
        'Service': 'PJSIP', 'Event': kind,
        'LocalAddress': 'IPV4/UDP/192.0.2.1/5060',
        'RemoteAddress': f'IPV4/UDP/{ip}/51000',
    }, **fields)


@tagged('post_install', '-at_install', 'connect_asterisk')
class TestSIPFirewall(TransactionCase):
    def test_sliding_window_and_separate_sources(self):
        policy = firewall.Policy({})
        for now in (0, 10, 20, 30, 60):
            self.assertIsNone(policy.observe(event(), now))
        self.assertIsNone(policy.observe(event(ip='192.0.2.11'), 61))
        self.assertEqual(policy.observe(event('InvalidAccountID'), 62), IPv4Address('192.0.2.10'))
        self.assertEqual(len(policy.failures), 1)

    def test_challenge_and_success(self):
        policy = firewall.Policy({'SIP_MAX_FAILURES': '2'})
        for now in range(10):
            self.assertIsNone(policy.observe(event('ChallengeSent'), now))
        self.assertFalse(policy.failures)
        policy.observe(event('InvalidPassword'), 10)
        policy.observe(event('SuccessfulAuth', UsingPassword='1'), 11)
        self.assertIsNone(policy.observe(event(), 12))
        policy.observe(event('SuccessfulAuth', UsingPassword='0'), 13)
        self.assertEqual(policy.observe(event(), 14), IPv4Address('192.0.2.10'))

    def test_only_direct_sip(self):
        policy = firewall.Policy({'SIP_MAX_FAILURES': '1'})
        for message in (
            event(Service='AMI'), event('Newchannel'), event(ip='127.0.0.1'),
            event(ip='192.0.2.1'), event(ip='0.0.0.0'), event(ip='224.0.0.1'),
            event(RemoteAddress=None), event(ip='192.0.2.2;reboot'),
            event(RemoteAddress='IPV6/UDP/::1/5060'),
            event(RemoteAddress='IPV4/WS/192.0.2.2/5810'),
            event(RemoteAddress='IPV4/UDP/192.0.2.2/99999'),
            event(LocalAddress='IPV4/UDP/192.0.2.1/8088'),
            event(LocalAddress='IPV4/TCP/192.0.2.1/5060'),
        ):
            self.assertIsNone(policy.observe(message, 1))
        tcp = event(RemoteAddress='IPV4/TCP/192.0.2.10/12345',
                    LocalAddress='IPV4/TCP/192.0.2.1/5060')
        self.assertEqual(policy.observe(tcp, 2), IPv4Address('192.0.2.10'))

    def test_direct_tls_only(self):
        for proto in ('TLS', 'TCP'):
            tls = event(RemoteAddress=f'IPV4/{proto}/192.0.2.10/12345',
                        LocalAddress=f'IPV4/{proto}/192.0.2.1/5061')
            self.assertEqual(firewall.source(tls), IPv4Address('192.0.2.10'))
        self.assertIsNone(firewall.source(event(LocalAddress='IPV4/UDP/192.0.2.1/5061')))

    def test_exemptions_and_restart(self):
        policy = firewall.Policy({'SIP_MAX_FAILURES': '1',
                                  'SIP_TRUSTED_NETWORKS': '198.51.100.0/24, 192.0.2.10'})
        self.assertIsNone(policy.observe(event(), 10))
        self.assertIsNone(policy.observe(event(ip='198.51.100.42'), 11))
        with patch.object(firewall, 'ipset', return_value=(
            'create oduist_pbx_ban4 hash:ip family inet timeout 3600\n'
            'add oduist_pbx_ban4 198.51.100.42 timeout 10\n'
            'add oduist_pbx_ban4 192.0.2.20 timeout 10\n'
        )) as command:
            firewall.release_trusted(policy)
            self.assertEqual(command.call_count, 2)
            command.assert_called_with('del', firewall.BAN_SET, '198.51.100.42', '-exist')

    def test_bounded_counters(self):
        policy = firewall.Policy({'SIP_MAX_FAILURES': '2'})
        with patch.object(firewall, 'MAX_SOURCES', 2):
            for ip in ('192.0.2.10', '192.0.2.11', '192.0.2.12', '192.0.2.10'):
                self.assertIsNone(policy.observe(event(ip=ip), 1))
            self.assertEqual(len(policy.failures), 2)

    def test_invalid_configuration(self):
        for key, value in (('SIP_TRUSTED_NETWORKS', 'invalid'),
                           ('SIP_MAX_FAILURES', '-1'), ('SIP_BAN_SECONDS', '0'),
                           ('SIP_WINDOW_SECONDS', '3601'), ('SIP_BAN_SECONDS', '2147484')):
            with self.assertRaises(ValueError):
                firewall.Policy({key: value})

    def test_kernel_command(self):
        class Client:
            async def events(self):
                yield event('ChallengeSent')
                yield event(AccountID='untrusted; data')

        policy = firewall.Policy({'SIP_MAX_FAILURES': '1', 'SIP_BAN_SECONDS': '42'})
        with patch.object(firewall.subprocess, 'run') as command, self.assertLogs(firewall.LOG):
            asyncio.run(firewall.consume(Client(), policy))
            command.assert_called_once_with(
                ['ipset', 'add', firewall.BAN_SET, '192.0.2.10', 'timeout', '42', '-exist'],
                check=True, text=True, stdout=firewall.subprocess.PIPE, timeout=5)

    def test_manual_network_policy(self):
        for text in ('0.0.0.0/0', '127.0.0.1', '192.0.2.1/24', '::1', '192.0.2.1 -exist'):
            with self.assertRaises(ValueError):
                firewall.Policy({'SIP_BLOCKED_NETWORKS': text})
        with self.assertRaises(ValueError):
            firewall.Policy({'SIP_BLOCKED_NETWORKS': '192.0.2.0/24',
                             'SIP_TRUSTED_NETWORKS': '192.0.2.1'})
        nets = firewall.networks('192.0.2.1\n198.51.100.0/24')
        with patch.object(firewall, 'ipset') as command, patch.object(
                firewall.subprocess, 'run') as restore:
            firewall.replace_blocks(nets)
            self.assertIn('192.0.2.1/32', restore.call_args.kwargs['input'])
            command.assert_any_call('swap', 'oduist_pbx_stage4', firewall.BLOCK_SET)
            command.reset_mock()
            restore.side_effect = OSError()
            with self.assertRaises(OSError):
                firewall.replace_blocks(nets)
            self.assertNotIn('swap', [args[0][0] for args in command.call_args_list])

    def test_policy_cache_trusted_release_and_atomic_update(self):
        values = {'SIP_MAX_FAILURES': 8, 'SIP_WINDOW_SECONDS': 30, 'SIP_BAN_SECONDS': 120,
                  'SIP_TRUSTED_NETWORKS': '192.0.2.0/24', 'SIP_BLOCKED_NETWORKS': '198.51.100.0/24'}
        payload = {'revision': 'a' * 32, 'policy': values}
        policy = firewall.Policy({})
        policy.observe(event(), 15)
        bans = 'add %s 192.0.2.10 timeout 18\nadd %s 203.0.113.8 timeout 20' % ((firewall.BAN_SET,) * 2)
        with tempfile.TemporaryDirectory() as home, patch.object(
                firewall, 'CACHE', Path(home) / 'policy.json'), patch.object(
                firewall, 'replace_blocks') as blocks, patch.object(firewall, 'ipset', return_value=bans) as ipset:
            firewall.apply_policy(policy, payload)
            self.assertEqual(json.loads(firewall.CACHE.read_text()), payload)
            self.assertFalse(policy.failures)
            self.assertEqual((policy.threshold, policy.window, policy.duration), (8, 30, 120))
            self.assertTrue(policy.exempt(IPv4Address('192.0.2.200')))
            ipset.assert_any_call('del', firewall.BAN_SET, '192.0.2.10', '-exist')
            self.assertEqual(ipset.call_count, 2)
            blocks.assert_called_once_with(policy.blocked)
            restored = firewall.Policy({})
            firewall.apply_policy(restored, json.loads(firewall.CACHE.read_text()), persist=False)
            self.assertEqual(restored.revision, policy.revision)
            for bad in (dict(payload, revision=''), dict(payload, policy={}),
                        dict(payload, policy=dict(values, SIP_BLOCKED_NETWORKS='192.0.2.1'))):
                with self.assertRaises(ValueError):
                    firewall.apply_policy(policy, bad)
            blocks.side_effect = OSError('kernel unavailable')
            with self.assertRaises(OSError):
                firewall.apply_policy(policy, dict(payload, revision='b' * 32))
            self.assertEqual(policy.revision, payload['revision'])
            self.assertEqual(json.loads(firewall.CACHE.read_text()), payload)

    def test_report_current_release_and_recovery_of_service_rules(self):
        policy = firewall.Policy({})
        policy.revision = 'b' * 32
        ip = '192.0.2.10'
        acl = MagicMock()
        acl.report.return_value = {'active': '', 'trial': ''}
        payload = {'revision': policy.revision, 'release': [ip], 'acl': {'rules': {}}}
        active = f'create {firewall.BAN_SET} hash:ip\nadd {firewall.BAN_SET} {ip} timeout 15\n'
        active += f'add {firewall.BAN_SET} 203.0.113.9 timeout 0'
        acl.reconcile.side_effect = [OSError('not ready'), None]
        with patch.object(firewall, 'exchange', return_value=payload) as exchange, patch.object(
                firewall, 'ipset', return_value=active) as ipset:
            firewall.sync(policy, False, acl)
            self.assertTrue(acl.error)
            self.assertEqual(exchange.call_args.args[0], {
                'ami': False, 'applied': policy.revision, 'total': 1, 'acl': acl.report.return_value,
                'bans': [{'ip': ip, 'ttl': 15, 'reason': 'Authentication failure'}]})
            ipset.assert_any_call('del', firewall.BAN_SET, ip, '-exist')
            firewall.sync(policy, True, acl)
            self.assertFalse(acl.error)

    def test_exchange_posts_to_the_configured_database_without_redirects(self):
        with patch.dict('os.environ', {'ODOO_URL': 'https://office.example/', 'AGENT_TOKEN': 'test-token'}), \
                patch.object(firewall, 'build_opener') as opener:
            reply = opener.return_value.open.return_value.__enter__.return_value
            reply.read.return_value = b'{"ok": true}'
            self.assertEqual(firewall.exchange({'ami': True}), {'ok': True})
            request = opener.return_value.open.call_args.args[0]
            self.assertEqual(request.full_url, 'https://office.example/asterisk/api/firewall')
            self.assertEqual(request.get_header('Authorization'), 'Bearer test-token')
            self.assertEqual(json.loads(request.data), {'ami': True})
            self.assertIsNone(opener.call_args.args[1].redirect_request())
            reply.read.assert_called_once_with(131072)

    def test_stale_release_never_releases_new_ban(self):
        policy = firewall.Policy({})
        policy.revision = 'a' * 32
        response = {'revision': policy.revision, 'release': ['192.0.2.10']}
        with patch.object(firewall, 'exchange', return_value=response), patch.object(
                firewall, 'active_bans', side_effect=[{'192.0.2.10': 30}, {'192.0.2.10': 600}]), patch.object(
                firewall, 'ipset') as command:
            firewall.sync(policy, True)
            command.assert_not_called()


@tagged('post_install', '-at_install', 'connect_asterisk')
class TestFirewallManagement(TransactionCase):
    def setUp(self):
        super().setUp()
        self.fw = self.env.ref('connect_asterisk.sip_firewall')
        self.report = {'applied': '', 'ami': True, 'total': 1, 'bans': [
            {'ip': '192.0.2.10', 'ttl': 180, 'reason': 'InvalidPassword'}]}

    def test_permissions(self):
        from odoo.tests import new_test_user
        from odoo.exceptions import AccessError
        employee = new_test_user(self.env, login='fw-employee', groups='connect.group_user')
        admin = new_test_user(self.env, login='fw-admin', groups='connect.group_admin')
        self.fw._sync(self.report)
        for rec in (self.fw, self.fw.ban_ids, self.fw.log_ids):
            with self.assertRaises(AccessError):
                rec.with_user(employee).read()
        with self.assertRaises(AccessError):
            self.fw.with_user(employee).write({'threshold': 3})
        with self.assertRaises(AccessError):
            self.fw.ban_ids.with_user(employee).action_release()
        with self.assertRaises(AccessError):
            self.fw.log_ids.with_user(admin).unlink()
        with self.assertRaises(AccessError):
            self.fw.with_user(admin).write({'applied': 'forged'})
        self.fw.with_user(admin).write({'threshold': 3})
        self.fw.ban_ids.with_user(admin).action_release()
        self.assertIn(admin, self.fw.log_ids.actor_id)

    def test_policy_and_release(self):
        from odoo.exceptions import ValidationError
        self.fw.write({'blocked': '203.0.113.0/24', 'duration': 7200})
        with self.assertRaises(ValidationError), self.env.cr.savepoint():
            self.fw.write({'trusted': '203.0.113.42'})
        response = self.fw._sync(self.report)
        self.assertEqual(self.fw.state, 'pending')
        self.assertEqual(response['policy']['SIP_BAN_SECONDS'], 7200)
        self.report['applied'] = response['revision']
        self.fw.ban_ids.action_release()
        self.assertEqual(self.fw._sync(self.report)['release'], ['192.0.2.10'])
        self.assertEqual(self.fw.state, 'active')
        self.report.update(total=0, bans=[])
        self.assertFalse(self.fw._sync(self.report)['release'])
        self.assertFalse(self.fw.ban_ids)
        self.assertIn('Ban removed', self.fw.log_ids.mapped('action'))

    def test_release_beyond_the_reported_limit(self):
        self.fw._sync(self.report)
        self.fw.ban_ids.action_release()
        rows = [{'ip': f'10.0.{i // 256}.{i % 256}', 'ttl': 180, 'reason': 'InvalidPassword'}
                for i in range(512)]
        response = self.fw._sync(dict(self.report, total=513, bans=rows))
        self.assertEqual(response['release'], ['192.0.2.10'])

    def test_report_validation_and_renewal(self):
        self.fw._sync(self.report)
        self.fw.ban_ids.action_release()
        self.report['bans'][0]['ttl'] = 3600
        self.assertFalse(self.fw._sync(self.report)['release'])
        self.assertFalse(self.fw.ban_ids.pending)
        self.report['total'] = 0
        with self.assertRaises(ValueError):
            self.fw._sync(self.report)
        self.assertEqual(len(self.fw.ban_ids), 1)

    def test_worker_survives_damaged_cache_and_failed_ban(self):
        async def events():
            yield event()
            yield event(ip='192.0.2.11')

        policy = firewall.Policy({'SIP_MAX_FAILURES': '1'})
        with patch.object(firewall, 'ipset', side_effect=[
                firewall.subprocess.CalledProcessError(1, 'ipset'), '']):
            asyncio.run(firewall.consume(MagicMock(events=events), policy))
        self.assertEqual(list(policy.reasons), ['192.0.2.11'])

        class Started(Exception):
            pass

        ami = MagicMock()
        ami.AMIClient.side_effect = Started
        with tempfile.TemporaryDirectory() as home, patch.object(
                firewall, 'CACHE', Path(home) / 'policy.json'), patch.dict(
                'sys.modules', ami=ami), patch.dict(
                'os.environ', ODOO_URL='https://odoo.invalid', AGENT_TOKEN='test'), patch.object(
                firewall, 'ConfigParser'):
            for damaged in ('', '[]', '{}'):
                firewall.CACHE.write_text(damaged)
                with self.assertRaises(Started):
                    asyncio.run(firewall.run())
