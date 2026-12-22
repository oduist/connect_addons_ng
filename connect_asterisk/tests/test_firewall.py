"""SIP filtering uses no Odoo privileges and never touches the test host firewall."""
import asyncio
from ipaddress import IPv4Address
from unittest.mock import patch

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
