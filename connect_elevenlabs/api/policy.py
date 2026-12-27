"""Reviewed UI policy. Additional operations require explicit classification."""

# These operations stay bound to the owning Odoo form. A free-form request
# would bypass review, local links, consent, session binding or authentication.
WORKFLOWS = {
    'agent_action': """
        create_agent_route patch_agent_settings_route delete_agent_route
        create_agent_draft_route create_agent_deployment_route create_branch_route
        merge_branch_into_target rebase_branch_route revert_branch_route create_agent_response_test_route
        run_agent_test_suite_route cancel_test_invocation_route
        create_agent_conversation_route send_conversation_message_route stop_conversation_turn_route
        get_conversation_signed_link update_phone_number_route update_whatsapp_account
    """,
    'elevenlabs_action': 'create_workspace_webhook_route update_settings_route',
    'agent_tool_action': 'add_tool_route update_tool_route delete_tool_route',
    'knowledge_action': """
        create_crawl_job_route cancel_crawl_job_route create_file_document_route
        create_folder_route create_text_document_route create_url_document_route
        post_knowledge_base_move_route refresh_url_document_route update_document_route
        delete_knowledge_base_document
    """,
    'conversation_action': 'assign_conversation_tags_route post_conversation_feedback_route',
    'campaign_action': """
        submit_campaign pause_campaign resume_campaign stop_campaign suppress_lead
        cancel_batch_call handle_exotel_outbound_call handle_sip_trunk_outbound_call
        handle_twilio_outbound_call whatsapp_outbound_call whatsapp_outbound_message
    """,
}
NATIVE = {op: name for name, items in WORKFLOWS.items() for op in items.split()}

# The transport supports these routes for specialized integrations. Do not
# make them an RPC fallback in place of a business process or a media client.
SERVER = {
    op: reason for reason, verbs in {
        'A bulk change requires an external per-recipient approval process.': """
            invite_users_bulk smb_reseller_create_bulk_operation
        """,
        'No verifiable creation receipt identifies the membership, invitation or subscription.': """
            delete_invite smb_cancel_team_invite smb_remove_team_member smb_reseller_remove_workspace_member
            smb_reseller_revoke_workspace_invite smb_unassign_reseller_tier
        """,
        'ElevenLabs marks this compiler as legacy. Save an agent draft to compile procedures.': 'compile_procedures_route',
        'Use the authenticated browser or an external realtime client.': """
            get_livekit_token get_single_use_token create_realtime_session
            stream_conversation_turn_events_route send_conversation_message_stream_route
            get_knowledge_base_source_file_url
        """,
        'Use the Twilio bridge on a verified incoming call.': 'register_twilio_call',
        'Use the agent release actions to enforce the configured tests.': """
            patch_agent_scoped_route create_agent_draft_scoped_route accept_merge_proposal_route
            resubmit_tests_route
        """,
        'A generic operation cannot verify every recipient or workspace-wide routing change.': """
            create_batch_call add_campaign_leads retry_batch_call retry_attention
            pause_all_campaigns stop_all_campaigns replace_workspace_config
        """,
        'Use individual actions to check ownership, dependencies and linked files.': """
            post_knowledge_base_bulk_delete_route delete_whatsapp_account delete_batch_call
            delete_audio_isolation_history_item delete_speech_history_item delete_workspace_webhook_route
            delete_conversation_route
        """,
    }.items() for op in verbs.split()
}

