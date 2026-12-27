"""Exact per-leg Telnyx voice costs. Raw detail records are never persisted."""
from odoo import _ as translate
from odoo.addons.connect.compat import check_access, has_access
from collections import defaultdict
from datetime import timedelta
from decimal import Decimal
import logging

from markupsafe import Markup

from odoo import api, fields, models
from odoo.exceptions import AccessError, UserError

from odoo.addons.connect.models.call import CALL_END_STATUSES
from .utils import has_errors
from .conference import GUESTS, LEG
from .number_catalog import CURRENCY, money

_logger = logging.getLogger(__name__)
ADMIN = 'connect.group_admin'
DELAYS = (5, 15, 30, 60, 180, 360, 720, 1440)
SIP = 'sip-trunking'
CONTROL = 'call-control'
WEBRTC = 'webrtc'
PARTICIPANT = 'conference-participant'


class IncompleteDetail(Exception):
    """Missing, ambiguous, or inconsistent carrier data."""


def _identifier(value):
    if type(value) not in (str, int) or not value or len(str(value)) > 200:
        raise IncompleteDetail()
    return str(value)


def _records(settings, product, field, key):
    """A filtered request must be complete and every result must match exactly."""
    result = settings._telnyx_api_request('GET', 'detail_records', params={
        'filter[record_type]': product, 'filter[%s]' % field: _identifier(key), 'page[size]': 50,
    }, timeout=7)
    if has_errors(result):
        raise IncompleteDetail()
    rows, meta = result.get('data'), result.get('meta')
    if (not isinstance(rows, list) or not rows or not isinstance(meta, dict) or meta.get('total_pages') != 1
            or meta.get('total_results') != len(rows)
            or any(has_errors(row) or row.get('record_type') != product
                   or row.get(field) != key for row in rows)):
        raise IncompleteDetail()
    return rows


def _single(rows):
    if len(rows) != 1:
        raise IncompleteDetail()
    return rows[0]


def _control_record(settings, sip):
    control = _single(_records(settings, CONTROL, 'fs_channel_id', sip.get('fs_channel_id')))
    if sip.get('telnyx_session_id') and sip['telnyx_session_id'] != control.get('telnyx_session_id'):
        raise IncompleteDetail()
    return control


def _party_id(row):
    # Actual exports use uuid. The published detail schema also allows id.
    return _identifier(row.get('uuid') or row.get('id'))


def _seconds(value):
    return value if type(value) is int and 0 <= value <= 31 * 86400 else None


def _fee(row):
    # SIP, WebRTC and Voice API may have the same ID and even the same amount.
    product = row['record_type']
    ref = _party_id(row) if product == PARTICIPANT else _identifier(row.get('id'))
    amount = money(row.get('cost'), signed=True)
    currency = row.get('currency') or ''
    if amount is False or not isinstance(currency, str) or not CURRENCY.fullmatch(currency):
        raise IncompleteDetail()
    return {'product': product, 'id': ref, 'amount': amount, 'currency': currency,
            'seconds': _seconds(row.get('call_sec')), 'billed': _seconds(row.get('billed_sec')),
            'webrtc': bool(row.get('is_webrtc'))}


def _browser_fees(settings, sip):
    if sip.get('is_webrtc') is False:
        return []
    if sip.get('is_webrtc') is not True:
        raise IncompleteDetail()
    media = _single(_records(settings, WEBRTC, 'fs_channel_id', sip.get('fs_channel_id')))
    if (media.get('id') != _identifier(sip.get('id'))
            or media.get('telnyx_session_id') != _identifier(sip.get('telnyx_session_id'))):
        raise IncompleteDetail()
    return [_fee(media)]


def _participant_fee(row, seat):
    if 'is_telnyx_billable' in row and type(row['is_telnyx_billable']) is not bool:
        raise IncompleteDetail()
    if row.get('is_telnyx_billable') is False:
        # An exempt participant has a duration but no amount to add.
        return {'product': PARTICIPANT, 'id': _party_id(row), 'seat': seat, 'exempt': True,
                'seconds': _seconds(row.get('call_sec')), 'billed': _seconds(row.get('billed_sec'))}
    return dict(_fee(row), seat=seat)


def _matches_participant(party, control):
    session = control.get('telnyx_session_id')
    return (party.get('call_leg_id') == _identifier(control.get('telnyx_leg_id'))
            and (not session or not party.get('call_session_id') or party['call_session_id'] == session))


