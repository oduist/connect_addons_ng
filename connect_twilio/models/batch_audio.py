"""Bounded batch job metadata and transcript parsing. Never keep raw callback bodies."""

import re
import time

from odoo.exceptions import UserError

from .voice_configuration_api import fixed_request

TRANSCRIPTIONS = 'https://voice.twilio.com/v3/Transcriptions'
COMMUNICATIONS = 'https://conversations.twilio.com/v2/Conversations/%s/Communications'
JOB = re.compile(r'voice_transcription_[a-zA-Z0-9]{1,100}')
CONVERSATION = re.compile(r'conv_conversation_[a-zA-Z0-9]{1,100}')
MAX_TEXT = 2_000_000


def pages(client, endpoint, key, **filters):
    """The generated v3 SDK duplicates pageToken as PageToken. Keep the documented spelling."""
    seen, deadline = set(), time.monotonic() + 30
    params = dict(filters, pageSize=50)
    for _ in range(20):
        data = fixed_request(client, 'GET', endpoint, params=params)
        items = data.get(key)
        meta = data.get('meta')
        if not isinstance(items, list) or not isinstance(meta, dict) or len(items) > 50:
            raise UserError('Incomplete Twilio processing page.')
        for item in items:
            if not isinstance(item, dict):
                raise UserError('Invalid Twilio processing result.')
            yield item
        token = meta.get('nextToken')
        if not token:
            return
        if not isinstance(token, str) or token in seen or len(token) > 2048 or time.monotonic() >= deadline:
            break
        seen.add(token)
        params = dict(params, pageToken=token)
    raise UserError('Twilio processing returned too many pages or an invalid continuation.')


def transcript_text(sentences):
    if not isinstance(sentences, list) or not sentences:
        raise UserError('Twilio returned no transcript sentences.')
    pieces = {}
    total = 0
    for part in sentences:
        if not isinstance(part, dict):
            raise UserError('Invalid transcript sentence.')
        n, text = part.get('sentenceIndex'), part.get('text')
        channel = part.get('audioChannelIndex')
        if (type(n) is not int or n < 1 or n in pieces or not isinstance(text, str) or '\x00' in text
                or channel is not None and (type(channel) is not int or channel not in (1, 2))):
            raise UserError('Invalid or duplicate transcript sentence.')
        line = text.strip()
        pieces[n] = ('[%s] %s' % (channel, line)) if channel and line else line
        total += len(pieces[n]) + 1
        if total > MAX_TEXT:
            raise UserError('The transcript exceeds the Connect text limit.')
    if max(pieces) != len(pieces):
        raise UserError('The transcript is incomplete.')
    result = '\n'.join(pieces[i] for i in sorted(pieces) if pieces[i])
    if not result:
        raise UserError('Twilio returned no transcript text.')
    return result


def conversation_text(client, account, conversation, job, recording, call):
    """Use only the transcription communications attributable to this exact recording or job."""
    if not CONVERSATION.fullmatch(conversation or '') or not JOB.fullmatch(job or ''):
        raise UserError('This transcription has no confirmed conversation.')
    pieces, seen, size = [], set(), 0
    for row in pages(client, COMMUNICATIONS % conversation, 'communications'):
        if row.get('accountId') != account or row.get('conversationId') != conversation:
            raise UserError('Unexpected conversation or account.')
        content = row.get('content')
        if not isinstance(content, dict) or content.get('type') != 'TRANSCRIPTION':
            continue
        key = row.get('id')
        resource = row.get('resourceId') or ''
        direct = re.fullmatch(re.escape(job) + r'(?:[.:#/_-]?[0-9]+)?', resource)
        if not direct and row.get('channelId') not in (recording, job):
            raise UserError('Cannot attribute all speech in the conversation to this recording.')
        if (not isinstance(key, str) or not key or key in seen or not isinstance(content.get('text'), str)
                or row.get('channelId') not in (None, '', recording, job, call)):
            raise UserError('Ambiguous or duplicate communication in the stored transcript.')
        seen.add(key)
        text = content['text'].strip()
        size += len(text) + 1
        if size > MAX_TEXT:
            raise UserError('The stored transcript exceeds the Connect text limit.')
        pieces.append((row.get('occurredAt') or row.get('createdAt') or '', len(pieces), text))
    if not pieces:
        raise UserError('No matching transcription communications were found.')
    return '\n'.join(text for _, _, text in sorted(pieces) if text)