# These provider responses are authoritative creation receipts. Never take
# the ID from user input or from an arbitrary GET to claim ownership.
CREATES = {
    'add_chapter': ('chapter', 'chapter.chapter_id'),
    'add_project': ('studio', 'project.project_id'),
    'dubbing_language_create': ('language', 'language_id'),
    'dubbing_project_create': ('dubbing', 'project_id'),
    'smb_add_agent_procedure': ('reception_procedure', 'id'),
    'smb_add_agent_rule': ('rule', 'id'),
    'smb_add_transfer_rule': ('transfer_rule', 'id'),
    'smb_add_url_source': ('source', 'id'),
    'smb_assign_phone_number': ('assignment', 'id'),
    'smb_create_asset': ('asset', 'id'),
    'smb_create_holiday': ('holiday', 'id'),
    'smb_create_location': ('location', 'id'),
    'smb_create_product': ('product', 'id'),
    'smb_create_service': ('service', 'id'),
    'smb_create_staff_member': ('staff', 'id'),
    'smb_reseller_provision_workspace': ('workspace', 'workspace_id'),
    'smb_upload_knowledge_source': ('source', 'id'),
    'create_environment': ('environment', 'name'),
    'create_environment_variable': ('variable', 'id'),
    'create_secret_route': ('secret', 'secret_id'),
    'duplicate_agent_route': ('agent', 'agent_id'),
    'create_conversation_tag_route': ('tag', 'tag_id'),
    'create_conversation_group_route': ('group', 'id'),
    'create_mcp_server_route': ('mcp', 'id'),
    'create_procedure_route': ('procedure', 'procedure_id'),
    'create_agent_issue_route': ('issue', 'issue_id'),
    'create_manual_agent_issue_route': ('issue', 'issue_id'),
    'create_agent_test_folder_route': ('test_folder', 'id'),
    'create_analysis_item_route': ('analysis', 'id'),
    'copy_analysis_item_route': ('analysis', 'id'),
    'create_phone_number_route': ('phone', 'phone_number_id'),
    'create_or_update_user_voice_collection': ('collection', 'collection_id'),
    'create_voice': ('voice', 'voice_id'),
    'add_voice': ('voice', 'voice_id'),
    'create_pvc_voice': ('voice', 'voice_id'),
    'add_from_file': ('dictionary', 'id'),
    'add_from_rules': ('dictionary', 'id'),
    'create_speech_engine': ('engine', 'speech_engine_id'),
    'duplicate_speech_engine': ('engine', 'speech_engine_id'),
    'speech_to_text': ('transcript', 'transcription_id'),
    'upload_file_route': ('upload', 'file_id'),
}

