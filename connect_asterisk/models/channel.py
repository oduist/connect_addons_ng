# -*- coding: utf-8 -*-
import logging
import re
import time
from datetime import datetime, timezone

from odoo import api, fields, models
from odoo.addons.connect.models.call import CALL_END_STATUSES
from odoo.addons.connect.models.settings import debug

logger = logging.getLogger(__name__)

# Q.850 hangup causes → core call status vocabulary, for channels that were
# never answered. An answered channel always ends 'completed'.
UNANSWERED_CAUSE_MAP = {
    '0': 'no-answer',    # Dial() or Queue() stopped ringing without a cause.
    '16': 'canceled',    # Normal Clearing before answer: caller gave up.
    '17': 'busy',
    '18': 'no-answer',   # No User Responding
    '19': 'no-answer',   # No Answer
    '21': 'busy',        # Call Rejected
    '26': 'canceled',    # Answered elsewhere (call pickup / queue)
    '127': 'canceled',   # PJSIP reports a caller's CANCEL (487) as Interworking.
}


def _event_time(event):
    """AMI EventTime → naive UTC datetime (Odoo convention).

    EventTime is an ISO-ish local string on Asterisk ≥ 12; the agent
    replaces it with a float epoch timestamp. Asterisk < 16 builds may
    omit it entirely — fall back to now.
    """
    value = event.get('EventTime')
    if type(value) in (int, float):
        try:
            return datetime.fromtimestamp(value, tz=timezone.utc).replace(tzinfo=None)
        except (OverflowError, OSError, ValueError):
            pass
    return fields.Datetime.now()


