"""Typed configuration drafts. A remote URL or an unknown option is never silently replaced."""

import re

from odoo.exceptions import ValidationError

from .recording_access import TRACKS
from .twilio_api import callback_url, validate_origin, verified_callbacks
from .voice_configuration_api import identifier

LANGUAGES = ('en-US en-GB en-AU de-DE fr-FR it-IT es-MX es-ES es-US pt-BR pt-PT nl-NL no-NO pl-PL '
             'sv-SE da-DK multi').split()
MODELS = [('nova-3', 'Deepgram Nova-3'), ('nova-2', 'Deepgram Nova-2'),
          ('chirp_2', 'Google Chirp 2'), ('twilio_managed', 'Twilio managed')]
AGENTS = [('HUMAN_AGENT', 'Human agent'), ('AI_AGENT', 'AI agent')]


def _codes(value):
    items = (value or '').replace(',', ' ').split()
    if any(not re.fullmatch('[A-Z][A-Z_0-9]{0,80}', v) for v in items) or len(items) != len(set(items)):
        raise ValidationError('Use distinct field or category codes from Twilio.')
    return sorted(items)


def _redaction(profile):
    fields = _codes(profile.redaction_fields)
    categories = _codes(profile.redaction_categories)
    if not (fields or categories) or not re.fullmatch('[a-zA-Z0-9][a-zA-Z0-9 _-]{0,127}', profile.name):
        raise ValidationError('Select at least one field or category and a valid redaction name.')
    return {'displayName': profile.name, 'fields': fields, 'categories': categories}


def _transcription(profile):
    engine = {'nova-2': 'deepgram', 'nova-3': 'deepgram', 'chirp_2': 'google',
              'twilio_managed': 'twilio_managed'}.get(profile.speech_model)
    if (not engine or profile.agent_type not in dict(AGENTS) or profile.language not in LANGUAGES
            or engine == 'google' and profile.language == 'es-MX'
            or engine != 'deepgram' and profile.language == 'multi'):
        raise ValidationError('Choose a supported speech model, language and participant type.')
    customer = 2 if profile.customer_second else 1
    data = {
        'configurationType': 'Transcription', 'transcriptionEngine': engine, 'language': profile.language,
        'participantDefaults': [{'audioChannelIndex': n, 'type': 'CUSTOMER' if n == customer else profile.agent_type}
                                for n in (1, 2)],
        'transcriptionStatusCallback': {'url': callback_url(profile.env, 'batch_transcription', edge=False),
                                        'method': 'POST'},
    }
    if engine != 'twilio_managed':
        data['speechModel'] = profile.speech_model
    if profile.conversation_configuration:
        if not re.fullmatch('conv_configuration_[A-Za-z0-9]{1,100}', profile.conversation_configuration):
            raise ValidationError('Check the Conversation Orchestrator configuration ID.')
        data['conversationConfigurationId'] = profile.conversation_configuration
    return data


def _recording(profile):
    if profile.track not in dict(TRACKS):
        raise ValidationError('Select the recording track.')
    mono = profile.mix or profile.track != 'both'
    data = {
        'configurationType': 'Recording',
        'compositionPolicy': {'channels': 'mono' if mono else 'dual', 'track': profile.track,
                              'trim': 'trim-silence' if profile.trim else 'do-not-trim'},
        'callRecordingStatusCallback': {'url': callback_url(profile.env, 'recordingstatus', edge=False),
                                        'method': 'POST', 'events': ['absent', 'completed', 'failed']},
    }
    if profile.batch_id:
        if mono:
            raise ValidationError('Use a dual-channel recording for automatic participant mapping.')
        profile.batch_id._compatible('Transcription')
        data['features'] = [{'type': 'transcriptionConfiguration', 'featureId': profile.batch_id.remote_id}]
    if profile.redaction_id:
        profile.redaction_id._compatible('Redaction')
        data['mediaTransformations'] = [{'type': 'redactionConfiguration',
                                         'mediaTransformationId': profile.redaction_id.remote_id}]
    return data


def publication(profile):
    if len(profile.description or '') > 1024:
        raise ValidationError('Use a description of at most 1,024 characters.')
    if profile.kind == 'Redaction':
        body = _redaction(profile)
    else:
        body = {}
        if profile.kind != 'Account':
            if not re.fullmatch('[A-Za-z0-9][A-Za-z0-9_-]{0,127}', profile.name) or profile.name == 'Default':
                raise ValidationError('Enter a unique name using letters, digits, hyphens or underscores.')
            body['unique_name'] = profile.name
        if profile.kind == 'Client':
            validate_origin(profile.notification_url)
            body['configuration'] = {'configurationType': 'Client',
                                     'callnotification': {'method': 'POST', 'url': profile.notification_url}}
        else:
            verified_callbacks(profile.env)
            body['configuration'] = (_transcription(profile) if profile.kind == 'Transcription'
                                     else _recording(profile))
    if profile.description:
        body['description'] = profile.description
    return body


