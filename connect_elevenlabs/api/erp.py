"""ERP-specific request checks and links between reviewed operations."""
from datetime import date
from urllib.parse import urlsplit

from odoo.exceptions import ValidationError
from odoo.tools import email_normalize


# Follow-ups only fill a form. Each new read or write still goes through
# the normal server-side policy. Never use an action or URL supplied by an API.
LISTS = {
    # Source, result key, identifier, label, destination, path argument.
    'smb_list_products': ('', 'id', 'name', 'smb_get_product', 'product_id'),
    'smb_list_services': ('', 'id', 'name', 'smb_get_service', 'service_id'),
    'smb_list_staff': ('', 'id', 'name', 'smb_get_staff_member', 'staff_id'),
    'smb_list_locations': ('', 'id', 'name', 'smb_get_location', 'location_id'),
    'smb_list_holidays': ('', 'id', 'name', 'smb_get_holiday', 'holiday_id'),
    'smb_list_assets': ('', 'id', 'name', 'smb_get_asset', 'asset_id'),
    'smb_list_knowledge_sources': ('', 'id', 'original_filename', 'smb_get_knowledge_source', 'source_id'),
    'smb_list_customer_facing_agents': ('', 'agent_id', 'name', 'reception_list_receptionist_conversations', 'agent_id'),
    'smb_list_reseller_workspaces': ('workspaces', 'workspace_id', 'business_name',
                                     'smb_get_reseller_workspace_usage', 'workspace_id'),
    'reception_list_conversations': ('conversations', 'conversation_id', 'channel',
                                     'reception_get_conversation', 'conversation_id'),
    'reception_list_receptionist_conversations': ('conversations', 'conversation_id', 'channel',
                                                  'reception_get_conversation', 'conversation_id'),
    'list_tickets': ('results', 'id', 'subject', 'get_ticket', 'ticket_id'),
    'list_ticket_sla_policies': ('results', 'id', 'name', 'get_ticket_sla_policy', 'policy_id'),
    'list_ticket_tags': ('results', 'id', 'name', 'update_ticket_tag', 'tag_id'),
    'get_projects': ('projects', 'project_id', 'name', 'get_project_by_id', 'project_id'),
    'dubbing_project_list': ('projects', 'project_id', 'reference', 'dubbing_project_get', 'project_id'),
    'list_text_to_speech_generations': ('generations', 'id', 'status', 'get_text_to_speech_generation', 'generation_id'),
}


def _check_requester(requester):
    # A null requester is an explicit option for an unassigned support case.
    if requester is None:
        return
    kind = requester.get('type')
    if kind not in ('email', 'user_id', 'slack'):
        raise ValidationError('Select an email address, ElevenLabs user ID or Slack identity.')
    keys = {'team_id', 'user_id'} if kind == 'slack' else {'value'}
    optional = {'full_name'} if kind != 'user_id' else set()
    if requester.keys() - keys - optional - {'type'}:
        raise ValidationError('Use only the identifiers for the selected requester type.')
    for key in keys | optional:
        value = requester.get(key)
        if value is None and key in optional:
            continue
        if not isinstance(value, str) or not value.strip() or not value.isprintable():
            raise ValidationError('Check the requester name and identifiers.')
    if kind == 'email':
        address = requester['value']
        normalized = email_normalize(address)
        if not normalized or normalized.casefold() != address.casefold():
            raise ValidationError('Enter one valid requester email address without a display name.')


