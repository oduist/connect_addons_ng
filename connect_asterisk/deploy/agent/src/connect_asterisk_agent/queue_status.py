"""Managed queue observations and narrow pause reconciliation over local AMI."""
import logging
import re

LOG = logging.getLogger(__name__)
QUEUE = re.compile(r'q([0-9]{1,15})')
DEVICE = re.compile(r'PJSIP/([a-zA-Z0-9][a-zA-Z0-9_.-]{0,62})')


def count(event, key):
    value = str(event.get(key, ''))
    return min(int(value), 2147483647) if re.fullmatch(r'[0-9]{1,10}', value) else 0


async def observe(ami):
    if not ami or not ami.is_connected:
        return None
    try:
        events = await ami.action({'Action': 'QueueStatus'}, collect_events=True)
    except Exception as exc:
        LOG.warning('QueueStatus unavailable (%s)', type(exc).__name__)
        return None
    queues = {}
    for event in events:
        m = QUEUE.fullmatch(event.get('Queue', ''))
        if not m:
            continue
        queue = queues.setdefault(m[1], {'members': {}})
        if event.get('Event') == 'QueueParams':
            queue.update(waiting=count(event, 'Calls'), hold=count(event, 'Holdtime'),
                         talk=count(event, 'TalkTime'), completed=count(event, 'Completed'),
                         abandoned=count(event, 'Abandoned'))
        elif event.get('Event') == 'QueueMember' and event.get('Membership') == 'static':
            device = DEVICE.fullmatch(event.get('Location', ''))
            if not device or device[1].startswith('provider-'):
                continue
            queue['members'][device[1]] = {
                'calls': count(event, 'CallsTaken'), 'last': count(event, 'LastCall'),
                'busy': event.get('InCall') == '1', 'status': count(event, 'Status'),
                'paused': event.get('Paused') == '1'}
    return queues


async def reconcile(ami, queues, desired):
    # The server cannot invent an interface, a queue or any extra AMI headers.
    if not queues or not isinstance(desired, dict):
        return
    for number, data in queues.items():
        commands = desired.get(number)
        if not isinstance(commands, dict) or not QUEUE.fullmatch('q' + number):
            continue
        for device, member in data['members'].items():
            state = commands.get(device)
            if state not in ('ready', 'break', 'offline') or not DEVICE.fullmatch('PJSIP/' + device):
                continue
            paused = state != 'ready'
            if member['paused'] == paused:
                continue
            try:
                reply = await ami.action(dict(Action='QueuePause', Queue='q' + number, Interface='PJSIP/' + device,
                                              Paused='true' if paused else 'false', Reason='Oduist ' + state))
                if reply.get('Response') != 'Success':
                    LOG.warning('QueuePause rejected on q%s', number)
            except Exception as exc:
                LOG.warning('QueuePause unavailable (%s)', type(exc).__name__)
                return
