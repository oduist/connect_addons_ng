"""Working hours for Telnyx numbers and call flows."""
import logging

from odoo import fields
from odoo.exceptions import ValidationError

from odoo.addons.connect.models.call import CALL_END_STATUSES
from .texml_response import VoiceResponse

logger = logging.getLogger(__name__)

OPEN_REASONS = ('open', 'special_open')
HOURS = [
    ('open', 'Open during regular hours'), ('special_open', 'Open by exception'),
    ('closed', 'Outside regular hours'), ('holiday', 'Holiday closure'),
    ('special_closed', 'Outside special hours'), ('range', 'Outside date limits'),
]
ROUTES = [
    ('number', 'Number'), ('callflow', 'Call flow'), ('node', 'Schedule node'),
    ('ring_group', 'Ring group'), ('queue', 'Queue'),
]


def check_ranges(routes):
    for route in routes:
        if not (1 <= route.month_from <= 12 and 1 <= route.month_to <= 12):
            raise ValidationError('Months must be between 1 and 12.')
        if not (1 <= route.day_from <= 31 and 1 <= route.day_to <= 31):
            raise ValidationError('Days of the month must be between 1 and 31.')


def _includes(value, start, end):
    # A range can wrap across New Year or the end of the month.
    if start > end:
        return value >= start or value <= end
    return start <= value <= end


def check_schedule(schedule, rule, now, call=None, point=None):
    """Use one calendar decision for a form, a graph step or its preview."""
    local = fields.Datetime.context_timestamp(schedule.with_context(tz=schedule.tz or 'UTC'), now)
    status = schedule.get_status(at_dt=now)
    if not status['available']:
        reason = {'holiday': 'holiday', 'special': 'special_closed'}.get(status.get('source'), 'closed')
    elif not (_includes(local.month, rule.get('month_from', 1), rule.get('month_to', 12))
              and _includes(local.day, rule.get('day_from', 1), rule.get('day_to', 31))):
        reason = 'range'
    else:
        reason = 'special_open' if status.get('source') == 'special' else 'open'
    if call and call._telnyx_signed_event() and (
            not call.telnyx_hours_state or call.telnyx_hours_state in OPEN_REASONS):
        # A failed device can set the aggregate to busy or no-answer while
        # the caller is still on the line for the fallback destination.
        root = call.sudo().channels.filtered(lambda leg: not (leg.parent_channel or leg.parent_sid))[:1]
        if root and (root.status or call.status) not in CALL_END_STATUSES:
            call.sudo().with_context(tracking_disable=True).write({
                'telnyx_hours_state': reason, 'telnyx_hours_point': point, 'telnyx_hours_at': now})
    return reason in OPEN_REASONS, status.get('prompt_message')


def render_closed(route, request, params):
    """Return None to continue the open route, otherwise the closed TeXML."""
    schedule = route.schedule_id
    if not schedule:
        return None
    call = route.env['connect.call']._telnyx_call_for_sid((request or {}).get('CallSid'))
    company = call._telnyx_route_company()
    if company and schedule.calendar_id.company_id and schedule.calendar_id.company_id != company:
        response = VoiceResponse()
        response.hangup()
        return response
    bounds = {key: route[key] for key in ('month_from', 'month_to', 'day_from', 'day_to')}
    opened, prompt = check_schedule(schedule, bounds, fields.Datetime.now(), call, route._name.split('.')[-1])
    if opened:
        return None

    response = VoiceResponse()
    if route.closed_exten:
        # A later edit to an extension may introduce a loop. Do not send
        # internal routing state to templates or trust webhook parameters.
        path = route.env.context.get('telnyx_closed_path', ())
        key = (route._name, route.id)
        if key in path or len(path) >= 32:
            logger.warning('Invalid Telnyx closed route at %s: %s', key, path)
            response.hangup()
            return response
        return route.closed_exten.with_context(
            telnyx_closed_path=path + (key,))._render(request=request, params=params)

    message = prompt or route.closed_message
    if message:
        if route._name == 'connect.telnyx.callflow':
            response.say(message, language=route.language, voice=route._get_say_voice())
        else:
            response.say(message)
    response.hangup()
    return response