# Destructive operations are scoped to a recorded parent resource. A force
# flag, even if supported remotely, must not bypass dependency checks.
REMOVES = {
    'delete_chapter_endpoint': ('chapter', 'chapter_id'),
    'delete_project': ('studio', 'project_id'),
    'dubbing_language_delete': ('language', 'language_id'),
    'dubbing_project_delete': ('dubbing', 'project_id'),
    'smb_delete_agent_procedure': ('reception_procedure', 'procedure_id'),
    'smb_delete_agent_rule': ('rule', 'rule_id'),
    'smb_delete_asset': ('asset', 'asset_id'),
    'smb_delete_holiday': ('holiday', 'holiday_id'),
    'smb_delete_knowledge_source': ('source', 'source_id'),
    'smb_delete_location': ('location', 'location_id'),
    'smb_delete_product': ('product', 'product_id'),
    'smb_delete_service': ('service', 'service_id'),
    'smb_delete_staff_member': ('staff', 'staff_id'),
    'smb_delete_transfer_rule': ('transfer_rule', 'rule_id'),
    'smb_release_phone_assignment': ('assignment', 'phone_assignment_id'),
    'smb_reseller_soft_delete_workspace': ('workspace', 'workspace_id'),
    'delete_environment': ('environment', 'environment'),
    'delete_environment_variable': ('variable', 'env_var_id'),
    'delete_secret_route': ('secret', 'secret_id'),
    'delete_conversation_tag_route': ('tag', 'tag_id'),
    'delete_conversation_group_route': ('group', 'conversation_group_id'),
    'delete_mcp_server_route': ('mcp', 'mcp_server_id'),
    'remove_procedure_route': ('procedure', 'procedure_id'),
    'delete_agent_issue_route': ('issue', 'issue_id'),
    'delete_agent_test_folder_route': ('test_folder', 'folder_id'),
    'delete_analysis_item_route': ('analysis', 'analysis_item_id'),
    'delete_phone_number_route': ('phone', 'phone_number_id'),
    'delete_speech_engine': ('engine', 'speech_engine_id'),
    'delete_voice': ('voice', 'voice_id'),
    'delete_transcript_by_id': ('transcript', 'transcription_id'),
    'delete_chat_response_test_route': ('test', 'test_id'),
    'cancel_file_upload_route': ('upload', 'file_id'),
    'delete_user_voice_collection': ('collection', 'collection_id'),
}
MANAGED = {**REMOVES,
    'dubbing_transcript_segment_delete': ('dubbing', 'project_id'),
    'delete_agent_hold_audio_route': ('agent', 'agent_id'),
    'delete_agent_draft_route': ('agent', 'agent_id'),
    'delete_procedure_draft_route': ('procedure', 'procedure_id'),
    'delete_rag_index': ('document', 'documentation_id'),
    'delete_pvc_voice_sample': ('voice', 'voice_id'),
    'delete_sample': ('voice', 'voice_id'),
    'delete_user_memory_entity_route': ('agent', 'agent_id'),
    'delete_user_memory_fact_route': ('agent', 'agent_id'),
    'erase_user_memory_route': ('agent', 'agent_id'),
    'remove_mcp_server_tool_approval_route': ('mcp', 'mcp_server_id'),
    'remove_mcp_tool_config_override_route': ('mcp', 'mcp_server_id'),
    'remove_rules': ('dictionary', 'pronunciation_dictionary_id'),
    'set_rules': ('dictionary', 'pronunciation_dictionary_id'),
    'remove_voice_from_user_voice_collection': ('collection', 'collection_id'),
    'edit_workspace_webhook_route': ('webhook', 'webhook_id'),
    'update_file_document_route': ('document', 'documentation_id'),
    'unassign_conversation_tag_route': ('tag', 'tag_id'),
    'clear_conversation_group_route': ('conversation', 'conversation_id'),
}
VOICE_RIGHTS = set("""
    add_voice create_pvc_voice edit_pvc_voice add_pvc_voice_samples edit_pvc_voice_sample
    delete_pvc_voice_sample get_pvc_sample_audio start_speaker_separation get_pvc_sample_speakers
    get_speaker_audio get_pvc_sample_visual_waveform run_pvc_voice_training request_pvc_manual_verification
    verify_pvc_voice_captcha delete_sample get_audio_from_sample edit_voice get_similar_library_voices
    speech_to_speech_full speech_to_speech_stream text_to_voice_design text_to_voice_remix create_voice
    replicate_voice_to_isolated_environment
""".split())
MEMORY = set("""
    erase_user_memory_route export_user_memory_route delete_user_memory_entity_route
    delete_user_memory_fact_route find_agents_user_by_identity_route get_conversation_users_route
""".split())

