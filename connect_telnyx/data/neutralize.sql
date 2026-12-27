-- Never apply carrier changes or submit queued purchases from a neutralized copy.
UPDATE connect_settings
   SET telnyx_auto_sync = false, telnyx_allow_orders = false, telnyx_verify_requests = true,
       telnyx_allow_ports = false, telnyx_allow_reservations = false,
       telnyx_verify_profile = NULL, telnyx_verify_channels = 'sms',
       telnyx_monitor_account = false, telnyx_checked_at = NULL, telnyx_balance = NULL,
       telnyx_available_credit = NULL, telnyx_issue_types = NULL, telnyx_issues = NULL;
-- Never process the source database's outstanding analysis jobs in a copy.
UPDATE connect_recording
   SET transcription_pending = false, telnyx_analysis_requested = false
 WHERE telnyx_recording_id IS NOT NULL OR source = 'telnyx-ai';
DELETE FROM ir_config_parameter WHERE key = 'connect_telnyx.provisioning_binding';
UPDATE connect_telnyx_whatsapp_sender
   SET byon_stamp = NULL, byon_connection = NULL, byon_checked = NULL;
UPDATE connect_user SET telnyx_voice_mode = 'off', telnyx_voice_number = NULL,
    telnyx_voice_expected = NULL, telnyx_voice_language = NULL;
UPDATE connect_settings SET telnyx_voice_counts = NULL;
UPDATE connect_channel
   SET telnyx_voice_session = NULL, telnyx_voice_receipt = NULL, telnyx_voice_until = NULL
 WHERE telnyx_voice_until IS NOT NULL;
-- Before Odoo 18 the company-dependent values are stored as properties.
DELETE FROM ir_property
 WHERE res_id IS NOT NULL AND fields_id IN (
    SELECT id FROM ir_model_fields
     WHERE (model = 'connect.settings'
            AND name IN ('telnyx_lookup_access', 'telnyx_lookup_cnam', 'telnyx_lookup_book'))
        OR (model = 'connect.telnyx.outgoing_callerid'
            AND name IN ('reputation_snapshot', 'reputation_request')));
UPDATE connect_channel
   SET telnyx_verify_hash = NULL, telnyx_verify_data = NULL, telnyx_verify_subject = NULL,
       telnyx_verify_sent = NULL, telnyx_verify_times = NULL
 WHERE telnyx_verify_sent IS NOT NULL;
-- Never retain temporary regulatory inputs in a neutralized test copy.
UPDATE connect_telnyx_number_order_requirement
   SET answer = NULL, date_value = NULL, document = NULL, filename = NULL,
       first_name = NULL, last_name = NULL, business_name = NULL, street_address = NULL,
       extended_address = NULL, locality = NULL, administrative_area = NULL, postal_code = NULL,
       expires_at = NULL;
-- Unsaved porting forms can contain subscriber details and uploaded documents.
DELETE FROM connect_telnyx_port_change;
-- A neutralized copy cannot redeem invitations or use managed credentials.
UPDATE connect_telnyx_device
   SET state = 'revoked', invitation = NULL, expires_at = NULL, username = NULL, credential_sid = NULL,
       revoked_at = NOW() AT TIME ZONE 'UTC'
 WHERE state IN ('invited', 'pending', 'review', 'active');
