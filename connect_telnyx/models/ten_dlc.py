"""Read-only US long-code diagnostics. Discard registration forms and sample messages."""
import re

from markupsafe import Markup

from odoo.exceptions import UserError

from .ai_results import IDENTIFIER
from .flow_graph import E164
from .utils import has_errors


INCOMPLETE = 'Telnyx returned incomplete 10DLC data. The previous report was retained.'
CODE = re.compile(r'[A-Z0-9_]{1,48}')
REASONS = {
    '40010': 'The sending number lacks US 10DLC registration. Ask an administrator to check its campaign.',
    '40019': 'A carrier rejected the campaign tagging. Check the US 10DLC number assignment.',
    '40301': 'Sender registration is required. Check the destination and the sender type with Telnyx.',
}
MAPPINGS = ('tmobileNumberMappingStatus', 'attNumberMappingStatus', 'nonTmobileNumberMappingStatus')


def delivery_reason(code):
    return REASONS.get(str(code))


def _code(item, field):
    value = item.get(field)
    return value if isinstance(value, str) and CODE.fullmatch(value) else 'UNKNOWN'


def _key(value):
    if not isinstance(value, str) or not IDENTIFIER.fullmatch(value):
        raise UserError(INCOMPLETE)
    return value


def _pages(settings, path, key, **params):
    result, total = {}, None
    for page in range(1, 21):
        response = settings._telnyx_api_request(
            'GET', '10dlc/' + path, params=dict(params, page=page, recordsPerPage=50), timeout=8)
        if has_errors(response) or response.get('page') != page:
            raise UserError(INCOMPLETE)
        rows, count = response.get('records'), response.get('totalRecords')
        if (not isinstance(rows, list) or type(count) is not int or count < 0
                or (total is not None and count != total)):
            raise UserError(INCOMPLETE)
        total = count
        for row in rows:
            if has_errors(row):
                raise UserError(INCOMPLETE)
            value = row.get(key)
            if key == 'phoneNumber':
                if not isinstance(value, str) or not E164.fullmatch(value):
                    raise UserError(INCOMPLETE)
            else:
                _key(value)
            if value in result:
                raise UserError(INCOMPLETE)
            result[value] = row
        if len(result) == total:
            return result
        if not rows or len(result) > total:
            break
    raise UserError(INCOMPLETE)


def _brand(item):
    identity, state = _code(item, 'identityStatus'), _code(item, 'status')
    advice = ''
    if state == 'REGISTRATION_FAILED':
        advice = 'Review the brand registration rejection in Telnyx.'
    elif state != 'OK':
        advice = 'Wait for brand registration or check its status.'
    elif identity not in ('VERIFIED', 'VETTED_VERIFIED'):
        advice = 'Check the brand identity verification.'
    return {'id': _key(item.get('tcrBrandId') or item['brandId']), 'identity': identity,
            'status': state, 'advice': advice}


def _campaign(item, brand):
    stage, state = _code(item, 'campaignStatus'), _code(item, 'status')
    advice = ''
    if item.get('mock'):
        advice = 'This is a test campaign.'
    elif item.get('isTMobileSuspended') or stage == 'TCR_SUSPENDED':
        advice = 'Review the campaign suspension.'
    elif state == 'EXPIRED' or stage == 'TCR_EXPIRED':
        advice = 'Review the expired campaign.'
    elif (stage.endswith(('_REJECTED', '_FAILED')) or item.get('submissionStatus') == 'FAILED'
          or item.get('failureReasons')):
        advice = 'Review the campaign rejection or provisioning failure in Telnyx.'
    elif state != 'ACTIVE' or stage not in ('MNO_PROVISIONED', 'ACTIVE'):
        advice = 'Confirm carrier provisioning before sending.'
    return {'id': _key(item.get('tcrCampaignId') or item['campaignId']), 'brand': brand['id'],
            'status': state, 'stage': stage, 'advice': advice or brand['advice']}