def _link(profile, item, kind, key):
    if not item:
        return False
    if not isinstance(item, list) or len(item) != 1 or not isinstance(item[0], dict):
        raise ValidationError('This profile contains additional processors. Review it in Twilio.')
    value = item[0].get(key)
    if not identifier(value, kind):
        raise ValidationError('Unknown linked processor. Review the profile in Twilio.')
    link = profile.search([('kind', '=', kind), ('account_sid', '=', profile.account_sid),
                           ('remote_id', '=', value), ('state', '=', 'ready')], limit=1)
    if not link:
        raise ValidationError('Load the %s configuration %s first.' % (kind, value))
    return link.id


def import_values(profile, row):
    """Project only supported, reversible fields into editable inputs."""
    vals = {'description': row.get('description') or False}
    if profile.kind == 'Redaction':
        vals.update(name=row['displayName'], redaction_fields=' '.join(row['fields']),
                    redaction_categories=' '.join(row['categories']))
        return vals
    cfg = row['configuration']
    if profile.kind != 'Account':
        vals['name'] = row.get('unique_name') or profile.name
    if profile.kind == 'Client':
        url = (cfg.get('callnotification') or {}).get('url')
        validate_origin(url)
        vals['notification_url'] = url
    elif profile.kind == 'Transcription':
        mapping = {v['audioChannelIndex']: v['type'] for v in cfg.get('participantDefaults') or []}
        if set(mapping) != {1, 2} or 'CUSTOMER' not in mapping.values():
            raise ValidationError('Review the participant mapping in Twilio.')
        agent = mapping[1] if mapping[2] == 'CUSTOMER' else mapping[2]
        model = cfg.get('speechModel') or cfg.get('transcriptionEngine')
        if model not in dict(MODELS) or agent not in dict(AGENTS) or cfg.get('language') not in LANGUAGES:
            raise ValidationError('This speech model, participant type or language is not supported.')
        vals.update(customer_second=mapping[2] == 'CUSTOMER', agent_type=agent, speech_model=model,
                    language=cfg['language'], conversation_configuration=cfg.get('conversationConfigurationId'))
    else:
        policy = cfg.get('compositionPolicy') or {}
        if policy.get('track', 'both') not in dict(TRACKS):
            raise ValidationError('Review recording channels in Twilio.')
        vals.update(mix=policy.get('channels') == 'mono', trim=policy.get('trim') == 'trim-silence',
                    track=policy.get('track', 'both'), batch_id=_link(profile, cfg.get('features'),
                                                                   'Transcription', 'featureId'),
                    redaction_id=_link(profile, cfg.get('mediaTransformations'), 'Redaction', 'mediaTransformationId'))
    return vals


def _configured(value):
    """Twilio can report an unset option as null or as an object without values."""
    if isinstance(value, dict):
        cleaned = {k: _configured(v) for k, v in value.items()}
        return {k: v for k, v in cleaned.items() if v is not None} or None
    return [_configured(v) for v in value] if isinstance(value, list) else value


def compatible_payload(current, intent):
    """Compare the full effective shape, allowing only benign response normalization."""
    if not isinstance(current, dict):
        return False
    original = {k: v for k, v in current.items() if k not in ('version', 'id') and v is not None}
    if not original.get('description'):
        original.pop('description', None)
    if 'configuration' in original:
        cfg = original['configuration'] = _configured(original['configuration']) or {}
        if cfg.get('transcriptionEngine') == 'twilio_managed' and cfg.get('speechModel') == 'twilio_managed':
            cfg.pop('speechModel')
        for key in ('features', 'mediaTransformations'):
            if not cfg.get(key):
                cfg.pop(key, None)
            elif isinstance(cfg[key], list):
                # The description of a linked processor is a label without any effect.
                cfg[key] = [{k: v for k, v in item.items() if k != 'description'} if isinstance(item, dict) else item
                            for item in cfg[key]]
        cb = cfg.get('callRecordingStatusCallback')
        if isinstance(cb, dict) and isinstance(cb.get('events'), list):
            cfg['callRecordingStatusCallback'] = dict(cb, events=sorted(cb['events']))
    else:
        original['fields'] = sorted(original['fields'])
        original['categories'] = sorted(original['categories'])
    return original == intent
