"""Three-way comparison for partial agent updates.

Each snapshot describes the *projection* Odoo edited, plus digests of the
matching remote fields. Server defaults need not equal Odoo defaults.
"""
import hashlib
import json
import re
from copy import deepcopy

from odoo.exceptions import ValidationError

SENSITIVE = re.compile(
    r'(?:^|[_-])(?:authorization|token|key|password|credential|credentials|secret|headers|cookie|signature)(?:$|[_-])',
    re.I,
)

# ElevenLabs replaces these dictionaries on PATCH, even for one changed entry.
REPLACED_MAPS = {
    'language_presets': ('conversation_config', 'language_presets'),
    'dynamic_variable_placeholders': ('conversation_config', 'agent', 'dynamic_variables',
                                      'dynamic_variable_placeholders'),
    'procedures': ('procedures',),
}

# Settings that ElevenLabs switches on unless they are disabled explicitly.
DEFAULT_ON = {
    'background_voice_detection', 'bursting_enabled', 'crossfade_loop', 'enable_parallel_tool_calls',
    'enable_phoneme_tags', 'ignore_default_personality', 'markdown_link_allow_http', 'markdown_link_include_www',
    'mic_muting_enabled', 'mobile_fullscreen', 'record_voice', 'shareable_page_show_terms', 'show_conversation_id',
    'show_resize_button', 'strip_audio_tags', 'supports_text_only', 'text_input_enabled', 'transcript_enabled',
    'transcript_speech_sync_enabled',
}


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(',', ':'),
                                     allow_nan=False).encode()).hexdigest()


def redact(value):
    if isinstance(value, dict):
        return {key: '[redacted]' if SENSITIVE.search(key) and key not in ('secret_id', 'secret_ids')
                else redact(item) for key, item in value.items()}
    if isinstance(value, list):
        return [redact(item) for item in value]
    if isinstance(value, str):
        value = re.sub(r'(?i)\b(?:https?|wss)://(?:[^\s/?]+@|[^\s?]+\?)[^\s]*', '[private link]', value)
        value = re.sub(r'(?i)\b(?:sk_[a-z0-9_-]{10,}|(?:bearer|basic)\s+[a-z0-9+_/=.-]{8,})', '[redacted]', value)
        return re.sub(r'''(?i)\b(?:api[_-]?key|password|access[_-]?token|authorization|client[_-]?secret)["']?\s*[:=]\s*["']?[^"'\s&,}]+''',
                      '[redacted]', value)
    return value


def parse_object(text):
    if not text:
        return {}
    try:
        value = json.loads(text)
        if isinstance(value, dict):
            digest(value)
            return value
    except (ValueError, RecursionError):
        pass
    raise ValidationError('Enter a JSON object with valid property names and values.')


def merge(base, changes, *, extend_maps=False):
    """Apply an agent PATCH. Only local form composition extends replacement maps."""
    result = deepcopy(base)
    for name, value in changes.items():
        if (isinstance(value, dict) and isinstance(result.get(name), dict)
                and (extend_maps or name not in REPLACED_MAPS)):
            value = merge(result[name], value, extend_maps=extend_maps)
        result[name] = value
    return result


def _leaves(data, path=()):
    for key, value in data.items():
        child = path + (key,)
        if isinstance(value, dict) and key not in ('workflow', 'backup_llm_config', 'dtmf_input_settings', 'user_memory'):
            yield from _leaves(value, child)
        else:
            yield child, value


def _get(data, path):
    for name in path:
        if not isinstance(data, dict):
            return None
        data = data.get(name)
    return data


def _put(data, path, value):
    for key in path[:-1]:
        data = data.setdefault(key, {})
    data[path[-1]] = value


def _hashes(data, prefix=()):
    return {json.dumps(path): digest(value) for path, value in _leaves(data, prefix)}


def snapshot(local, remote, previous=None):
    hashes = _hashes(remote)
    if previous:
        # A partial publication doesn't mean the administrator has adopted
        # remote-only edits. Keep the prior ancestor until an explicit reload.
        before = dict(_leaves(previous['local']))
        for path, value in _leaves(local):
            if path in before and value == before[path] and value != _get(remote, path):
                key = json.dumps(path)
                hashes[key] = previous['remote'].get(key, digest(None))
    return {'local': local, 'remote': hashes}


def adopt(baseline, local, remote):
    """Accept local edits which already match the provider. Other fields keep their ancestor."""
    before = dict(_leaves(baseline['local']))
    hashes = dict(baseline['remote'])
    for path, value in _leaves(local):
        if path not in before or value != before[path]:
            hashes[json.dumps(path)] = digest(_get(remote, path))
    return {'local': local, 'remote': hashes}


def _references(path, previous, local, remote):
    """Keep unknown IDs, remote order and options on existing references."""
    field = {'knowledge_base': 'id', 'pronunciation_dictionary_locators': 'pronunciation_dictionary_id'}.get(path[-1])

    def indexed(items):
        if items is not None and not isinstance(items, list):
            raise ValidationError('The provider has withheld the current reference list.')
        result = {}
        for item in items or []:
            uid = item.get(field) if field and isinstance(item, dict) else item
            if not isinstance(uid, str) or not uid or uid in result:
                raise ValidationError('A resource reference is missing or duplicated.')
            result[uid] = item
        return result

    old, new, live = map(indexed, (previous, local, remote))
    for uid in old.keys() - new.keys():
        live.pop(uid, None)
    conflict = False
    for uid, value in new.items():
        if uid not in old:
            live.setdefault(uid, value)
        elif path[-1] == 'pronunciation_dictionary_locators' and value != old[uid]:
            if live.get(uid) not in (old[uid], value):
                conflict = True
            else:
                live[uid] = value
    return list(live.values()), conflict