def _conference_parties(settings, control):
    anchor = _single(_records(settings, PARTICIPANT, 'call_leg_id', control.get('telnyx_leg_id')))
    if not _matches_participant(anchor, control):
        raise IncompleteDetail()
    parties = _records(settings, PARTICIPANT, 'conference_id', anchor.get('conference_id'))
    if (len({_party_id(p) for p in parties}) != len(parties)
            or len({_identifier(p.get('call_leg_id')) for p in parties}) != len(parties)
            or _party_id(anchor) not in {_party_id(p) for p in parties if _matches_participant(p, control)}):
        raise IncompleteDetail()
    host = _single([p for p in parties if _party_id(p) == _party_id(anchor)])
    first, second = _participant_fee(anchor, 0), _participant_fee(host, 0)
    if (first.get('currency') != second.get('currency') or first.get('exempt') != second.get('exempt')
            or first['seconds'] != second['seconds'] or first['billed'] != second['billed']
            or Decimal(first.get('amount', 0)) != Decimal(second.get('amount', 0))):
        raise IncompleteDetail()
    return parties


def _private_fees(parties):
    if len(parties) != 2:
        raise IncompleteDetail()
    return [_participant_fee(party, seat) for seat, party in enumerate(parties)]


def _unanswered(row):
    """Only explicit carrier evidence can explain a missing browser transport."""
    return all(type(row.get(key)) is int and row[key] == expected for key, expected in (
        ('attempted', 1), ('connected', 0), ('completed', 0), ('call_sec', 0), ('billed_sec', 0)))


def _invitation_fees(settings, call, items):
    """Keep the original call duration and attribute the private browser leg to it."""
    ref = call.telnyx_keypad_charge_ref
    state = call.telnyx_keypad_state
    if state == 'unavailable' and ref == {'started': False}:
        return
    if (not isinstance(ref, dict) or ref.get('root') != call.telnyx_call_sid
            or ref.get('company') != call.company_id.id or call._telnyx_route_company() != call.company_id
            or not ref.get('account') or ref['account'] != call._keypad_account()
            or not ref.get('peer') or ref['peer'] == ref['root']):
        raise IncompleteDetail()
    peer = _single(_records(settings, SIP, 'call_control_id', ref['peer']))
    if (peer.get('is_callcontrol') is not True or peer.get('is_webrtc') is not False
            or peer.get('direction') != 'outbound'):
        raise IncompleteDetail()
    control = _control_record(settings, peer)
    session = _records(settings, SIP, 'telnyx_session_id', peer.get('telnyx_session_id'))
    if peer not in session:
        raise IncompleteDetail()
    fees = [_fee(peer), _fee(control)]
    if (len(session) == 1 and not ref.get('conference')
            and state in ('unanswered', 'busy', 'canceled', 'unavailable')):
        if not (_unanswered(peer) and _unanswered(control)):
            raise IncompleteDetail()
    elif len(session) == 2:
        browser = _single([row for row in session if row.get('id') != peer.get('id')])
        if (browser.get('is_webrtc') is not True or browser.get('is_callcontrol') is not False
                or browser.get('direction') != 'inbound' or browser.get('call_control_id')
                or browser.get('fs_channel_id') == peer.get('fs_channel_id')):
            raise IncompleteDetail()
        fees.extend([_fee(browser), *_browser_fees(settings, browser)])
    else:
        raise IncompleteDetail()
    seen = {(item['product'], item['id']) for item in items}
    if any((item['product'], item['id']) in seen for item in fees):
        raise IncompleteDetail()
    items.extend(dict(item, keypad=True) for item in fees)
    if state == 'ended' and ref.get('conference'):
        parties = _conference_parties(settings, control)
        if not any(p.get('call_session_id') == peer['telnyx_session_id']
                   and _matches_participant(p, control) for p in parties):
            raise IncompleteDetail()
        items.extend(dict(item, keypad=True) for item in _private_fees(parties))
    elif ref.get('conference') or state not in ('declined', 'busy', 'unanswered', 'canceled', 'unavailable'):
        raise IncompleteDetail()


