from odoo.addons.connect import compat
from datetime import timedelta
from uuid import uuid4

from odoo import fields
from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tests import tagged

from .audio_common import AudioCommon
from .insights_http import InsightsHTTP


@tagged('at_install', '-post_install')
class TestVoiceInsights(AudioCommon):
    def setUp(self):
        super().setUp()
        self.room_sid = 'CF' + uuid4().hex
        self.service = InsightsHTTP(self.account, self.leg_sid, self.room_sid)
        self.http.side_effect = self.service
        self.leg.status = 'completed'
        self.settings.write({'twilio_insights_enabled': True, 'twilio_insights_changes': True,
                             'twilio_insights_annotations': True, 'twilio_insights_reports': True})

    def test_operator_reads_only_matching_quality(self):
        self.call.action_twilio_call_quality()
        self.assertIn('High packet loss', self.call.twilio_iv_card)
        card = self.call.with_user(self.owner).twilio_iv_card
        self.assertIn('Jitter 28.5 ms', card)
        self.assertNotIn('192.0.2.77', card)
        self.assertNotIn(self.leg_sid, card)
        self.assertEqual(self.service.requests[-1][3]['ProcessingState'], 'all')
        self.assertFalse(compat.has_access(self.call.with_user(self.other), 'read'))
        with self.assertRaises(AccessError):
            self.leg.with_user(self.owner).read(['twilio_iv_quality'])
        self.http.reset_mock()
        for operation in ('action_twilio_quality', 'action_twilio_samples', 'action_twilio_review_annotation',
                          'action_twilio_annotate', 'action_twilio_participant_quality'):
            with self.assertRaises(AccessError):
                getattr(self.leg.with_user(self.owner), operation)()
        with self.assertRaises(AccessError):
            self.call.with_user(self.owner).action_twilio_call_quality()
        with self.assertRaises(AccessError):
            self.settings.with_user(self.owner).action_twilio_sync_quality()
        self.http.assert_not_called()

    def test_gates_and_scope_before_fetch(self):
        self.settings.twilio_insights_enabled = False
        with self.assertRaises(AccessError):
            self.leg.action_twilio_quality()
        self.settings.twilio_insights_enabled = True
        self.leg.status = 'in-progress'
        with self.assertRaises(UserError):
            self.leg.action_twilio_quality()
        self.leg.status = 'completed'
        self.http.assert_not_called()
        self.service.features['advanced_features'] = False
        with self.assertRaises(UserError):
            self.leg.action_twilio_samples()
        self.assertEqual(self.http.call_count, 1)
        self.service.features.update(advanced_features=True, account_sid='AC' + uuid4().hex)
        with self.assertRaises(UserError):
            self.leg.action_twilio_quality()
        self.assertEqual(self.http.call_count, 2)

    def test_bulk_matching_no_new_channels_or_downgrades(self):
        self.settings.write({'twilio_iv_route': 'inbound', 'twilio_iv_kind': 'carrier',
                             'twilio_iv_tag': 'high_packet_loss'})
        self.service.second_page = True
        self.settings.action_twilio_sync_quality()
        first = self.leg.twilio_iv_quality
        self.assertTrue(self.leg.twilio_iv_final)
        args = self.service.requests[-1][3]
        self.assertEqual(args['PageToken'], 'second')
        self.assertEqual(args['HasTag'], 'true')
        self.service.summary.update(tags=['high_latency'])
        self.settings.action_twilio_sync_quality()
        self.assertEqual(self.leg.twilio_iv_quality, first)
        self.assertIn('0 local connections', self.settings.twilio_iv_sync_status)
        self.assertEqual(args['Direction'], 'inbound')
        self.assertIn('StartTime', args)
        self.service.summary.update(processing_state='partial', tags=[])
        self.leg.action_twilio_quality()
        self.assertEqual(self.leg.twilio_iv_quality, first)
        other = 'CA' + uuid4().hex
        self.service.summary['call_sid'] = other
        self.settings.action_twilio_sync_quality()
        self.assertFalse(self.leg.search([('sid', '=', other)]))
        with self.assertRaises(UserError):
            self.leg.action_twilio_quality()
        self.service.summary['account_sid'] = 'AC' + uuid4().hex
        with self.assertRaises(UserError):
            self.settings.action_twilio_sync_quality()
        self.assertEqual(self.leg.twilio_iv_quality, first)

    def test_bounded_extra_call_filters_are_typed_and_cleared(self):
        self.settings.twilio_iv_call_filters = (
            'CallState=completed\nFrom=+12025550131\nTo=+12025550132\nFromCarrier=One\nToCarrier=Two\n'
            'FromCountryCode=US\nToCountryCode=CA\nVerifiedCaller=true\nAbnormalSession=false\n'
            'AnsweredBy=human\nAnsweredByAnnotation=human\nConnectivityIssueAnnotation=dropped_call\n'
            'QualityIssueAnnotation=choppy_robotic,echo\nCallScoreAnnotation=1,2\nSpamAnnotation=false')
        self.settings.action_twilio_sync_quality()
        query = self.service.requests[-1][3]
        self.assertEqual(query['From'], '+12025550131')
        self.assertEqual(query['VerifiedCaller'], 'true')
        self.assertEqual(query['AbnormalSession'], 'false')
        self.assertEqual(query['CallScoreAnnotation'], '1,2')
        self.assertFalse(self.settings.twilio_iv_call_filters)
        bundle = 'BU' + uuid4().hex
        self.settings.twilio_iv_call_filters = (
            'BrandedEnabled=true\nBrandedLogo=true\nBrandedType=in_band\nBrandedCallReason=Service\n'
            'BrandedUseCase=Support\nBrandedBundleSid=%s\nVoiceIntegrityEnabled=true\n'
            'VoiceIntegrityUseCase=customer_support\nVoiceIntegrityBundleSid=%s\n'
            'BusinessProfileIdentity=direct_customer\nBusinessProfileIndustry=technology\n'
            'BusinessProfileBundleSid=%s\nBusinessProfileType=primary' % (bundle, bundle, bundle))
        self.settings.action_twilio_sync_quality()
        query = self.service.requests[-1][3]
        self.assertEqual(query['VoiceIntegrityBundleSid'], bundle)
        self.assertEqual(query['BrandedUseCase'], 'Support')
        self.assertEqual(query['BusinessProfileType'], 'primary')

    def test_no_scope_or_pagination_override_in_filters(self):
        for value in ('Subaccount=' + self.account, 'Page=8', 'HasTag=high_latency', 'VerifiedCaller=maybe',
                      'From=https://other.invalid', 'CallState=busy\nCallState=completed'):
            self.settings.twilio_iv_call_filters = value
            with self.assertRaises(ValidationError):
                self.settings.action_twilio_sync_quality()
        self.http.assert_not_called()

    def test_conference_filter_contract(self):
        self._room()
        self.settings.twilio_iv_room_filters = (
            'ConferenceSid=%s\nFriendlyName=support\nMixerRegion=us1\nTags=high_jitter\n'
            'DetectedIssues=call_quality\nEndReason=last_participant_left' % self.room_sid)
        self.settings.action_twilio_sync_conferences()
        query = self.service.requests[-1][3]
        self.assertEqual(query['ConferenceSid'], self.room_sid)
        self.assertEqual(query['MixerRegion'], 'us1')
        self.assertEqual(query['EndReason'], 'last_participant_left')
        self.assertFalse(self.settings.twilio_iv_room_filters)

    def test_samples_second_page_and_privacy(self):
        self.leg.write({'twilio_iv_edge': 'sdk_edge', 'twilio_iv_direction': 'both'})
        self.service.second_page = True
        self.leg.action_twilio_samples()
        self.assertIn('31600', self.leg.twilio_iv_events)
        self.assertNotIn('secret', self.leg.twilio_iv_events)
        self.assertIn('Minimum MOS 3.2', self.leg.twilio_iv_metrics)
        self.assertIn('Peak RTT 87 ms', self.leg.twilio_iv_metrics)
        args = self.service.requests[-1][3]
        self.assertEqual((args['PageToken'], args['Edge'], args['Direction']), ('second', 'sdk_edge', 'both'))
        self.leg.twilio_iv_edge = 'carrier_edge'
        self.assertFalse(self.leg.twilio_iv_events)
        self.service.metric['call_sid'] = 'CA' + uuid4().hex
        with self.assertRaises(UserError):
            self.leg.action_twilio_samples()
        self.assertFalse(self.leg.twilio_iv_events)
        self.service.query = 'https://other.invalid/private'
        with self.assertRaises(UserError):
            self.leg.action_twilio_samples()

    def test_reviewed_change_is_account_specific(self):
        self.settings.write({'twilio_iv_advanced': 'off', 'twilio_iv_trace': 'on',
                             'twilio_iv_approval': 'Privacy review 854'})
        self.settings.action_twilio_insights_check()
        self.assertIn('Voice Trace on', self.settings.twilio_iv_review_preview)
        with self.assertRaises(UserError):
            self.settings.action_twilio_insights_apply()
        reviewed = self.settings.with_context(twilio_review_revision=self.settings.twilio_iv_review_revision)
        self.service.features['voice_trace'] = True
        with self.assertRaises(UserError):
            reviewed.action_twilio_insights_apply()
        self.service.features['voice_trace'] = False
        reviewed.action_twilio_insights_apply()
        self.assertEqual(self.service.requests[-1][2], {'AdvancedFeatures': 'false', 'VoiceTrace': 'true'})
        self.assertIn('Voice Trace on', self.settings.twilio_iv_status)
        self.assertFalse(self.settings.twilio_iv_review_revision)
        with self.assertRaises(UserError):
            reviewed.action_twilio_insights_apply()

    def test_rejected_feature_change_keeps_the_choice(self):
        self.settings.write({'twilio_iv_advanced': 'off', 'twilio_iv_trace': 'on',
                             'twilio_iv_approval': 'Privacy review 855'})
        self.settings.action_twilio_insights_check()
        self.service.reject = 400
        with self.assertRaisesRegex(UserError, r'rejected the change \(20001\)'):
            self.settings.with_context(
                twilio_review_revision=self.settings.twilio_iv_review_revision).action_twilio_insights_apply()
        self.assertEqual(self.settings.twilio_iv_advanced, 'off')
        self.assertTrue(self.settings.twilio_iv_approval)

    def test_switching_accounts_disables_all_writes(self):
        self.settings.action_twilio_insights_check()
        self.settings.account_sid = 'AC' + uuid4().hex
        self.assertFalse(self.settings.twilio_insights_enabled)
        self.assertFalse(self.settings.twilio_insights_reports)
        self.assertFalse(self.settings.twilio_insights_changes)
        self.assertFalse(self.settings.twilio_insights_annotations)
        self.assertFalse(self.settings.twilio_iv_status)
        with self.assertRaises(AccessError):
            self.leg.action_twilio_quality()

    def test_review_annotation_detects_drift_then_publishes_all_fields(self):
        self.leg.write({'twilio_iv_answer': 'human', 'twilio_iv_connectivity': 'dropped_call',
                        'twilio_iv_score': '4', 'twilio_iv_spam': 'no', 'twilio_iv_issues': 'echo,low_volume',
                        'twilio_iv_comment': 'Reviewed in QA', 'twilio_iv_incident': 'QA-12'})
        self.leg.action_twilio_review_annotation()
        self.assertNotIn('secret', self.leg.twilio_iv_annotation)
        reviewed = self.leg.with_context(twilio_review_revision=self.leg.twilio_iv_note_revision)
        self.service.feedback['comment'] = 'Changed outside Connect'
        with self.assertRaises(UserError):
            reviewed.action_twilio_annotate()
        self.leg.action_twilio_review_annotation()
        reviewed = self.leg.with_context(twilio_review_revision=self.leg.twilio_iv_note_revision)
        self.settings.twilio_insights_annotations = False
        with self.assertRaises(AccessError):
            reviewed.action_twilio_annotate()
        self.settings.twilio_insights_annotations = True
        reviewed.action_twilio_annotate()
        self.assertIn('Score 4/5', self.leg.twilio_iv_annotation)
        self.assertIn('Echo', self.leg.twilio_iv_annotation)
        self.assertFalse(self.leg.twilio_iv_comment)
        self.assertFalse(self.leg.twilio_iv_note_revision)
        self.assertEqual(self.service.requests[-1][2]['Spam'], 'false')
        self.assertEqual(sum(m == 'POST' for m, *_ in self.service.requests), 1)

    def test_rejected_annotation_keeps_the_feedback(self):
        self.settings.twilio_insights_annotations = True
        self.leg.twilio_iv_score = '3'
        self.leg.action_twilio_review_annotation()
        self.service.reject = 400
        with self.assertRaisesRegex(UserError, 'rejected the annotation .20001.'):
            self.leg.with_context(
                twilio_review_revision=self.leg.twilio_iv_note_revision).action_twilio_annotate()
        self.assertEqual(self.leg.twilio_iv_score, '3')

    def test_reject_unsafe_feedback_and_unknown_result(self):
        for key, value in [('twilio_iv_comment', 'Email admin@example.org'),
                           ('twilio_iv_comment', 'Call +1 202 555 0135'),
                           ('twilio_iv_incident', 'https://example.org'),
                           ('twilio_iv_issues', 'no_quality_issue,echo')]:
            self.leg[key] = value
            with self.assertRaises(ValidationError):
                self.leg.action_twilio_review_annotation()
            self.leg[key] = False
        self.leg.twilio_iv_score = '3'
        self.leg.action_twilio_review_annotation()
        self.service.timeout = True
        reviewed = self.leg.with_context(twilio_review_revision=self.leg.twilio_iv_note_revision)
        reviewed.action_twilio_annotate()
        self.assertIn('unconfirmed', self.leg.twilio_iv_annotation)
        self.assertNotIn('secret', self.leg.twilio_iv_annotation)
        with self.assertRaises(UserError):
            reviewed.action_twilio_annotate()

    def _room(self):
        now = fields.Datetime.now()
        room = self.env['connect.twilio.conference'].create({
            'call_id': self.call.id, 'root_id': self.leg.id, 'sid': self.room_sid,
            'account_sid': self.account, 'caller_id': '+12025550131', 'ended_at': now, 'state': 'completed'})
        self.leg.write({'twilio_room_id': room.id, 'twilio_member_user': self.owner.id,
                        'twilio_joined_at': now - timedelta(minutes=5), 'twilio_left_at': now})
        return room

    def test_conference_summaries_and_members(self):
        room = self._room()
        self.service.second_page = True
        self.settings.action_twilio_sync_conferences()
        self.assertIn('High jitter', self.call.twilio_iv_card)
        self.assertFalse(compat.has_access(room.with_user(self.owner), 'read'))
        self.assertFalse(self.call.with_user(self.owner).twilio_iv_card)
        self.assertFalse(compat.has_access(room.with_user(self.other), 'read'))
        self.assertEqual(self.service.requests[-1][3]['PageToken'], 'second')
        with self.assertRaises(AccessError):
            room.with_user(self.owner).action_twilio_conference_quality()
        room.action_twilio_conference_quality()
        self.assertEqual(self.leg.twilio_insights_participant, self.service.member['participant_sid'])
        self.assertIn('1 of 1', room.twilio_iv_count)
        self.leg.action_twilio_participant_quality()
        self.assertIn('Loss 0.3%', self.leg.twilio_insights_member_quality)
        self.assertIn('Mute · 1', self.leg.twilio_insights_member_quality)
        card = self.call.with_user(self.owner).twilio_iv_card
        self.assertIn('Loss 0.3%', card)
        self.assertNotIn('Mute', card)
        self.assertNotIn('High jitter', card)
        self.assertNotIn('secret', self.leg.twilio_insights_member_quality)
        self.service.member['call_sid'] = 'CA' + uuid4().hex
        with self.assertRaises(UserError):
            self.leg.action_twilio_participant_quality()

    def test_unrelated_conference_and_foreign_member_are_rejected(self):
        room = self._room()
        self.service.room['conference_sid'] = 'CF' + uuid4().hex
        with self.assertRaises(UserError):
            room.action_twilio_conference_quality()
        self.service.room['conference_sid'] = self.room_sid
        self.service.member['account_sid'] = 'AC' + uuid4().hex
        with self.assertRaises(UserError):
            room.action_twilio_conference_quality()
        self.assertFalse(room.twilio_iv_room)
        self.assertFalse(self.leg.twilio_insights_participant)