class Channel(models.Model):
    _inherit = 'connect.channel'

    asterisk_transferred_at = fields.Datetime(readonly=True, string='Transferred At')
    asterisk_after_transfer = fields.Boolean(readonly=True, copy=False)
    asterisk_interrupted = fields.Boolean(readonly=True, copy=False)
    asterisk_identity_pending = fields.Boolean(readonly=True, copy=False)
    asterisk_route = fields.Char(readonly=True, string='PBX Route')
    asterisk_queue_result = fields.Char(readonly=True, string='Queue Result')
    asterisk_queue_number = fields.Char(readonly=True, groups='connect.group_admin')
    asterisk_queue_revision = fields.Many2one('connect.asterisk.revision', readonly=True,
                                               groups='connect.group_admin', ondelete='set null')
    asterisk_monitor_ok = fields.Boolean(readonly=True, groups='connect.group_admin')
    asterisk_review_at = fields.Datetime(readonly=True, groups='connect.group_admin')
    asterisk_rating = fields.Integer(string='Caller rating', readonly=True, groups='connect.group_admin',
                                     group_operator='avg')
    asterisk_operator = fields.Many2one(related='call.answered_user', store=True, string='Operator',
                                        groups='connect.group_admin')
    asterisk_queue_at = fields.Datetime(readonly=True, string='Entered Queue')
    asterisk_wait = fields.Integer(readonly=True, string='Queue Wait (s)')
    asterisk_channel = fields.Char(
        string='Asterisk Channel', readonly=True,
        help='Asterisk channel name, e.g. PJSIP/101-0000af.')
    asterisk_answered = fields.Datetime(
        string='Answered At', readonly=True)
    asterisk_recording_file = fields.Char(
        string='Recording File', readonly=True,
        help='MixMonitor file path reported by the VarSet AMI event.')

    @api.model
    def _asterisk_get(self, sid):
        if not sid:
            return self.sudo().browse()
        return self.sudo().search([('sid', '=', sid)], limit=1,
                                  order='id asc')

    def _answering_user(self):
        if self.asterisk_channel and self.env['connect.settings'].sudo().get_param('asterisk_managed'):
            return self.called_user
        return super()._answering_user()

    def _ready_for_registration(self):
        return super()._ready_for_registration() and not self.asterisk_identity_pending

    def _asterisk_resolve_identity(self, caller):
        """Only the final carrier identity may select partner and business records."""
        self.ensure_one()
        partner = self.with_context(asterisk_event=True)._find_partner(
            False, False, caller, self.called, 'inbound')
        self.write({'caller': caller, 'partner': partner.id, 'asterisk_identity_pending': False})
        if self.call:
            self.call.write({'caller': self.caller_number, 'partner': partner.id})
            self.call.sudo()._match_call_records()

    def _asterisk_update_params(self, status, duration=None):
        """Build process_channel_event params that update the status of an
        existing channel while preserving every other field (the core
        update path overwrites all keys it knows about)."""
        self.ensure_one()
        return {
            'sid': self.sid,
            'caller': self.caller,
            'called': self.called,
            'to': self.to,
            'technical_direction': self.technical_direction,
            'status': status,
            'duration': self.duration if duration is None else duration,
            'call_type': self.call_type or 'phone',
            'parent_sid': self.parent_sid,
        }

    def _asterisk_multiple_bridges(self):
        """A missing Up can still leave a completed leg in the history."""
        self.ensure_one()
        legs = self.call.channels
        return (any(leg.asterisk_after_transfer or leg.asterisk_transferred_at or leg.asterisk_interrupted
                    for leg in legs)
                or sum(1 for leg in legs if leg.parent_channel == self
                       and (leg.asterisk_answered or leg.status == 'completed')) > 1)

    def _asterisk_recording_owner(self):
        self.ensure_one()
        if not self.env['connect.settings'].sudo().get_param('asterisk_managed'):
            return self.env['res.users']
        if self.parent_sid or self.parent_channel:
            return self.called_user if self.asterisk_answered or self.status == 'completed' else self.env['res.users']
        if self._asterisk_multiple_bridges():
            # A later answer cannot own audio from the original bridge.
            return self.env['res.users']
        return self.call.answered_user

    def _asterisk_relink_orphans(self):
        """Link channels and recordings that arrived before this channel.

        Mirrors the FreeSWITCH provider: a secondary leg or a recording
        upload can reach Odoo before its parent channel exists.
        """
        self.ensure_one()
        orphan_channels = self.sudo().search([
            ('parent_sid', '=', self.sid),
            ('parent_channel', '=', False),
            ('id', '!=', self.id),
        ])
        for orphan in orphan_channels:
            orphan.parent_channel = self
            if orphan.call and self.call and orphan.call != self.call:
                old_call = orphan.call
                orphan.call = self.call
                self.env['connect.recording'].sudo().search([
                    ('channel', '=', orphan.id),
                    ('call', '=', old_call.id),
                ]).write({'call': self.call.id})
                # Use a fresh DB count instead of `old_call.channels`
                # because the One2many cache is not invalidated by the
                # inverse-side write above and still reports the moved
                # channel as belonging to old_call.
                remaining = self.sudo().search_count(
                    [('call', '=', old_call.id)])
                if not remaining:
                    old_call.unlink()
            debug(self, 'Linked orphan channel %s to parent %s' % (
                orphan.id, self.id))
        self._asterisk_relink_media()

    def _asterisk_recording_values(self):
        self.ensure_one()
        managed = self.env['connect.settings'].sudo().get_param('asterisk_managed')
        pending = (self.status not in CALL_END_STATUSES
                   or (self.parent_sid and not self.parent_channel)
                   or any(leg.status not in CALL_END_STATUSES for leg in self.call.channels))
        scope = 'call'
        if (self.asterisk_interrupted or (not self.parent_sid and not self.parent_channel
                                         and any(leg.asterisk_interrupted for leg in self.call.channels))):
            scope = 'private'
        elif self.parent_sid or self.parent_channel:
            missing_earlier_answer = any(
                leg.id < self.id and leg.parent_channel == self.parent_channel
                and leg.status == 'completed' and not leg.asterisk_answered for leg in self.call.channels)
            scope = ('answerer' if self.asterisk_after_transfer or not self.asterisk_answered
                     or missing_earlier_answer else 'leg')
        elif self._asterisk_multiple_bridges():
            scope = 'leg'
        return {
            'channel': self.id,
            'call': self.call.id,
            'partner': self.partner.id,
            'duration': self.duration,
            'caller_number': self.caller_number,
            'called_number': self.called_number,
            'called_user': self._asterisk_recording_owner().id,
            'asterisk_link_pending': bool(pending and managed),
            'asterisk_scope': scope if managed else False,
        }

    def _asterisk_relink_media(self):
        self.ensure_one()
        managed = self.env['connect.settings'].sudo().get_param('asterisk_managed')
        # An upload can precede the Hangup event and store a zero duration.
        finalize = self.status in CALL_END_STATUSES
        recordings = self.env['connect.recording'].sudo().search([
            ('call_sid', '=', self.sid),
            ('source', '=', 'asterisk'),
            ('channel', 'in', [False, self.id] if finalize else [False]),
        ])
        if managed:
            self.env['connect.asterisk.voicemail'].sudo().search([
                ('call_id', '=', False), ('filename', '=like', '%-' + self.sid + '.wav'),
            ]).filtered(lambda m: m.filename.partition('-')[2] == self.sid + '.wav').write({
                'call_id': self.call.id,
            })
        if recordings:
            recordings.write(self._asterisk_recording_values())
            logger.info('Linked %d recording(s) to channel %s', len(recordings), self.sid)

    @api.model
    def _asterisk_reconcile_media(self, limit=200):
        """Repair uploads committed concurrently with their AMI transaction."""
        self.env['connect.recording'].flush_model(['source', 'call_sid', 'asterisk_link_pending'])
        self.env['connect.asterisk.voicemail'].flush_model(['filename', 'call_id'])
        self.flush_model(['sid', 'call', 'asterisk_channel', 'status', 'parent_channel', 'parent_sid'])
        # Limit only rows that can be resolved. Missing events for one SID
        # must not starve other files. A SID may itself contain hyphens.
        self.env.cr.execute("""
            WITH pending AS (
                SELECT call_sid AS sid FROM connect_recording
                 WHERE source = 'asterisk' AND asterisk_link_pending
                UNION
                SELECT substring(filename from '^[0-9]+-(.+)[.]wav$')
                  FROM connect_asterisk_voicemail WHERE call_id IS NULL
            )
            SELECT min(c.id) FROM connect_channel c JOIN pending p ON c.sid = p.sid
             WHERE c.call IS NOT NULL AND c.asterisk_channel IS NOT NULL
               AND c.status = ANY(%s)
               AND (c.parent_sid IS NULL OR c.parent_channel IS NOT NULL)
               AND NOT EXISTS (
                    SELECT 1 FROM connect_channel leg
                     WHERE leg.call = c.call AND (leg.status IS NULL OR NOT leg.status = ANY(%s)))
             GROUP BY c.sid ORDER BY min(c.id) LIMIT %s
        """, (CALL_END_STATUSES, CALL_END_STATUSES, limit))
        for channel in self.sudo().browse([row[0] for row in self.env.cr.fetchall()]):
            channel._asterisk_relink_media()

    def _find_partner(self, caller_pbx_user, called_pbx_user, caller, called, direction):
        if self.env.context.get('asterisk_event'):
            # Asterisk also emits short feature codes. They are not searchable phone numbers.
            minimum = getattr(self.env['res.partner'], '_phone_search_min_length', 3) or 3
            if len(caller or '') < minimum:
                caller = False
            if len(called or '') < minimum:
                called = False
        return super()._find_partner(caller_pbx_user, called_pbx_user, caller, called, direction)

    @api.model
    def _on_ami_new_channel(self, event):
        """AMI Newchannel: create (or refresh) the channel and its call."""
        channel_name = event.get('Channel') or ''
        sid = event.get('Uniqueid')
        if not sid:
            return False
        linkedid = event.get('Linkedid')
        local = channel_name.startswith('Local/')
        if local and not (channel_name.endswith(';2') and linkedid == sid
                          and self.env['connect.settings'].sudo().get_param('asterisk_managed')):
            return False
        settings = self.env['connect.settings'].sudo()
        if (linkedid == sid and (event.get('Exten') or '').startswith(('*', '#'))
                and settings.get_param('asterisk_managed')
                and event['Exten'] == settings._active_pbx_features(event.get('PBXRevision'))['pickup']):
            # Pickup supplies the original root after the picking phone answers.
            return False
        existing = self._asterisk_get(sid)
        if existing and (existing.status in CALL_END_STATUSES
                         or existing.status == 'in-progress'):
            return existing.id
        phones = self.env['connect.asterisk.endpoint'].sudo()
        plan = phones._applied_phone_plan(event_time=event.get('EventTime'), revision=event.get('PBXRevision'))
        if existing and existing.technical_direction == 'outbound-api':
            # Click-to-call leg pre-created by originate_call(): keep its
            # direction and numbers, just record progress and the channel.
            precreated = existing.status == 'queued'
            params = existing._asterisk_update_params('ringing')
            channel = self.process_channel_event(params)
            channel.sudo().asterisk_channel = channel_name
            if precreated and plan is not None and not channel.called_pbx_user:
                target = phones._managed_destination(plan, channel.called)
                if target:
                    owner = self.env['connect.user'].sudo().browse(target)
                    channel.sudo().write({'called_pbx_user': owner.id, 'called_user': owner.user.id})
            self.env['connect.call'].process_call_event(channel)
            return channel.id

        endpoint = phones.get_endpoint_by_channel(channel_name)._owned_phones(plan, at=_event_time(event))
        connect_user = endpoint.connect_user_id if endpoint else None
        params = {
            'sid': sid,
            'caller': event.get('CallerIDNum') or '',
            'called': event.get('Exten') or '',
            'to': event.get('Exten') or '',
            'resolve_pbx_users': plan is None,
            'status': 'ringing',
            'call_type': 'phone',
        }
        if params['caller'] == '<unknown>':
            params['caller'] = ''
        if params['called'] in ('s', '<unknown>'):
            params['called'] = ''
        if local:
            # The managed agent already collapsed the Local pair. The
            # dialplan chooses the outbound caller ID after Newchannel.
            params['technical_direction'] = 'outbound-api'
        elif linkedid and linkedid != sid:
            # Secondary leg: a phone being dialed by the primary leg.
            params['technical_direction'] = 'outbound-dial'
            params['parent_sid'] = linkedid
            if not connect_user:
                parent = self._asterisk_get(linkedid)
                if parent and (not params['called'] or (parent.asterisk_channel or '').startswith('Local/')):
                    params['called'] = parent.called or params['called']
            if connect_user:
                params['called_pbx_user_id'] = connect_user.id
                params['called'] = ((plan or {}).get(endpoint.asterisk_sip_user, {}).get('number')
                                    or connect_user.asterisk_exten_number
                                    or endpoint.asterisk_sip_user
                                    or params['called'])
        else:
            # Primary leg: an inbound call or an extension dialing out.
            params['technical_direction'] = 'inbound'
            if connect_user:
                params['caller_pbx_user_id'] = connect_user.id
                if plan is not None:
                    params['called_pbx_user_id'] = phones._managed_destination(plan, params['called'])
        carrier = (params['technical_direction'] == 'inbound'
                   and channel_name.startswith('PJSIP/provider-')
                   and settings.get_param('asterisk_managed'))
        if carrier and existing:
            # A replay must not replace the identity already chosen by the dialplan.
            return existing.id
        metadata = {'asterisk_channel': channel_name}
        if carrier:
            # Raw carrier numbers may collide with any provider's extension.
            # Preserve them for unmatched hangups without doing a URI lookup.
            metadata.update(caller=params['caller'], called=params['called'], asterisk_identity_pending=True)
            params.update(caller=False, called=False, caller_pbx_user_id=False)
        channel = self.with_context(asterisk_event=True).process_channel_event(params)
        channel.sudo().write(metadata)
        # The durable agent can replay several days of calls in one transaction.
        stamp = event.get('EventTime')
        started = (_event_time(event) if type(stamp) in (int, float) and 0 < stamp <= time.time() + 60
                   else None)
        self.env['connect.call'].process_call_event(channel, started_at=started)
        channel._asterisk_relink_orphans()
        return channel.id

    @api.model
    def _on_ami_pickup(self, event):
        """Join the answering employee to the original caller's conversation."""
        parent_sid = event.get('TargetLinkedid')
        if (not parent_sid or not event.get('Uniqueid') or parent_sid == event['Uniqueid']
                or not self.env['connect.settings'].sudo().get_param('asterisk_managed')):
            return False
        parent = self._asterisk_get(parent_sid)
        if not parent:
            return False
        leg = dict(event, Linkedid=parent_sid, CallerIDNum=parent.caller,
                   Exten='', ChannelStateDesc='Up')
        if not self._on_ami_new_channel(leg):
            return False
        return self._on_ami_new_state(leg)

    @api.model
    def _on_ami_new_state(self, event):
        """AMI Newstate: only the 'Up' state is forwarded — answer."""
        if event.get('ChannelStateDesc') != 'Up':
            return False
        channel = self._asterisk_get(event.get('Uniqueid'))
        if not channel:
            if event.get('Exten') == self.env['connect.settings']._active_pbx_features()['pickup']:
                return False
            debug(self, 'Newstate: channel %s not found, discarding.'
                  % event.get('Uniqueid'), level='warning')
            return False
        if channel.status in CALL_END_STATUSES or channel.asterisk_answered:
            return channel.id
        params = channel._asterisk_update_params('in-progress')
        channel = self.process_channel_event(params)
        parent = channel.sudo().parent_channel
        after_transfer = (parent and self.env['connect.settings'].sudo().get_param('asterisk_managed')
                          and (parent.asterisk_transferred_at or parent.status in CALL_END_STATUSES
                               or any(sibling.parent_channel == parent and sibling != channel
                                      and (sibling.asterisk_answered or sibling.status == 'completed')
                                      for sibling in parent.call.channels)))
        channel.sudo().write({'asterisk_answered': _event_time(event),
                              'asterisk_after_transfer': bool(after_transfer)})
        self.env['connect.call'].process_call_event(channel)
        return channel.id

    @api.model
    def _on_ami_new_callerid(self, event):
        """Capture the caller ID selected by the managed outbound route."""
        name = event.get('Channel') or ''
        number = event.get('CallerIDNum')
        if (not name.startswith('Local/') or not name.endswith(';2')
                or not number or number == '<unknown>'
                or not self.env['connect.settings'].sudo().get_param('asterisk_managed')):
            return False
        channel = self._asterisk_get(event.get('Uniqueid'))
        if (not channel or channel.asterisk_channel != name
                or channel.status in CALL_END_STATUSES or channel.caller == number):
            return False
        channel.caller = number
        channel.call.caller = channel.caller_number
        return channel.id

    @api.model
    def _on_ami_new_connected_line(self, event):
        """AMI NewConnectedLine: refine missing/placeholder numbers."""
        channel = self._asterisk_get(event.get('Uniqueid'))
        if not channel or channel.status in CALL_END_STATUSES:
            return False
        connected = event.get('ConnectedLineNum') or ''
        if not connected or connected == '<unknown>':
            return False
        data = {}
        # The connected line is always the other party: the caller of a dialed
        # leg, or the destination of a leg that started the call.
        field = 'caller' if channel.technical_direction == 'outbound-dial' else 'called'
        if channel[field] in (False, '', 's'):
            data[field] = connected
        if not data:
            return False
        channel.sudo().write(data)
        if field == 'called' and channel.call and not channel.parent_channel and not channel.call.called:
            channel.call.called = channel.called_number
        self.env['connect.call'].process_call_event(channel)
        return channel.id

    @api.model
    def _on_ami_hangup(self, event):
        """AMI Hangup: final status, duration, call aggregation."""
        channel = self._asterisk_get(event.get('Uniqueid'))
        if not channel:
            logger.warning('Hangup: channel %s not found.',
                           event.get('Uniqueid'))
            return False
        if channel.status in CALL_END_STATUSES:
            # Replay or reconciler duplicate — already final.
            return channel.id
        if channel.asterisk_identity_pending:
            channel._asterisk_resolve_identity(channel.caller)
        answered = bool(channel.asterisk_answered) or \
            event.get('ChannelStateDesc') == 'Up'
        if answered and channel.asterisk_answered:
            duration = int((
                _event_time(event) - channel.asterisk_answered
            ).total_seconds())
            duration = max(duration, 0)
        else:
            duration = 0
        if ((event.get('PBXInterrupted') is True or event.get('Cause-txt') == 'agent-reconciled')
                and self.env['connect.settings'].sudo().get_param('asterisk_managed')):
            channel.sudo().asterisk_interrupted = True
        if not channel.parent_channel and channel.asterisk_interrupted:
            # The original caller may have already left before the latest
            # answer reached AMI. Never infer their presence across this gap.
            channel.call.sudo().channels.filtered(
                lambda ch: ch.parent_channel == channel).write({'asterisk_after_transfer': True})
        if (not channel.parent_channel and answered
                and self.env['connect.settings'].sudo().get_param('asterisk_managed')
                and len(channel.call.channels.filtered(
                    lambda ch: ch.parent_channel == channel and ch.status == 'in-progress')) >= 2):
            # The transferor left. The two other parties are still connected.
            if not channel.asterisk_transferred_at:
                channel.asterisk_transferred_at = _event_time(event)
            return channel.id
        unanswered_route = False
        click = (channel.technical_direction == 'outbound-api'
                 and (channel.asterisk_channel or '').startswith('PJSIP/')
                 and self.env['connect.settings'].sudo().get_param('asterisk_managed'))
        route = channel.asterisk_route or ''
        if (route or click) and not channel.parent_channel:
            # Answer() at an IVR or a queue is not an employee answer.
            legs = channel.call.channels.filtered(
                lambda leg: leg.parent_channel == channel and leg.asterisk_answered)
            # A caller transferred into a queue has already spoken to an employee.
            queue_legs = legs.filtered(
                lambda leg: not channel.asterisk_queue_at or leg.asterisk_answered >= channel.asterisk_queue_at)
            if channel.asterisk_queue_at:
                stop = min(queue_legs.mapped('asterisk_answered')) if queue_legs else _event_time(event)
                channel.asterisk_wait = max(0, int((stop - channel.asterisk_queue_at).total_seconds()))
            last_step = route.split(' → ')[-1]
            if not legs and not last_step.startswith('conference-') and (
                    click or any(x in route for x in ('queue-', 'ivr-', 'mailbox-', 'greeting-', 'application-'))):
                # The first click-to-call answer is the employee picking up the phone.
                unanswered_route = True
                if channel.asterisk_queue_at and not channel.asterisk_queue_result:
                    channel.asterisk_queue_result = 'ABANDON'
                answered = False
                duration = 0
            elif legs:
                if channel.asterisk_queue_at and not channel.asterisk_queue_result:
                    channel.asterisk_queue_result = 'ANSWERED' if queue_legs else 'ABANDON'
                finished = channel.sudo().asterisk_review_at or _event_time(event)
                duration = max(0, int((finished - min(legs.mapped('asterisk_answered'))).total_seconds()))
        if answered:
            status = 'completed'
        elif click and unanswered_route and not route:
            status = ('failed' if channel.asterisk_answered and str(event.get('Cause')) == '21'
                      else UNANSWERED_CAUSE_MAP.get(str(event.get('Cause')), 'failed'))
        elif unanswered_route:
            status = ('no-answer' if any(step in route for step in ('mailbox-', 'greeting-', 'application-'))
                      or channel.asterisk_queue_result in (
                          'TIMEOUT', 'ESCALATED', 'FULL', 'JOINEMPTY', 'LEAVEEMPTY', 'JOINUNAVAIL', 'LEAVEUNAVAIL')
                      else 'canceled')
        else:
            status = UNANSWERED_CAUSE_MAP.get(
                str(event.get('Cause', '')), 'failed')
        params = channel._asterisk_update_params(status, duration=duration)
        channel = self.process_channel_event(params)
        ended = channel
        parent = channel.sudo().parent_channel
        if (parent and parent.asterisk_transferred_at and parent.status not in CALL_END_STATUSES
                and not parent.call.channels.filtered(
                    lambda ch: ch.parent_channel == parent and ch.status not in CALL_END_STATUSES)):
            # Finalize the duration anchor before the core registers the last leg.
            answers = parent.call.channels.filtered(
                lambda ch: ch.parent_channel == parent and ch.asterisk_answered)
            start = min(answers.mapped('asterisk_answered')) if answers else parent.asterisk_transferred_at
            elapsed = max(0, int((_event_time(event) - start).total_seconds()))
            ended |= self.process_channel_event(parent._asterisk_update_params('completed', elapsed))
        self.env['connect.call'].process_call_event(channel)
        channel._asterisk_relink_orphans()
        if (self.env['connect.settings'].sudo().get_param('asterisk_managed')
                and all(leg.status in CALL_END_STATUSES for leg in channel.call.sudo().channels)):
            # Resolve all early uploads only after every participant is known.
            pending = self.env['connect.recording'].sudo().search([
                ('call', '=', channel.call.id), ('source', '=', 'asterisk'), ('asterisk_link_pending', '=', True),
            ])
            for leg in pending.channel:
                leg._asterisk_relink_media()
        for leg in ended.sudo():
            if leg.asterisk_queue_number and leg.asterisk_queue_revision:
                self.env['connect.asterisk.callback'].sudo()._finish(leg, at=_event_time(event))
        return channel.id

    @api.model
    def _on_ami_originate_response_failure(self, event):
        """AMI OriginateResponse with Response=Failure: click-to-call
        could not reach the user's phone."""
        if event.get('Response') != 'Failure':
            return False
        channel = self._asterisk_get(event.get('Uniqueid'))
        if not channel:
            debug(self, 'OriginateResponse: channel %s not found.'
                  % event.get('Uniqueid'))
            return False
        if channel.status in CALL_END_STATUSES:
            # Hangup already processed this leg.
            return channel.id
        reason = str(event.get('Reason', ''))
        if reason == '0':
            reason = 'Calling user SIP phone is not registered ' \
                     'or call declined.'
        params = channel._asterisk_update_params('failed')
        channel = self.process_channel_event(params)
        self.env['connect.call'].process_call_event(channel, error_data={
            'error_code': str(event.get('Reason', '')),
            'error_message': reason,
        })
        if channel.create_uid:
            self.env['connect.settings'].connect_notify(
                'Call to {} failed: {}'.format(channel.called or '', reason),
                notify_uid=channel.create_uid.id, warning=True)
        return channel.id

    @api.model
    def _on_ami_var_set(self, event):
        """Track routing and the recording path for this channel."""
        variable = event.get('Variable')
        if variable in ('PBX_MONITOR_OK', 'PBX_REVIEWING', 'PBX_RATING'):
            if not self.env['connect.settings'].sudo().get_param('asterisk_managed'):
                return False
            channel = self._asterisk_get(event.get('Uniqueid'))
            if (channel and variable == 'PBX_MONITOR_OK' and channel.parent_channel
                    and (channel.asterisk_channel or '').startswith('PJSIP/provider-')):
                channel = channel.parent_channel
            if not channel or channel.parent_channel or channel.status in CALL_END_STATUSES:
                return False
            value = event.get('Value')
            if variable == 'PBX_MONITOR_OK':
                channel.asterisk_monitor_ok = value == '1'
            elif (channel.asterisk_channel or '').startswith('PJSIP/provider-'):
                if variable == 'PBX_REVIEWING' and value == '1' and not channel.asterisk_review_at:
                    channel.asterisk_review_at = _event_time(event)
                if (variable == 'PBX_RATING' and value in ('1', '2', '3', '4', '5')
                        and channel.asterisk_review_at and not channel.asterisk_rating):
                    channel.asterisk_rating = int(value)
            return channel.id
        if (event.get('Variable') == 'PBX_QUEUE_INFO'
                and self.env['connect.settings'].sudo().get_param('asterisk_managed')):
            match = re.fullmatch(r'([1-9][0-9]{0,9})-([0-9]{1,15})', event.get('Value') or '')
            channel = self._asterisk_get(event.get('Uniqueid'))
            if not match or not channel or channel.status in CALL_END_STATUSES:
                return False
            revision = self.env['connect.asterisk.revision'].sudo().browse(int(match[1])).exists()
            if not revision or match[2] not in (revision.queue_plan or {}):
                return False
            channel.sudo().write({'asterisk_queue_number': match[2], 'asterisk_queue_revision': revision.id})
            return channel.id
        if (event.get('Variable') in ('PBX_DID', 'PBX_CALLER', 'PBX_PROVIDER')
                and self.env['connect.settings'].sudo().get_param('asterisk_managed')):
            number = event.get('Value') or ''
            channel = self._asterisk_get(event.get('Uniqueid'))
            if (not channel or channel.status in CALL_END_STATUSES or channel.parent_sid
                    or channel.technical_direction != 'inbound'
                    or not (channel.asterisk_channel or '').startswith('PJSIP/provider-')):
                return False
            if event['Variable'] == 'PBX_PROVIDER':
                if channel.asterisk_identity_pending and re.fullmatch(r'provider-[0-9]+', number):
                    channel._asterisk_resolve_identity(channel.caller)
                return channel.id
            if not re.fullmatch(r'[+]?[0-9]{1,20}', number):
                return False
            if event['Variable'] == 'PBX_DID':
                channel.write({'called': number, 'to': number})
                if channel.call:
                    channel.call.called = channel.called_number
            elif channel.asterisk_identity_pending:
                channel._asterisk_resolve_identity(number)
            return channel.id
        if (event.get('Variable') in ('PBX_DEST', 'PBX_QUEUE_RESULT')
                and self.env['connect.settings'].sudo().get_param('asterisk_managed')):
            channel = self._asterisk_get(event.get('Uniqueid'))
            if not channel or channel.status in CALL_END_STATUSES:
                return False
            value = (event.get('Value') or '')[:60]
            if event['Variable'] == 'PBX_QUEUE_RESULT':
                channel.asterisk_queue_result = 'ANSWERED' if value == 'CONTINUE' else value
            else:
                steps = (channel.asterisk_route or '').split(' → ') if channel.asterisk_route else []
                # A menu or application may never dial a second phone. Use
                # the first actual destination, even during offline replay.
                if (not steps and not channel.parent_sid and channel.caller_pbx_user
                        and channel.call.direction == 'outgoing'
                        and (channel.asterisk_channel or '').startswith('PJSIP/')
                        and not channel.asterisk_channel.startswith('PJSIP/provider-')):
                    kind, _, number = value.partition('-')
                    if (kind in ('user', 'queue', 'ivr', 'mailbox', 'conference', 'application')
                            and number == channel.called and re.fullmatch(r'[0-9]{1,15}', number)):
                        channel.call.direction = 'internal'
                if value not in steps:
                    channel.asterisk_route = ' → '.join(steps + [value])
                if value.startswith('queue-'):
                    # The outcome of an earlier queue does not describe this one.
                    channel.asterisk_queue_result = False
                    entered, previous = _event_time(event), channel.asterisk_queue_at
                    # An overflow continues the same wait. A transfer by the employee
                    # who answered the earlier queue starts a new one.
                    if not previous or channel.call.channels.filtered(
                            lambda leg: leg.parent_channel == channel and leg.asterisk_answered
                            and previous <= leg.asterisk_answered < entered):
                        channel.asterisk_queue_at = entered
            return channel.id
        if event.get('Variable') != 'MIXMONITOR_FILENAME':
            return False
        channel = self._asterisk_get(event.get('Uniqueid'))
        if not channel:
            logger.warning('VarSet: channel %s not found to set recording.',
                           event.get('Uniqueid'))
            return False
        channel.sudo().asterisk_recording_file = event.get('Value')
        return channel.id
