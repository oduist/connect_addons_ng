from unittest.mock import MagicMock, patch

from odoo.addons.connect import compat
from odoo.tests import tagged
from odoo.exceptions import ValidationError
from odoo.tools import mute_logger

from ..models.settings import LivekitNotFound
from .common import LivekitTestCommon


@tagged('at_install', '-post_install')
class TestLivekitNumber(LivekitTestCommon):

    def setUp(self):
        super().setUp()
        self.trunk = self._create_trunk(inbound_trunk_sid='ST_in')
        self.agent = self._create_agent()
        self.room = self.env['connect.livekit.room'].create({'name': 'R'})

    def _create(self, **kwargs):
        vals = {
            'phone_number': '+15550000001',
            'trunk': self.trunk.id,
            'destination': 'user',
            'user': self.admin_user.connect_user.id,
        }
        vals.update(kwargs)
        return self.env['connect.livekit.number'].create(vals)

    def test_e164_constraint(self):
        with self.assertRaises(ValidationError):
            self._create(phone_number='0000')

    def test_destination_user_requires_user(self):
        with self.assertRaises(ValidationError):
            self._create(destination='user', user=False)

    def test_write_clears_other_targets(self):
        number = self._create()
        number.write({'destination': 'agent', 'agent': self.agent.id})
        self.assertFalse(number.user)
        self.assertFalse(number.room)
        self.assertEqual(number.agent, self.agent)

    def test_dispatch_request_user_individual(self):
        number = self._create()
        request = number._dispatch_rule_request().dispatch_rule
        self.assertTrue(
            request.rule.dispatch_rule_individual.room_prefix.startswith(
                'did-{}-'.format(number.id)))
        self.assertEqual(request.trunk_ids, ['ST_in'])
        self.assertEqual(request.numbers, [number.phone_number])
        self.assertFalse(request.inbound_numbers)

    def test_dispatch_request_agent_has_explicit_dispatch(self):
        number = self._create(
            destination='agent', user=False, agent=self.agent.id)
        request = number._dispatch_rule_request().dispatch_rule
        self.assertTrue(request.room_config.agents)
        self.assertEqual(
            request.room_config.agents[0].agent_name, 'connect-livekit-agent')

    def test_get_number_for_room(self):
        number = self._create()
        room_name = 'did-{}-abcd'.format(number.id)
        self.assertEqual(
            self.env['connect.livekit.number']._get_number_for_room(room_name),
            number)
        self.assertFalse(
            self.env['connect.livekit.number']._get_number_for_room(
                'meet-x'))

    def test_reassign_trunk_pushes_old_and_new_trunks(self):
        number = self._create()
        new_trunk = self._create_trunk(name='New Trunk')
        self.settings.sudo().set_param('livekit_auto_sync', True)
        pushed = []

        def _push_inbound(trunks):
            pushed.extend(trunks.ids)

        with patch.object(
                type(self.env['connect.livekit.trunk']),
                '_push_inbound', _push_inbound):
            with patch.object(
                    type(self.env['connect.livekit.number']),
                    '_push_dispatch_rule', lambda numbers: True):
                number.write({'trunk': new_trunk.id})
        self.assertIn(self.trunk.id, pushed)
        self.assertIn(new_trunk.id, pushed)

    def test_sibling_dispatch_follows_recreated_trunk(self):
        first = self._create()
        self.settings.sudo().set_param('livekit_auto_sync', True)
        requests = []

        def push(path, *args):
            if path == 'sip.update_inbound_trunk' and args[0] == 'ST_in':
                raise LivekitNotFound('gone')
            if path == 'sip.create_dispatch_rule':
                requests.append(args[0].dispatch_rule)
            elif path == 'sip.update_dispatch_rule':
                requests.append(args[1])
            return MagicMock(sip_trunk_id='ST_new', sip_dispatch_rule_id='SD')

        with self.mock_api(side_effect=push):
            second = self._create(phone_number='+15550000002')
            self.assertEqual({rule.numbers[0] for rule in requests},
                             {first.phone_number, second.phone_number})
            self.assertTrue(all(list(rule.trunk_ids) == ['ST_new']
                                for rule in requests))
            requests.clear()
            second.unlink()
            self.assertEqual([rule.numbers[0] for rule in requests],
                             [first.phone_number])

    def test_dial_in_room_survives_an_empty_room(self):
        self._create(destination='room', user=False, room=self.room.id)
        closed = self.env['connect.livekit.room'].create({'name': 'Once'})
        for room in (self.room, closed):
            room.state = 'active'
            self.env['connect.call']._on_livekit_webhook({
                'event': 'room_finished', 'room': {'name': room.room_name}})
        self.assertEqual(self.room.state, 'draft')
        self.assertEqual(closed.state, 'finished')

    def test_deleted_destination_does_not_break_sync(self):
        number = self._create(destination='room', user=False, room=self.room.id)
        number.dispatch_rule_sid = 'SD_old'
        self.room.unlink()
        compat.invalidate_recordset(number)
        with self.mock_api() as api:
            number._push_dispatch_rule()
        self.assertEqual([c.args[0] for c in api.call_args_list],
                         ['sip.delete_dispatch_rule'])
        self.assertFalse(number.dispatch_rule_sid)

    def test_trunk_without_did_is_not_pushed(self):
        # LiveKit refuses a second inbound trunk without numbers.
        self.trunk.inbound_addresses = '192.0.2.1'
        with self.mock_api() as api:
            self.trunk._push_inbound()
        self.assertEqual([c.args[0] for c in api.call_args_list],
                         ['sip.delete_trunk'])
        self.assertFalse(self.trunk.inbound_trunk_sid)

    @mute_logger('odoo.sql_db')
    def test_used_trunk_is_kept_on_the_server(self):
        self._create()
        with self.mock_api() as api, self.assertRaises(Exception):
            with self.env.cr.savepoint():
                self.trunk.unlink()
        api.assert_not_called()

    def test_retired_server_does_not_block_deletion(self):
        number = self._create()
        number.dispatch_rule_sid = 'SD_in'
        self.settings.sudo().set_param('livekit_auto_sync', True)
        with self.mock_api(side_effect=ValidationError('unreachable')):
            with self.assertRaises(ValidationError):
                number.unlink()
            self.settings.sudo().set_param('livekit_auto_sync', False)
            number.unlink()
            self.trunk.unlink()
            self.room.state = 'active'
            self.room.unlink()
        self.assertFalse(number.exists())
        self.assertFalse(self.trunk.exists())
        self.assertFalse(self.room.exists())

    def test_refused_outbound_push_keeps_inbound_routing(self):
        number = self._create()
        number.dispatch_rule_sid = 'SD_in'
        self.env['connect.livekit.outgoing_callerid'].create({
            'friendly_name': 'Main', 'number': '+15550000009',
            'trunk': self.trunk.id})
        self.settings.sudo().set_param('livekit_auto_sync', True)

        def _api(path, *args):
            if path == 'sip.create_outbound_trunk':
                raise ValidationError('invalid address')
            return MagicMock(sip_trunk_id=args[0], sip_dispatch_rule_id=args[0])

        with self.mock_api(side_effect=_api) as api:
            with self.assertRaises(ValidationError):
                self.trunk.outbound_address = 'sip:carrier.example.com'
        # The SIDs stored in Odoo stay valid after the rollback.
        self.assertEqual(
            [call.args[0] for call in api.call_args_list],
            ['sip.update_inbound_trunk', 'sip.update_dispatch_rule',
             'sip.create_outbound_trunk'])
        self.assertFalse(self.run_livekit_rollback())

    def test_rollback_deletes_created_resources(self):
        self.trunk.inbound_trunk_sid = False
        self.settings.sudo().set_param('livekit_auto_sync', True)
        with self.mock_api(return_value=MagicMock(
                sip_trunk_id='ST_new', sip_dispatch_rule_id='SD_new')):
            self._create()
        undone = self.run_livekit_rollback()
        self.assertEqual([call[0] for call in undone],
                         ['sip.delete_trunk', 'sip.delete_dispatch_rule'])
        self.assertEqual(undone[0][1].sip_trunk_id, 'ST_new')
        self.assertEqual(undone[1][1].sip_dispatch_rule_id, 'SD_new')

    def test_failed_import_deletes_created_resources(self):
        # The import rolls back to a savepoint and the request commits.
        self.trunk.inbound_trunk_sid = False
        self.settings.sudo().set_param('livekit_auto_sync', True)
        columns = ['phone_number', 'trunk/.id', 'destination', 'user/.id']
        rows = [[phone, str(self.trunk.id), 'user', str(self.connect_user.id)]
                for phone in ('+15550000001', 'invalid')]
        with self.mock_api(return_value=MagicMock(
                sip_trunk_id='ST_new', sip_dispatch_rule_id='SD_new')):
            result = self.env['connect.livekit.number'].load(columns, rows)
        self.assertFalse(result['ids'])
        undone = self.run_livekit_rollback('postcommit')
        self.assertEqual([call[0] for call in undone],
                         ['sip.delete_trunk', 'sip.delete_dispatch_rule'])

    def test_commit_keeps_created_resources(self):
        self.trunk.inbound_trunk_sid = False
        self.settings.sudo().set_param('livekit_auto_sync', True)
        with self.mock_api(return_value=MagicMock(
                sip_trunk_id='ST_new', sip_dispatch_rule_id='SD_new')):
            self._create()
        self.assertFalse(self.run_livekit_rollback('postcommit'))

    def test_search_by_name(self):
        record = self._create(phone_number='+15557778888', friendly_name='Front')
        Model = self.env[record._name]
        for term in ('7778888', 'Front'):
            self.assertEqual(
                Model.search([('name', 'ilike', term)]), record)
            self.assertEqual(
                [res[0] for res in Model.name_search(term)], [record.id])
        self.assertNotIn(record, Model.search([('name', 'not ilike', 'Front')]))
