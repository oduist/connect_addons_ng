"""Working hours for Telnyx numbers and call flows."""
import logging

from odoo import fields
from odoo.exceptions import ValidationError

from .texml_response import VoiceResponse

logger = logging.getLogger(__name__)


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
    now = fields.Datetime.now()
    local = fields.Datetime.context_timestamp(
        schedule.with_context(tz=schedule.tz or 'UTC'), now)
    status = schedule.get_status(at_dt=now)
    if (status['available']
            and _includes(local.month, route.month_from, route.month_to)
            and _includes(local.day, route.day_from, route.day_to)):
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
            telnyx_closed_path=path + (key,)).render(request=request, params=params)

    message = status['prompt_message'] or route.closed_message
    if message:
        if route._name == 'connect.telnyx.callflow':
            response.say(message, language=route.language, voice=route._get_say_voice())
        else:
            response.say(message)
    response.hangup()
    return response