def _hosted_fees(settings, source, control, parties, items):
    """Seat 0 is the host, 1 the original caller, and 2–5 are guest invitations."""
    guests = source.telnyx_guests or []
    if not isinstance(guests, list) or len(guests) > GUESTS or len(parties) > GUESTS + 2:
        raise IncompleteDetail()
    host = _single([p for p in parties if _matches_participant(p, control)])
    items.append(_participant_fee(host, 0))
    remaining = [p for p in parties if p is not host]
    reserved = {source.sid, source.parent_channel.sid, source.telnyx_consult_peer.sid}
    seen = {(item['product'], item['id']) for item in items}
    for seat, guest in enumerate(guests, 2):
        sid = guest.get('sid') if isinstance(guest, dict) else None
        if not isinstance(sid, str) or not LEG.fullmatch(sid) or sid in reserved:
            raise IncompleteDetail()
        reserved.add(sid)
        sip = _single(_records(settings, SIP, 'call_control_id', sid))
        if sip.get('is_callcontrol') is not True:
            raise IncompleteDetail()
        guest_control = _control_record(settings, sip)
        participant = _single([p for p in remaining if _matches_participant(p, guest_control)])
        charges = [dict(_fee(sip), seat=seat), dict(_fee(guest_control), seat=seat),
                   _participant_fee(participant, seat)]
        charges.extend(dict(item, seat=seat) for item in _browser_fees(settings, sip))
        if any((item['product'], item['id']) in seen for item in charges):
            raise IncompleteDetail()
        seen.update((item['product'], item['id']) for item in charges)
        items.extend(charges)
        remaining.remove(participant)
    # Telnyx may change both IDs when the original caller enters the room.
    # Assign the remaining row only after every guest has a verified match.
    items.append(_participant_fee(_single(remaining), 1))


def summarize(legs):
    """Separate known subtotals from completeness. Never add unlike currencies."""
    totals = defaultdict(Decimal)
    seen = {}
    complete = bool(legs)
    for leg in legs:
        if leg.telnyx_hosted and leg.telnyx_forward_status == 'answered':
            peer = leg.telnyx_consult_peer
            expected = 2 + len(leg.sudo().telnyx_guests or [])
            if not peer or peer not in legs or {
                    item.get('seat') for item in peer.telnyx_fee_items or [] if item['product'] == PARTICIPANT
            } != set(range(expected)):
                complete = False
        if not leg.telnyx_fee_items or not leg.telnyx_fee_complete:
            complete = False
        # Older reconciliations omitted the separately billed browser product.
        fees = leg.telnyx_fee_items or []
        if ({item['id'] for item in fees if item['product'] == SIP and item.get('webrtc')}
                != {item['id'] for item in fees if item['product'] == WEBRTC}):
            complete = False
        for item in leg.telnyx_fee_items or []:
            if item.get('exempt'):
                continue
            key = (item['product'], item['id'])
            value = (item['currency'], Decimal(item['amount']))
            if key in seen:
                if seen[key] != value:
                    complete = False
                continue
            seen[key] = value
            totals[value[0]] += value[1]
    return complete, dict(totals)


def display_amounts(totals):
    return ' + '.join('%s %s' % (format(value.normalize(), 'f'), unit) for unit, value in sorted(totals.items()))


def _room_table(source, legs):
    """Display only normalized fields. Call SIDs, labels and guest numbers stay private."""
    host, caller = source.telnyx_consult_peer, source.parent_channel
    if not host or not caller or host not in legs or caller not in legs:
        return Markup('')
    env = source.env
    labels = [translate('Host'), translate('Caller')] + [
        translate('Guest %(number)s', number=i + 1) for i in range(len(source.sudo().telnyx_guests or []))
    ]
    headings = [translate('Call (s)'), translate('Billed (s)'), translate('Transport'), translate('WebRTC'),
                translate('Voice API'), translate('In room (s)'), translate('Room billed (s)'), translate('Room fee')]
    cells = defaultdict(dict)
    for seat, line in ((0, host), (1, caller)):
        for item in line.telnyx_fee_items or []:
            if item['product'] == PARTICIPANT and 'seat' not in item:
                continue
            cells[item.get('seat', seat)][item['product']] = item

    def amount(item):
        if item.get('exempt'):
            return translate('Exempt')
        return display_amounts({item['currency']: Decimal(item['amount'])}) if item else None

    rows = []
    for seat, label in enumerate(labels):
        data = cells[seat]
        sip, room = data.get(SIP, {}), data.get(PARTICIPANT, {})
        values = [sip.get('seconds'), sip.get('billed'), amount(sip), amount(data.get(WEBRTC, {})),
                  amount(data.get(CONTROL, {})),
                  room.get('seconds'), room.get('billed'), amount(room)]
        cells_html = Markup('').join(Markup('<td>%s</td>') % (value if value is not None else '—')
                                     for value in values)
        rows.append(Markup(
            '<tr><th scope="row" class="position-sticky start-0 bg-100 border-end fw-normal">%s</th>%s</tr>'
        ) % (label, cells_html))
    return Markup(
        '<p class="text-muted mb-2">%s</p>'
        '<div class="table-responsive"><table class="table table-sm text-nowrap">'
        '<caption class="visually-hidden">%s</caption><thead><tr>'
        '<th scope="col" class="position-sticky start-0 bg-100 border-end">%s</th>'
        '%s</tr></thead><tbody>%s</tbody></table></div>'
    ) % (translate('Conference breakdown · Included in known voice charges'),
         translate('Conference breakdown'), translate('Participant'),
         Markup('').join(Markup('<th scope="col">%s</th>') % h for h in headings), Markup('').join(rows))


