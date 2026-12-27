"""Strict search dimensions for the configured Voice Insights account."""

import re

from odoo.exceptions import ValidationError

from .insights_values import ANNOTATIONS, QUALITY

CALL_TAGS = ('silence', 'high_jitter', 'high_packet_loss', 'high_latency', 'high_pdd',
             'low_mos', 'ice_failure', 'pstn_short_duration', 'hd_audio', 'downsampled')
YES_NO = {'VerifiedCaller', 'AbnormalSession', 'SpamAnnotation', 'BrandedEnabled',
          'BrandedLogo', 'VoiceIntegrityEnabled'}
CALL_OPTIONS = {
    'CallState': ('ringing', 'completed', 'busy', 'fail', 'noanswer', 'canceled', 'answered', 'undialed'),
    'AnsweredBy': ('human', 'machine_start', 'machine_end_beep', 'machine_end_silence', 'machine_end_other', 'fax'),
    'AnsweredByAnnotation': ('human', 'machine'),
    'ConnectivityIssueAnnotation': ANNOTATIONS,
    'QualityIssueAnnotation': QUALITY,
    'CallScoreAnnotation': ('1', '2', '3', '4', '5'),
    'BrandedType': ('in_band', 'out_of_band'),
    'BusinessProfileIdentity': ('direct_customer', 'isv_reseller_or_partner'),
    'BusinessProfileType': ('primary', 'secondary'),
}
ROOM_OPTIONS = {
    'DetectedIssues': ('region_configuration', 'call_quality', 'participant_behavior'),
    'EndReason': ('last_participant_left', 'conference_ended_via_api',
                  'participant_with_end_conference_on_exit_left', 'last_participant_kicked',
                  'participant_with_end_conference_on_exit_kicked'),
    'Tags': ('invalid_requested_region', 'duplicate_identity', 'start_failure', 'region_configuration_issues',
             'quality_warnings', 'participant_behavior_issues', 'high_packet_loss', 'high_jitter', 'high_latency',
             'low_mos', 'detected_silence', 'no_concurrent_participants'),
}
PHONE = r'(?:\+[1-9]\d{1,14}|(?:client:)?[A-Za-z0-9._-]{1,121}|sip:[A-Za-z0-9_.+-]+@[A-Za-z0-9.-]+)'
ACCOUNT_TEXT = r'[^<>\r\n]{1,128}'
CALL_PATTERN = {
    'From': PHONE, 'To': PHONE, 'FromCountryCode': '[A-Z]{2}', 'ToCountryCode': '[A-Z]{2}',
    'FromCarrier': ACCOUNT_TEXT, 'ToCarrier': ACCOUNT_TEXT,
    'BrandedBundleSid': 'BU[0-9a-fA-F]{32}', 'VoiceIntegrityBundleSid': 'BU[0-9a-fA-F]{32}',
    'BusinessProfileBundleSid': 'BU[0-9a-fA-F]{32}',
    'BrandedUseCase': ACCOUNT_TEXT, 'BrandedCallReason': ACCOUNT_TEXT,
    'VoiceIntegrityUseCase': '[a-z_/&-]{1,80}', 'BusinessProfileIndustry': '[a-z_]{1,80}',
}
ROOM_PATTERN = {'ConferenceSid': 'CF[0-9a-fA-F]{32}', 'FriendlyName': r'[^<>\r\n]{1,64}',
                'MixerRegion': '[a-z]{2}[0-9]'}


def search_filters(lines, *, room=False):
    """The account, sort order, pagination, time window and endpoint are not configurable here."""
    result = {}
    choices = ROOM_OPTIONS if room else CALL_OPTIONS
    patterns = ROOM_PATTERN if room else CALL_PATTERN
    for line in (lines or '').splitlines():
        if not line.strip():
            continue
        name, sep, value = line.partition('=')
        name, value = name.strip(), value.strip()
        key = 'from_' if name == 'From' else re.sub(r'([A-Z])', r'_\1', name).lower().lstrip('_')
        if not sep or not value.isprintable() or not 1 <= len(value) <= 180 or key in result:
            raise ValidationError('Use each supported search dimension once, as Name=value.')
        if name in choices:
            values = [part.strip() for part in value.split(',')]
            if (not set(values).issubset(choices[name]) or len(set(values)) != len(values)
                    or len(values) > 1 and name not in (
                        'CallScoreAnnotation', 'QualityIssueAnnotation', 'ConnectivityIssueAnnotation')):
                raise ValidationError('Unsupported search values for %s.' % name)
            result[key] = ','.join(values)
        elif not room and name in YES_NO and value in ('true', 'false'):
            result[key] = value == 'true'
        elif name in patterns and re.fullmatch(patterns[name], value, re.ASCII) and '://' not in value:
            result[key] = value
        else:
            raise ValidationError('Unknown search field or invalid value. Check the Voice Insights guide.')
    return result