READ = set("""
    dubbing_language_get dubbing_language_list dubbing_project_get dubbing_project_list
    dubbing_target_transcript_get dubbing_transcript_get get_audio_native_project_settings_endpoint
    get_chapter_by_id_endpoint get_chapter_snapshot_endpoint get_chapter_snapshots get_chapters
    get_groups_endpoint get_project_by_id get_project_muted_tracks_endpoint get_project_snapshot_endpoint
    get_project_snapshots get_projects get_resource_metadata get_text_to_speech_generation get_ticket
    get_ticket_sla_policy get_workspace_audit_logs get_workspace_member_usage_limit get_workspace_members
    get_workspace_service_accounts list_requesters list_text_to_speech_generations list_ticket_sla_policies
    list_ticket_tags list_tickets reception_get_conversation reception_get_conversation_recording
    reception_list_conversations reception_list_receptionist_conversations search_groups smb_get_agent_info
    smb_get_asset smb_get_holiday smb_get_knowledge_source smb_get_location smb_get_product
    smb_get_pronunciation_rules smb_get_reseller_email_branding smb_get_reseller_invoice
    smb_get_reseller_welcome_email smb_get_reseller_workspace_billing_periods smb_get_reseller_workspace_usage
    smb_get_service smb_get_staff_member smb_list_agent_procedures smb_list_assets
    smb_list_customer_facing_agents smb_list_holidays smb_list_knowledge_sources smb_list_locations
    smb_list_products smb_list_reseller_invoices smb_list_reseller_tier_ladder
    smb_list_reseller_upcoming_payments smb_list_reseller_workspaces
    smb_list_reseller_workspaces_billing_periods smb_list_reseller_workspaces_usage smb_list_services
    smb_list_staff smb_list_team_invites smb_list_team_members smb_list_workspace_phone_assignments
    smb_reseller_get_bulk_operation smb_reseller_get_workspace_team smb_reseller_list_bulk_operations
    export_batch_call export_campaign get_agent_issue_assignable_users_route get_agent_issue_route
    get_agent_knowledge_base_size get_agent_knowledge_base_summaries_route get_agent_link_route
    get_agent_response_test_route get_agent_route get_agent_scoped_route get_agent_subagent_dependents_route
    get_agent_summaries_route get_agent_test_folder_route get_agent_topics_route get_agent_widget_route
    get_agents_route get_analysis_item_dependent_agents_route get_analysis_item_route
    get_audio_effects_catalog get_audio_from_sample get_audio_full_from_speech_history_item
    get_audio_isolation_history get_batch_call get_branch_route get_branches_route get_campaign
    get_campaign_follow_up_requests get_campaign_lead get_campaign_progress get_chunking_override_route
    get_conversation_audio_route get_conversation_file_route get_conversation_group_route
    get_conversation_histories_route get_conversation_history_route get_conversation_history_route_scoped
    get_conversation_sip_messages get_conversation_summary_route get_conversation_tag_route
    get_conversation_turn_route get_conversation_users_route get_crawl_job_route get_dashboard_settings_route
    get_documentation_chunk_from_knowledge_base get_documentation_chunks_from_knowledge_base
    get_documentation_from_knowledge_base get_environment_variable get_knowledge_base_content
    get_knowledge_base_dependent_agents get_knowledge_base_list_route get_library_voices get_live_count
    get_mcp_route get_mcp_tool_config_override_route get_merge_proposal_route get_models
    get_phone_number_route get_procedure_draft_route get_procedure_route
    get_pronunciation_dictionaries_metadata get_pronunciation_dictionary_metadata
    get_pronunciation_dictionary_version_pls get_pvc_sample_audio get_pvc_sample_speakers
    get_pvc_sample_visual_waveform get_pvc_voice_captcha get_rag_index_overview get_rag_indexes
    get_secret_dependencies_route get_secret_route get_secrets_route get_settings_route get_speaker_audio
    get_speech_engine get_speech_history get_speech_history_item_by_id get_test_invocation_route
    get_test_invocation_route_scoped get_tool_dependent_agents_route get_tool_executions_route get_tool_route
    get_tools_route get_transcript_by_id get_user_info get_user_subscription_info get_user_voice_collection
    get_user_voice_collections get_user_voices_v2 get_version_metadata_route get_voice_accents get_voice_by_id
    get_voice_settings get_voice_settings_default get_voices get_whatsapp_account get_workspace_batch_calls
    get_workspace_config get_workspace_webhooks_route list_agent_deployments_route list_agent_issues_route
    list_analysis_item_versions_route list_analysis_items_route list_attention list_available_llms
    list_campaign_calls list_campaign_leads list_campaigns list_chat_response_tests_route
    list_conversation_groups_route list_conversation_tags_route list_crawl_jobs_route
    list_environment_variables list_environments list_mcp_server_tools_route list_mcp_servers_route
    list_merge_proposals_route list_phone_numbers_page_route list_phone_numbers_route list_procedures_route
    list_sip_messages list_speech_engines list_test_invocations_route list_test_invocations_route_scoped
    list_whatsapp_accounts list_workspace_agent_issues_route merge_preview_route merge_preview_scoped_route
    rebase_preview_route rebase_preview_scoped_route resolve_conversation_reference_route
    resolve_conversation_reference_route_scoped search_knowledge_base_content_route
    smart_search_conversation_messages_route text_search_conversation_messages_route
    text_to_voice_preview_stream
""".split())