def _without_nulls(value):
    if isinstance(value, dict):
        return {key: _without_nulls(item) for key, item in value.items() if item is not None}
    return value


def _procedure_refs(items):
    """Reduce provider details and shortened local entries to the references accepted on PATCH."""
    if any(not isinstance(item, dict) or not item.get('version_id') for item in items.values()):
        raise ValidationError('Select a published version for every procedure of this agent.')
    return {key: {'procedure_id': key, 'version_id': item['version_id']} for key, item in items.items()}


def _complete_maps(baseline, local, remote, patch, lines, conflicts):
    """Overlay reviewed leaf changes onto the latest complete provider dictionaries."""
    for field, path in REPLACED_MAPS.items():
        old = _get(baseline['local'], path) or {}
        selected = _get(local, path) or {}
        live = _get(remote, path) or {}
        changes = _get(patch, path)
        if not isinstance(old, dict) or not isinstance(selected, dict):
            raise ValidationError('Use a JSON object for %s.' % field)
        removed = old.keys() - selected.keys()
        if not changes and not removed:
            continue
        if not isinstance(live, dict) or any(
                item[-1] == 'withheld' and value is True for item, value in _leaves(live)):
            raise ValidationError('The provider has withheld part of %s. Reload with full access.' % field)
        complete = merge(live, changes or {})
        for key in sorted(removed):
            complete.pop(key, None)
            if key not in live:
                continue
            entry = path + (key,)
            # Deleting a language also removes voice overrides not exposed on the form.
            previous = {k: v for k, v in baseline['remote'].items()
                        if tuple(json.loads(k)[:len(entry)]) == entry}
            label = '.'.join(entry)
            if previous != _hashes({key: live[key]}, path):
                conflicts.append(label)
            lines.append('Remove · ' + label)
        if complete != live:
            if field == 'language_presets':
                complete = _without_nulls(complete)
            elif field == 'procedures':
                complete = _procedure_refs(complete)
            _put(patch, path, complete)


def compare(baseline, local, remote):
    """Return a minimal PATCH, display text and the conflicting paths."""
    previous = dict(_leaves(baseline['local']))
    current = dict(_leaves(local))
    patch, lines, conflicts = {}, [], []
    for path in sorted(previous.keys() | current.keys()):
        old = previous.get(path)
        desired = current.get(path)
        live = _get(remote, path)
        changed = baseline['remote'].get(json.dumps(path), digest(None)) != digest(live)
        label = '.'.join(path)
        if path not in current and path[-1] == 'user_memory':
            continue
        if path not in current and any(
                path[:len(root)] == root and _get(local, path[:len(root) + 1]) is None
                for root in REPLACED_MAPS.values()):
            # Handle removal of an entire entry, including its remote-only fields, below.
            continue
        if path not in current and 'built_in_tools' in path:
            # Remove an entire optional system tool, never each of its child fields.
            tool_path = path[:path.index('built_in_tools') + 2]
            if _get(local, tool_path) is None:
                if changed and live is not None:
                    conflicts.append(label)
                _put(patch, tool_path, None)
                message = 'Remove · ' + '.'.join(tool_path)
                if message not in lines:
                    lines.append(message)
                continue
        if path not in current and (
                any(current.get(path[:size]) is not None for size in range(1, len(path)))
                or (isinstance(_get(local, path), dict) and _get(local, path))):
            # The value changed between an object and a plain value. Its new
            # leaves carry the whole change, so never write below or over them.
            # They do not compare a plain value edited remotely in the meantime.
            if isinstance(_get(local, path), dict) and changed and not isinstance(live, dict):
                conflicts.append(label)
            continue
        # A language preset inherits a setting it leaves out. It is sent whole, without nulls.
        if path not in current and path[:2] != REPLACED_MAPS['language_presets']:
            if (path[:2] == ('conversation_config', 'tts') and _get(local, path[:2]) is None
                    and _get(local, ('conversation_config', 'conversation', 'text_only'))):
                # A text-only draft without a voice has no synthesis settings to manage.
                continue
            # The API resets these fields with a value. They do not accept null.
            if isinstance(old, bool):
                desired = path[-1] in DEFAULT_ON or path[-2:] == ('file_input', 'enabled')
            elif path[-1] == 'backup_llm_config':
                desired = {'preference': 'default'}
            elif isinstance(old, list) and not path[-1].endswith('_events'):
                # An empty event list would switch events off instead of restoring the default.
                desired = []
        if desired == old:
            if changed and desired != live:
                lines.append('Keep remote · ' + label)
            continue
        if path[-1] in ('tool_ids', 'knowledge_base', 'pronunciation_dictionary_locators'):
            desired, conflict = _references(path, old, desired, live)
            if conflict:
                conflicts.append(label)
        elif changed and desired != live:
            conflicts.append(label)
        if desired != live:
            _put(patch, path, desired)
            lines.append('%s · %s → %s' % (label, _summary(live), _summary(desired)))
    _complete_maps(baseline, local, remote, patch, lines, conflicts)
    if conflicts:
        lines.insert(0, 'Conflict · ' + ', '.join(conflicts))
    return patch, '\n'.join(lines) or 'No pending changes.', conflicts


def _summary(value):
    return json.dumps(redact(value), ensure_ascii=False)
