"""Keep only history fields used by the local ledger, before persisting a delivery."""
from datetime import datetime, timezone

from .changes import redact


def utc(value):
    """Convert provider epoch seconds to the naive UTC value used by Odoo."""
    return datetime.fromtimestamp(value, tz=timezone.utc).replace(tzinfo=None)


def pick(source, keys):
    if not isinstance(source, dict):
        return {}
    return {name: source[name] for name in keys.split() if name in source}


def storable(value):
    """PostgreSQL rejects NUL characters and unpaired surrogates in JSON."""
    if isinstance(value, dict):
        return {key: storable(item) for key, item in value.items()}
    if isinstance(value, list):
        return [storable(item) for item in value]
    if isinstance(value, str):
        return value.replace('\x00', '').encode('utf-8', 'replace').decode('utf-8')
    return value


def history_payload(data, *, audio=False):
    # Provider payloads can include complete HTTP requests, prompts, tool
    # credentials and model traces. These must never enter the delivery table.
    result = pick(data, 'agent_id conversation_id status branch_id version_id failure_reason '
                        'result detection_result has_audio tag_ids')
    metadata = data.get('metadata')
    if isinstance(metadata, dict):
        meta = pick(metadata, 'start_time_unix_secs call_duration_secs cost main_language text_only '
                              'charging cost_fiat rag_usage')
        for channel in ('whatsapp', 'sms'):
            if metadata.get(channel):
                meta[channel] = True
        for key, fields in [
            ('phone_call', 'direction agent_number external_number call_sid call_id call_result'),
            ('body', 'from_number From to_number To call_sid CallSid'),
            ('deletion_settings', 'deletion_time_unix_secs deleted_transcript_at_time_unix_secs '
                                  'deleted_audio_at_time_unix_secs delete_transcript_and_pii delete_audio'),
            ('feedback', 'rating'),
        ]:
            if values := pick(metadata.get(key), fields):
                meta[key] = values
        campaign = metadata.get('campaign') or pick(metadata.get('batch_call'), 'campaign').get('campaign')
        if campaign:
            meta['campaign'] = pick(campaign, 'campaign_id campaign_lead_id')
        result['metadata'] = meta
    init = data.get('conversation_initiation_client_data')
    variables = pick(init, 'dynamic_variables').get('dynamic_variables')
    routing = pick(variables, 'sip_connect_call_ref sip_connect_channel_sid call_id')
    if routing:
        result['conversation_initiation_client_data'] = {'dynamic_variables': routing}
    analysis = pick(data.get('analysis'), 'call_successful transcript_summary evaluation_criteria_results '
                                          'evaluation_criteria_results_list data_collection_results '
                                          'data_collection_results_list')
    if analysis:
        result['analysis'] = analysis
    if isinstance(data.get('transcript'), list):
        turns = result['transcript'] = []
        for source in data['transcript']:
            if not isinstance(source, dict):
                continue
            turn = pick(source, 'role time_in_call_secs message interrupted')
            for key in ('tool_calls', 'tool_results'):
                if isinstance(source.get(key), list) and source[key]:
                    turn[key] = [
                        pick(tool, 'type request_id tool_id tool_name tool_has_been_called is_error '
                                   'is_blocked tool_latency_secs error_type')
                        for tool in source[key] if isinstance(tool, dict)
                    ]
            files = [source.get('file_input')]
            if isinstance(source.get('file_inputs'), list):
                files.extend(source['file_inputs'])
            if files := [pick(f, 'file_id original_filename') for f in files if isinstance(f, dict)]:
                turn['file_inputs'] = files
            turns.append(turn)
    result = storable(redact(result))
    if data.get('audio_url') or data.get('full_audio'):
        result['has_audio'] = True
    if audio and data.get('full_audio'):
        result['full_audio'] = data['full_audio']
    return result