def check_inputs(operation, body):
    if operation in ('create_ticket', 'create_ticket_message'):
        if body.get('author') != {'type': 'human_agent'}:
            raise ValidationError('Use the human agent as the author when working from Odoo.')
        if operation == 'create_ticket':
            _check_requester(body['requester'])
            if not body['subject'].strip():
                raise ValidationError('Enter the ticket subject.')
        elif not body['body'].strip():
            raise ValidationError('Enter a note or reply before reviewing it.')
    if operation in ('smb_create_holiday', 'smb_update_holiday'):
        def day(value):
            try:
                return date(value['year'], value['month'], value['day'])
            except (TypeError, KeyError, ValueError, OverflowError):
                raise ValidationError('Enter a valid holiday date with a year, month and day.') from None

        start = day(body['start_date']) if 'start_date' in body else None
        end = day(body['end_date']) if 'end_date' in body else None
        if start and end and end < start:
            raise ValidationError('A holiday must end on or after its first day.')
    if operation == 'generate' and not body['prompt'].strip():
        raise ValidationError('Describe the instrumental queue music.')
    if operation in ('smb_add_url_source', 'dubbing_project_create', 'audio_native_update_content_from_url',
                     'add_project', 'edit_project_content'):
        for name in ('url', 'source_url', 'from_url'):
            if not body.get(name):
                continue
            try:
                url = urlsplit(body[name])
                if url.scheme != 'https' or not url.hostname or url.username is not None or url.fragment:
                    raise ValueError()
            except (ValueError, TypeError):
                raise ValidationError('Use an HTTPS source without inline credentials or a fragment.') from None
    if operation == 'dubbing_project_create' and bool(body.get('file')) == bool(body.get('source_url')):
        raise ValidationError('Provide exactly one source file or HTTPS URL for dubbing.')


def receipt_id(result, key):
    """Studio nests creation IDs under project or chapter. Never trust a request ID."""
    for part in key.split('.'):
        if not isinstance(result, dict):
            return None
        result = result.get(part)
    return result if isinstance(result, str) and result.strip() else None


def followups(operation, result):
    if operation in LISTS:
        key, field, title, target, param = LISTS[operation]
        rows = result.get(key) if key and isinstance(result, dict) else result
        if isinstance(rows, list):
            for row in rows:
                if isinstance(row, dict) and isinstance(row.get(field), str) and row[field]:
                    yield {'operation': target, 'title': row.get(title) or row[field],
                           'detail': ' · '.join(str(row[k]) for k in ('status', 'priority', 'price')
                                               if row.get(k) is not None) or row[field],
                           'path': {param: row[field]}}
    elif isinstance(result, dict):
        if operation in ('get_ticket', 'create_ticket', 'update_ticket') and result.get('id'):
            ticket = {'ticket_id': result['id']}
            yield {'operation': 'create_ticket_message', 'title': 'Reply or add an internal note',
                   'path': ticket, 'body': {'visibility': 'internal'}}
            yield {'operation': 'update_ticket', 'title': 'Update ticket', 'path': ticket}
        if operation in ('smb_get_product', 'smb_create_product', 'smb_update_product',
                         'smb_adjust_product_stock', 'smb_update_product_stock') and result.get('id'):
            product = {'product_id': result['id']}
            yield {'operation': 'smb_update_product', 'title': 'Edit product', 'path': product}
            stock = result.get('stock')
            if isinstance(stock, dict):
                for location, count in stock.items():
                    yield {'operation': 'smb_update_product_stock', 'title': 'Set stock',
                           'detail': f'{location} · {count} on hand', 'path': product,
                           'body': {'location_id': location, 'expected_on_hand': count}}
                yield {'operation': 'smb_adjust_product_stock', 'title': 'Adjust stock by location',
                       'path': product}
        if operation == 'reception_get_conversation' and result.get('conversation_id'):
            yield {'operation': 'reception_get_conversation_recording', 'title': 'Listen to recording',
                   'path': {'conversation_id': result['conversation_id']}}
        if operation == 'dubbing_project_create' and result.get('project_id'):
            yield {'operation': 'dubbing_project_get', 'title': 'Check dubbing progress',
                   'path': {'project_id': result['project_id']}}
        if operation == 'create_text_to_speech_generation' and result.get('id'):
            yield {'operation': 'get_text_to_speech_generation', 'title': 'Check narration progress',
                   'path': {'generation_id': result['id']}}