CHANGE = set("""
    add_member audio_native_project_update_content_endpoint audio_native_update_content_from_url
    check_content_provenance_watermark convert_chapter_endpoint convert_project_endpoint
    create_audio_native_project create_text_to_speech_generation create_ticket create_ticket_message
    create_ticket_sla_policy create_ticket_tag dubbing_target_transcript_regenerate
    dubbing_target_transcript_segment_update dubbing_target_transcript_segments_update
    dubbing_transcript_segment_add dubbing_transcript_segment_update dubbing_transcript_segments_update
    edit_chapter edit_project edit_project_content generate invite_user remove_member share_resource_endpoint
    smb_activate_customer_facing_agent smb_adjust_product_stock smb_assign_reseller_tier
    smb_cancel_reseller_pending_downgrade smb_change_reseller_tier smb_confirm_service_update
    smb_invite_team_member smb_reassign_phone_to_agent smb_reseller_complete_workspace_onboarding
    smb_reseller_invite_workspace_member smb_reseller_resend_workspace_invite smb_reseller_update_workspace
    smb_reset_reseller_welcome_email smb_restore_reseller_subscription smb_set_pronunciation_rules
    smb_update_agent_info smb_update_agent_procedure smb_update_agent_rule smb_update_asset
    smb_update_customer_facing_agent smb_update_holiday smb_update_location smb_update_product
    smb_update_product_stock smb_update_reseller_email_branding smb_update_reseller_welcome_email
    smb_update_service smb_update_staff_member smb_update_team_member_role smb_update_transfer_rule
    stream_chapter_snapshot_audio stream_project_snapshot_archive_endpoint
    stream_project_snapshot_audio_endpoint sync_slack_requesters unshare_resource_endpoint
    update_pronunciation_dictionaries update_ticket update_ticket_sla_policy update_ticket_tag
    update_workspace_group_usage_limit update_workspace_member update_workspace_member_usage_limit
    add_agent_issue_comment_route add_agent_issue_turn_comment_route add_mcp_server_tool_approval_route
    add_mcp_tool_config_override_route add_merge_proposal_comment_route add_pvc_voice_samples add_rules
    add_sharing_voice add_voice_to_user_voice_collection agent_testing_bulk_move_route audio_isolation
    audio_isolation_stream create_merge_proposal_route
    download_speech_history_items edit_pvc_voice edit_pvc_voice_sample
    edit_voice edit_voice_settings export_user_memory_route find_agents_user_by_identity_route
    forced_alignment get_agent_llm_expected_cost_calculation get_agent_llm_expected_cost_calculation_scoped
    get_agent_response_tests_summaries_route get_knowledge_base_bulk_dependent_agents_route
    get_or_create_rag_indexes get_public_llm_expected_cost_calculation get_similar_library_voices
    merge_agent_issues_route patch_pronunciation_dictionary post_agent_avatar_route
    post_agent_hold_audio_route post_knowledge_base_bulk_move_route query_agent_knowledge_base_rag_route
    rag_index_status redeliver_webhook_delivery_route replicate_voice_to_isolated_environment
    request_pvc_manual_verification requests_list resolve_attention run_conversation_analysis
    run_conversation_evaluations run_pvc_voice_training send_test_webhook_event_route
    set_conversation_group_route speech_to_speech_full speech_to_speech_stream start_speaker_separation
    submit_merge_proposal_review_route text_to_dialogue text_to_dialogue_full_with_timestamps
    text_to_dialogue_stream text_to_dialogue_stream_with_timestamps text_to_speech_full
    text_to_speech_full_with_timestamps text_to_speech_stream text_to_speech_stream_with_timestamps
    text_to_voice_design text_to_voice_remix update_agent_issue_route update_agent_response_test_route
    update_agent_test_folder_route update_analysis_item_attachments_route update_analysis_item_route
    update_branch_route update_chunking_override_route update_conversation_group_route
    update_conversation_tag_route update_dashboard_settings_route update_environment_variable
    update_mcp_server_config_route update_mcp_tool_config_override_route update_merge_proposal_route
    update_procedure_draft_route update_procedure_visibility_route update_secret_route update_speech_engine
    update_test_invocation_route update_user_voice_collection usage_by_product_over_time
    verify_pvc_voice_captcha workspace_usage
""".split())


