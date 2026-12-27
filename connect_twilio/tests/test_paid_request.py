"""The SQL retry boundary must not repeat a paid HTTP request."""

from unittest.mock import Mock, patch

from odoo.exceptions import ValidationError
from odoo.tests import tagged
from odoo.tools.misc import Callbacks

from ..models.twilio_api import paid_request
from .common import TwilioTestCommon


@tagged('at_install', '-post_install')
class TestPaidRequest(TwilioTestCommon):
    def setUp(self):
        super().setUp()
        # Simulate BaseCursor's hook ordering without committing test data.
        self.cr = self.env.cr
        for name in ('postcommit', 'prerollback', 'postrollback'):
            self.startPatcher(patch.object(self.cr, name, Callbacks()))
        self.submit = Mock(side_effect=[{'sid': 'first'}, {'sid': 'second'}, {'sid': 'third'}])

    def _send(self, text='private', operation='CreateMessage', document=7):
        return paid_request(self.env, operation, ('res.partner', document), {'body': text}, self.submit)

    def _rollback(self):
        self.cr.postcommit.clear()
        self.cr.prerollback.run()
        self.cr.postrollback.run()

    def _commit(self):
        self.cr.prerollback.clear()
        self.cr.postrollback.clear()
        self.cr.postcommit.run()

    def test_repeat_only_the_rolled_back_receipts(self):
        first = self._send()
        first['sid'] = 'edited'
        second = self._send()
        self.assertEqual(second['sid'], 'second')
        self.assertNotIn('private', repr(self.cr.postcommit.data))
        self._rollback()
        self._rollback()
        self.assertEqual(self._send()['sid'], 'first')
        self._rollback()
        self.assertEqual(self._send()['sid'], 'first')
        self.assertEqual(self._send(), second)
        self.assertEqual(self.submit.call_count, 2)
        self._commit()
        self.assertEqual(self._send()['sid'], 'third')

    def test_changed_request_can_never_consume_the_confirmation(self):
        self._send()
        for change in ({'document': 8}, {'text': 'different'}, {'operation': 'CreateCall'}):
            self._rollback()
            with self.assertRaises(ValidationError):
                self._send(**change)
        self._rollback()
        self.env['connect.settings'].set_param('account_sid', 'AC' + '1a' * 16)
        with self.assertRaises(ValidationError):
            self._send()
        self.submit.assert_called_once()

    def test_missing_acknowledgment_is_not_a_license_to_redial(self):
        self.submit.side_effect = TimeoutError()
        with self.assertRaises(TimeoutError):
            self._send(operation='CreateCall')
        self._rollback()
        with self.assertRaises(ValidationError):
            self._send(operation='CreateCall')
        self.submit.assert_called_once()