def _check_admin(env):
    if not env.su and not env.user.has_group(ADMIN):
        raise AccessError('Only Connect administrators can reconcile call charges.')


class ChargeChannel(models.Model):
    _inherit = 'connect.channel'

    telnyx_fee_items = fields.Json(groups=ADMIN, readonly=True, copy=False)
    telnyx_fee_complete = fields.Boolean(groups=ADMIN, readonly=True, copy=False)
    telnyx_fee_checked = fields.Datetime(groups=ADMIN, readonly=True, copy=False)
    telnyx_fee_next = fields.Datetime(groups=ADMIN, index=True, readonly=True, copy=False)
    telnyx_fee_tries = fields.Integer(groups=ADMIN, readonly=True, copy=False)
    telnyx_fee_transport = fields.Char(groups=ADMIN, string='Transport', compute='_show_fees')
    telnyx_fee_browser = fields.Char(groups=ADMIN, string='WebRTC', compute='_show_fees')
    telnyx_fee_control = fields.Char(groups=ADMIN, string='Voice API', compute='_show_fees')
    telnyx_fee_conference = fields.Char(groups=ADMIN, string='Conference', compute='_show_fees')
    telnyx_fee_billed = fields.Char(groups=ADMIN, string='Billed seconds', compute='_show_fees')
    telnyx_events = fields.Json(groups=ADMIN, readonly=True, copy=False)
    telnyx_progress = fields.Char(groups=ADMIN, string='Carrier events', compute='_show_events')

    @api.depends('telnyx_events', 'status')
    def _show_events(self):
        for leg in self:
            leg.telnyx_progress = ' → '.join(e['status'] for e in leg.telnyx_events or []) or leg.status

    @api.depends('telnyx_fee_items')
    def _show_fees(self):
        for leg in self:
            by_product = defaultdict(lambda: defaultdict(Decimal))
            billed = False
            for item in leg.telnyx_fee_items or []:
                if item.get('exempt') or (item.get('seat', 0) >= 2 and item['product'] != PARTICIPANT):
                    continue
                by_product[item['product']][item['currency']] += Decimal(item['amount'])
                if item['product'] == SIP and not item.get('keypad') and item.get('billed') is not None:
                    billed = str(item['billed'])
            leg.telnyx_fee_billed = billed
            leg.telnyx_fee_transport = display_amounts(by_product[SIP])
            leg.telnyx_fee_browser = display_amounts(by_product[WEBRTC])
            leg.telnyx_fee_control = display_amounts(by_product[CONTROL])
            leg.telnyx_fee_conference = display_amounts(by_product[PARTICIPANT])

    def _queue_cost(self):
        self.ensure_one()
        if self.status in CALL_END_STATUSES and self.sid:
            self.write({'telnyx_fee_complete': False, 'telnyx_fee_tries': 0,
                        'telnyx_fee_next': fields.Datetime.now() + timedelta(minutes=2)})

    def _charges_from_provider(self, settings, items):
        self.ensure_one()
        sip = _single(_records(settings, SIP, 'call_control_id', self.sid))
        items.append(_fee(sip))
        items.extend(_browser_fees(settings, sip))
        if not isinstance(sip.get('is_callcontrol'), bool):
            raise IncompleteDetail()
        source = self.sudo().search([
            ('telnyx_consult_peer', '=', self.id), ('telnyx_forward_status', '=', 'answered'),
            '|', ('telnyx_conference_sid', '!=', False), ('telnyx_consult_stage', 'in', ('connected', 'ended'))],
            limit=2)
        invitation = not self.parent_channel and self.call.telnyx_keypad_state
        if (len(source) > 1 or ((source or invitation) and not sip['is_callcontrol'])
                or (invitation and (source or self.sid != self.call.telnyx_call_sid))):
            raise IncompleteDetail()
        if not sip['is_callcontrol']:
            return
        control = _control_record(settings, sip)
        items.append(_fee(control))
        if invitation:
            return _invitation_fees(settings, self.call.sudo(), items)
        if not source:
            return
        if source.telnyx_hosted and (
                source.telnyx_consult_parent != self or not source.parent_channel
                or source.call != self.call.telnyx_consult_source
                or source.parent_channel.call != source.call or source.call.company_id != self.call.company_id
                or not has_access(source.call.with_env(self.env), 'read')):
            raise IncompleteDetail()
        parties = _conference_parties(settings, control)
        if source.telnyx_hosted:
            return _hosted_fees(settings, source, control, parties, items)
        items.extend(_private_fees(parties))

    def _refresh_cost(self, settings):
        """Keep verified amounts on partial refresh. A later pass may fill gaps."""
        self.ensure_one()
        result = []
        complete = False
        backoff = False
        try:
            self._charges_from_provider(settings, result)
            complete = True
        except IncompleteDetail:
            pass
        except UserError:
            backoff = True
            _logger.info('Telnyx cost request deferred for channel %s', self.id)
            if self.telnyx_fee_complete:
                # A failed request says nothing about amounts that were already verified.
                return False
        attempts = 0 if complete else self.telnyx_fee_tries + 1
        check = fields.Datetime.now()
        due = False
        if not complete and attempts <= len(DELAYS):
            due = check + timedelta(minutes=DELAYS[attempts - 1])
        values = {'telnyx_fee_tries': attempts, 'telnyx_fee_next': due, 'telnyx_fee_checked': check,
                  'telnyx_fee_complete': complete}
        if complete or len(result) > len(self.telnyx_fee_items or []):
            values['telnyx_fee_items'] = result
        self.write(values)
        return not backoff