# Cross-workspace, access and billing operations also require Odoo Settings access.
SYSTEM = set("""
    add_member delete_invite get_groups_endpoint get_resource_metadata get_workspace_audit_logs
    get_workspace_member_usage_limit get_workspace_members get_workspace_service_accounts invite_user
    invite_users_bulk remove_member search_groups share_resource_endpoint smb_assign_reseller_tier
    smb_cancel_reseller_pending_downgrade smb_cancel_team_invite smb_change_reseller_tier
    smb_get_reseller_email_branding smb_get_reseller_invoice smb_get_reseller_welcome_email
    smb_get_reseller_workspace_billing_periods smb_get_reseller_workspace_usage smb_invite_team_member
    smb_list_reseller_invoices smb_list_reseller_tier_ladder smb_list_reseller_upcoming_payments
    smb_list_reseller_workspaces smb_list_reseller_workspaces_billing_periods
    smb_list_reseller_workspaces_usage smb_list_team_invites smb_list_team_members smb_remove_team_member
    smb_reseller_complete_workspace_onboarding smb_reseller_create_bulk_operation
    smb_reseller_get_bulk_operation smb_reseller_get_workspace_team smb_reseller_invite_workspace_member
    smb_reseller_list_bulk_operations smb_reseller_provision_workspace smb_reseller_remove_workspace_member
    smb_reseller_resend_workspace_invite smb_reseller_revoke_workspace_invite
    smb_reseller_soft_delete_workspace smb_reseller_update_workspace smb_reset_reseller_welcome_email
    smb_restore_reseller_subscription smb_unassign_reseller_tier smb_update_reseller_email_branding
    smb_update_reseller_welcome_email smb_update_team_member_role unshare_resource_endpoint
    update_workspace_group_usage_limit update_workspace_member update_workspace_member_usage_limit
""".split())
SENSITIVE_READS = set("""
    reception_get_conversation_recording reception_get_conversation get_ticket
    get_workspace_audit_logs smb_get_reseller_invoice
""".split())
CONTACT = set("""
    create_ticket create_ticket_message sync_slack_requesters smb_invite_team_member
    invite_user smb_reseller_invite_workspace_member smb_reseller_resend_workspace_invite
""".split())
MEDIA_RIGHTS = set("""
    add_project edit_project_content add_chapter edit_chapter dubbing_project_create
    create_audio_native_project audio_native_project_update_content_endpoint
    audio_native_update_content_from_url check_content_provenance_watermark create_text_to_speech_generation
""".split())


def policy(operation):
    if operation in NATIVE:
        return {'mode': 'form', 'action': 'connect_elevenlabs.' + NATIVE[operation]}
    if operation in SERVER:
        return {'mode': 'server', 'reason': SERVER[operation]}
    if operation not in READ | CHANGE | CREATES.keys() | MANAGED.keys():
        return None
    return {
        'mode': 'catalog',
        'review': operation not in READ or operation in VOICE_RIGHTS | MEMORY | SENSITIVE_READS,
        'system': operation in SYSTEM,
        'contact': operation in CONTACT,
        'media_rights': operation in MEDIA_RIGHTS,
        'impact': operation in SYSTEM and operation not in READ or operation in {
            'smb_assign_phone_number', 'smb_release_phone_assignment', 'smb_reassign_phone_to_agent',
            'smb_activate_customer_facing_agent', 'smb_confirm_service_update', 'generate',
        },
        'voice': operation in VOICE_RIGHTS, 'memory': operation in MEMORY, 'mcp': 'mcp_' in operation,
        'managed': (MANAGED.get(operation) or [None])[0],
    }