def _line(phone, number, assignment, campaigns, profile):
    row = {'number': phone, 'status': 'UNASSIGNED', 'campaign': '—',
           'profile': 'Current' if number.get('messaging_profile_id') == profile else 'Other or missing'}
    advice = 'Assign the number to an approved campaign.'
    if assignment:
        key = _key(assignment.get('telnyxCampaignId') or assignment.get('campaignId'))
        row['status'] = _code(assignment, 'assignmentStatus')
        campaign = campaigns.get(key)
        row['campaign'] = campaign['id'] if campaign else key
        mappings = [_code(assignment, field) for field in MAPPINGS]
        if row['status'].startswith('FAILED'):
            advice = 'Check why the number assignment failed.'
        elif row['status'] != 'ASSIGNED':
            advice = 'Confirm the number assignment status.'
        elif not campaign:
            advice = 'Verify the shared or unknown campaign with its owner.'
        elif assignment.get('brandId') and assignment['brandId'] != campaign['brand_key']:
            advice = 'The number and campaign identify different brands.'
        elif campaign['advice']:
            advice = campaign['advice']
        elif any(value in ('FAILED', 'DELETED') for value in mappings):
            advice = 'Carrier mapping failed or was removed.'
        elif any(value != 'ADDED' for value in mappings):
            advice = 'Carrier mapping is pending or unconfirmed.'
        elif row['profile'] != 'Current':
            advice = 'Check the messaging profile assignment.'
        else:
            advice = ''
    row['advice'] = advice
    return row


def get_report(settings, profile):
    brands, campaigns, lookup = [], [], {}
    source = _pages(settings, 'brand', 'brandId')
    if len(source) > 25:
        raise UserError('This account has more than 25 brands. Review the full registry in Telnyx.')
    for bid, item in source.items():
        brand = _brand(item)
        brands.append(brand)
        for cid, campaign in _pages(settings, 'campaign', 'campaignId', brandId=bid).items():
            if campaign.get('brandId') != bid:
                raise UserError(INCOMPLETE)
            data = _campaign(campaign, brand)
            campaigns.append(data)
            for identity in {cid, data['id']}:
                if identity in lookup:
                    raise UserError(INCOMPLETE)
                lookup[identity] = dict(data, brand_key=bid)
    assignments = _pages(settings, 'phone_number_campaigns', 'phoneNumber')
    numbers = settings._telnyx_inventory('phone_numbers/messaging')
    lines = []
    for line in numbers.values():
        if line.get('country_code') != 'US' or line.get('type') not in ('long-code', 'longcode', 'long_code', 'local'):
            continue
        phone = line.get('phone_number')
        if not isinstance(phone, str) or not E164.fullmatch(phone):
            raise UserError(INCOMPLETE)
        lines.append(_line(phone, line, assignments.get(phone), lookup, profile))
    return {'brands': brands, 'campaigns': campaigns, 'lines': lines, 'total': len(numbers),
            'assignments': len(assignments)}


def table(title, rows, columns, empty):
    heading = Markup('<h5 class="mt-3">{} ({})</h5>').format(title, len(rows))
    if not rows:
        return heading + Markup('<p class="text-muted">{}</p>').format(empty)
    headings = Markup('').join(Markup('<th>{}</th>').format(caption) for key, caption in columns)
    body = Markup('')
    for row in rows:
        cells = Markup('').join(Markup('<td>{}</td>').format(row[key]) for key, caption in columns)
        body += Markup('<tr>{}<td>{}</td></tr>').format(cells, row['advice'] or 'Checks passed')
    return heading + Markup(
        '<div class="table-responsive"><table class="table table-sm"><thead><tr>{}<th>Review</th>'
        '</tr></thead><tbody>{}</tbody></table></div>').format(headings, body)


def render(report):
    return (table('Brands', report['brands'], [('id', 'Brand'), ('identity', 'Identity'),
                                             ('status', 'Registration')], 'No brands registered on this account.')
            + table('Campaigns', report['campaigns'], [('id', 'Campaign'), ('brand', 'Brand'),
                                                      ('status', 'Lifecycle'), ('stage', 'Carrier stage')],
                    'No campaigns returned for these brands.')
            + table('US local numbers', report['lines'], [('number', 'Sender'), ('profile', 'SMS profile'),
                                                          ('campaign', 'Campaign'), ('status', 'Assignment')],
                    'No US local numbers among the %s account numbers checked.' % report['total'])
            + Markup('<p class="text-muted">Account assignments: {}. A completed check does not guarantee delivery.</p>'
                     ).format(report['assignments']))