class ChargeCall(models.Model):
    _inherit = 'connect.call'

    telnyx_charge_lines = fields.Many2many(
        'connect.channel', string='Conversation charges', groups=ADMIN, compute='_cost_summary')
    telnyx_charge_state = fields.Selection([
        ('empty', 'No detail yet'), ('pending', 'Waiting for detail'),
        ('partial', 'Incomplete'), ('unknown', 'Unavailable'), ('legacy', 'Legacy single-leg price'),
        ('complete', 'Complete'), ('separate', 'Separate currencies')],
        groups=ADMIN, compute='_cost_summary', string='Voice costs')
    telnyx_charge_summary = fields.Char(groups=ADMIN, compute='_cost_summary', string='Known voice charges')
    telnyx_conference_breakdown = fields.Html(
        groups=ADMIN, compute='_cost_summary', string='Conference breakdown')

    def _cost_legs(self):
        """Use visible, same-company legs only, including linked consultations."""
        self.ensure_one()
        # Older transfers kept just a forward link to the last consultation.
        children = self.telnyx_consultation_ids
        if self.telnyx_consultation_id and self.telnyx_consultation_id not in children:
            children |= self.search([('id', '=', self.telnyx_consultation_id.id)])
        calls = self | children.filtered(
            lambda child: child.company_id == self.company_id and (
                not child.partner.company_id or child.partner.company_id == self.company_id))
        return calls.channels.sorted('id')

    @api.depends('channels.telnyx_fee_items', 'channels.telnyx_fee_next', 'channels.telnyx_fee_complete',
                 'channels.telnyx_hosted', 'channels.telnyx_guests', 'channels.telnyx_consult_peer',
                 'channels.telnyx_forward_status', 'channels.parent_channel',
                 'channels.telnyx_fee_checked', 'telnyx_consultation_ids.channels.telnyx_fee_items',
                 'telnyx_consultation_ids.channels.telnyx_fee_complete',
                 'telnyx_consultation_ids.channels.telnyx_fee_next', 'telnyx_price', 'telnyx_price_unit',
                 'telnyx_consultation_id.channels.telnyx_fee_items',
                 'telnyx_consultation_id.channels.telnyx_fee_complete',
                 'telnyx_is_price_fetched', 'company_id')
    @api.depends_context('uid', 'company')
    def _cost_summary(self):
        for call in self:
            legs = call._cost_legs()
            complete, totals = summarize(legs)
            call.telnyx_charge_lines = legs
            call.telnyx_conference_breakdown = Markup('').join(
                _room_table(source, legs) for source in legs
                if source.telnyx_hosted and source.telnyx_forward_status == 'answered') or False
            if complete:
                state = 'complete' if len(totals) == 1 else 'separate'
            elif totals:
                state = 'partial'
            elif call.telnyx_is_price_fetched and call.telnyx_price_unit:
                state = 'legacy'
                totals = {call.telnyx_price_unit: Decimal(str(call.telnyx_price))}
            elif legs.filtered('telnyx_fee_next'):
                state = 'pending'
            elif legs.filtered('telnyx_fee_checked'):
                state = 'unknown'
            else:
                state = 'empty'
            call.telnyx_charge_state = state
            call.telnyx_charge_summary = display_amounts(totals) or False

    def _roll_up_price(self):
        """Maintain the original numeric API only for a complete single currency."""
        self.ensure_one()
        legs = self._cost_legs()
        if self.telnyx_is_price_fetched and not any(leg.telnyx_fee_items for leg in legs):
            # Carrier details expire. Keep a legacy price until a detail replaces it.
            return
        complete, totals = summarize(legs)
        single = complete and len(totals) == 1
        values = {'telnyx_is_price_fetched': single,
                  'telnyx_price': float(next(iter(totals.values()))) if single else False,
                  'telnyx_price_unit': next(iter(totals)) if single else False}
        if any(self[k] != v for k, v in values.items()):
            self.write(values)

    def _mark_cost(self, channel):
        self.ensure_one()
        if not channel.parent_channel and channel.sid and self.telnyx_call_sid != channel.sid:
            self.telnyx_call_sid = channel.sid
        if not self.env['connect.settings'].sudo().get_param('telnyx_fetch_call_prices'):
            return
        channel._queue_cost()
        for call in self | self.telnyx_consult_source:
            call._roll_up_price()

    @api.model
    def _reconcile_legs(self, legs):
        settings = self.env['connect.settings'].sudo()
        settings._telnyx_check_binding(required=False)
        touched = self.browse()
        for leg in legs:
            if not leg.sid or leg.status not in CALL_END_STATUSES or not leg.call.telnyx_result:
                continue
            ok = leg._refresh_cost(settings)
            touched |= leg.call
            if not ok:
                # A rate limit on one detail request can affect the whole account.
                break
        for call in touched | touched.telnyx_consult_source:
            call._roll_up_price()
        return touched

    def action_refresh_voice_charges(self):
        self.ensure_one()
        _check_admin(self.env)
        check_access(self, 'write')
        if not self.telnyx_result:
            raise UserError('Select a Telnyx call first.')
        legs = self._cost_legs().filtered(lambda r: r.status in CALL_END_STATUSES)
        if not legs:
            raise UserError('Wait for a call leg to finish.')
        # Refresh missing items first on long transfers. Keep HTTP requests bounded.
        epoch = fields.Datetime.to_datetime('1970-01-01')
        legs = legs.sorted(key=lambda leg: (leg.telnyx_fee_complete, leg.telnyx_fee_checked or epoch, leg.id))
        self._reconcile_legs(legs[:6])
        return {'type': 'ir.actions.client', 'tag': 'connect_telnyx.soft_reload'}

    @api.model
    def telnyx_fetch_call_prices_batch(self):
        _check_admin(self.env)
        settings = self.env['connect.settings'].sudo()
        if (not settings.get_param('telnyx_fetch_call_prices')
                or settings._telnyx_binding_state() in ('moved', 'disabled')):
            return
        now = fields.Datetime.now()
        legs = self.env['connect.channel'].search([
            ('telnyx_fee_next', '!=', False), ('telnyx_fee_next', '<=', now),
            ('status', 'in', CALL_END_STATUSES), ('call', '!=', False),
            ('create_date', '>=', now - timedelta(days=30)),
        ], order='telnyx_fee_next, id', limit=12)
        self._reconcile_legs(legs)
