-- Never apply carrier changes or submit queued purchases from a neutralized copy.
UPDATE connect_settings
   SET telnyx_auto_sync = false, telnyx_allow_orders = false, telnyx_verify_requests = true;
DELETE FROM ir_config_parameter WHERE key = 'connect_telnyx.provisioning_binding';
