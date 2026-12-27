def migrate(cr, version):
    """Keep routes and seed IDs through the move to the automatic bridge."""
    cr.execute("""
        SELECT state FROM ir_module_module WHERE name = 'connect_twilio'
    """)
    if cr.fetchone() not in [('installed',), ('to upgrade',)]:
        return
    # A parent-only upgrade skips auto-install discovery when there is no
    # newly installed dependency. The loader processes additional installs
    # in the next graph pass. Both dependencies are already present here.
    cr.execute("""
        UPDATE ir_module_module SET state = 'to install'
        WHERE name = 'connect_elevenlabs_twilio' AND state = 'uninstalled'
    """)
    cr.execute("""
        SELECT state FROM ir_module_module WHERE name = 'connect_elevenlabs_twilio'
    """)
    if cr.fetchone() not in [('to install',), ('installed',), ('to upgrade',)]:
        raise RuntimeError(
            'Update the Apps list and install connect_elevenlabs_twilio together '
            'with the ElevenLabs upgrade to keep your Twilio routes.')
    # Preserve the original external IDs for downstream views and integrations.
    # Odoo must see the selection values as owned by the bridge before its
    # end-of-update cleanup or it will reset the DID destination to NULL.
    cr.execute("""
        UPDATE ir_model_data SET noupdate = TRUE
         WHERE module = 'connect_elevenlabs'
           AND (name LIKE 'field_connect_twilio_%%'
                OR name LIKE 'selection__connect_twilio_%%'
                OR name LIKE 'model_connect_twilio_%%'
                OR name LIKE 'field_connect_whatsapp_sender__%%'
                OR name IN %s)
        RETURNING name, model, res_id
    """, [(
        'field_connect_elevenlabs_agent__exten', 'field_connect_elevenlabs_agent__exten_number',
        'model_connect_whatsapp_sender', 'model_connect_user', 'field_connect_user__id',
        'field_connect_user__display_name', 'field_connect_user__elevenlabs_enabled',
        'field_connect_user__voicemail_prompt_file', 'field_connect_user__voicemail_prompt_widget',
        'elevenlabs_number_list', 'elevenlabs_number_form', 'elevenlabs_exten_form',
        'elevenlabs_callflow_form', 'elevenlabs_user_form', 'agent_tool_transfer_to_exten',
        'transfer_to_exten_param_id', 'transfer_to_exten_param_channel_sid',
    )])
    for name, model, res_id in cr.fetchall():
        cr.execute("""
            INSERT INTO ir_model_data (module, name, model, res_id, noupdate)
            VALUES ('connect_elevenlabs_twilio', %s, %s, %s, FALSE)
            ON CONFLICT (module, name) DO UPDATE SET noupdate = FALSE
            WHERE ir_model_data.model = EXCLUDED.model AND ir_model_data.res_id = EXCLUDED.res_id
        """, (name, model, res_id))
        if not cr.rowcount:
            raise RuntimeError(f'Conflicting ElevenLabs bridge record {name}')
