"""Oduist PBX wire format v1 and deterministic local Asterisk generators."""
import re
import shutil
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from .audio import audio
from .features import Features
from .sip import endpoint, inbound_routes, proxy, source, uri

Host = Annotated[str, Field(pattern=r'^[A-Za-z0-9][A-Za-z0-9.-]{0,251}$')]
Prefix = Annotated[str, Field(pattern=r'^[+]?[0-9]{0,20}$')]
Strip = Annotated[int, Field(ge=0, le=20)]
Number = Annotated[str, Field(pattern=r'^[0-9]{1,15}$')]
Login = Annotated[str, Field(pattern=r'^[a-zA-Z0-9][a-zA-Z0-9_.-]{0,62}$')]
Secret = Annotated[str, Field(pattern=r'^[A-Za-z0-9._!@%+=/-]{4,128}$')]
Id = Annotated[int, Field(gt=0)]
Seconds = Annotated[int, Field(ge=1, le=3600)]
ROOT = '/var/lib/connect-asterisk/current'


class Spec(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True, hide_input_in_errors=True)


class Options(Spec):
    proxy: Host | None = None
    proxy_port: Annotated[int, Field(ge=0, le=65535)] = 0
    codecs: list[Literal['ulaw', 'alaw', 'g722', 'gsm', 'opus']] = ['ulaw', 'alaw']
    dtmf: Literal['rfc4733', 'auto', 'auto_info', 'info', 'inband'] = 'rfc4733'
    media: Literal['no', 'sdes'] = 'no'
    qualify: Annotated[int, Field(ge=0, le=3600)] = 30
    rport: bool = True
    symmetric: bool = True
    rewrite: bool = True

    def validate_for(self, transport):
        if not self.codecs or len(set(self.codecs)) != len(self.codecs):
            raise ValueError('Invalid codec order')
        if self.media == 'sdes' and transport != 'tls':
            raise ValueError('SDES requires TLS')
        if self.proxy and transport == 'webrtc':
            raise ValueError('Use the WebRTC gateway')


class Peer(Spec):
    login: Login
    password: Secret
    transport: Literal['udp', 'tcp', 'tls', 'webrtc']
    options: Options = Field(default_factory=Options)


class Mobile(Spec):
    number: Annotated[str, Field(pattern=r'^\+[1-9][0-9]{6,14}$')]
    route: Annotated[int, Field(ge=0)]
    timeout: Seconds

    def resolve(self, rules):
        if self.route >= len(rules):
            raise ValueError('Missing mobile route')
        rule = rules[self.route]
        digits = self.number[1:]
        value = self.number if rule.match.startswith('+') else digits
        target = rule.prepend + value[rule.strip:]
        if (rule.direction != 'out' or not rule.caller or not value.startswith(rule.match)
                or (rule.length and rule.length != len(digits)) or rule.strip >= len(value)
                or not re.fullmatch(r'\+?[0-9]{1,20}', target)):
            raise ValueError('Invalid mobile route')
        return rule, target


Policy = Literal['inherit', 'always', 'never']


class Play(Spec):
    op: Literal['play']
    sound: Id


class Say(Spec):
    op: Literal['say']
    value: Annotated[str, Field(pattern=r'^[0-9]{1,20}$')]


class Pause(Spec):
    op: Literal['wait']
    seconds: Annotated[int, Field(ge=1, le=60)]


class Music(Spec):
    op: Literal['music']
    sound: Id
    seconds: Annotated[int, Field(ge=1, le=60)]


class CallerBranch(Spec):
    op: Literal['prefix']
    value: Annotated[str, Field(pattern=r'^[+]?[0-9]{1,20}$')]
    target: Number


class Transfer(Spec):
    op: Literal['goto']
    target: Number


class End(Spec):
    op: Literal['hangup']


Step = Annotated[Play | Say | Pause | Music | CallerBranch | Transfer | End, Field(discriminator='op')]


class Destination(Spec):
    number: Number
    kind: Literal['user', 'queue', 'ivr', 'mailbox', 'conference', 'application']
    steps: list[Step] = Field(default_factory=list, max_length=24)
    peers: list[Peer] = []
    members: list[Number] = []
    choices: dict[Number, Number] = {}
    attempts: Annotated[int, Field(ge=1, le=10)] = 2
    timeout: Seconds = 25
    ring: Seconds = 15
    strategy: Literal['ringall', 'linear', 'rrmemory', 'leastrecent', 'fewestcalls'] = 'ringall'
    sound: Id | None = None
    music: Id | None = None
    announce: Annotated[int, Field(ge=0, le=3600)] = 0
    wrap: Annotated[int, Field(ge=0, le=3600)] = 0
    ring_in_use: bool = False
    estimate: bool = False
    periodic: Id | None = None
    frequency: Annotated[int, Field(ge=0, le=3600)] = 0
    rounds: Annotated[int, Field(ge=0, le=50)] = 0
    escalation: Number | None = None
    callback: Number | None = None
    supervisor: bool = False
    coachable: bool = False
    recording: Policy = 'inherit'
    fallback: Number | None = None
    busy: Number | None = None
    unavailable: Number | None = None
    pin: Number | None = None
    owner: Id | None = None
    mobile: Mobile | None = None
    pickup_group: Annotated[int, Field(ge=0, le=63)] = 1


class Trunk(Spec):
    id: Id
    recording: Policy = 'inherit'
    host: Host
    source: Host | None = None
    ingress: Id | None = None
    transport: Literal['udp', 'tcp', 'tls'] = 'udp'
    options: Options = Field(default_factory=lambda: Options(qualify=60, rewrite=False))
    did_source: Literal['request', 'to', 'called', 'diversion', 'original', 'direct'] = 'request'
    caller_source: Literal['network', 'from', 'pai', 'rpid', 'direct'] = 'network'
    did_strip: Strip = 0
    caller_strip: Strip = 0
    did_prepend: Prefix = ''
    caller_prepend: Prefix = ''
    port: Annotated[int, Field(ge=1, le=65535)] = 5060
    login: Login | None = None
    password: Secret | None = None
    registration: bool = Field(False, alias='register')
    login_from: bool = False


class Announcement(Spec):
    route: Id
    sound: Id


class Route(Spec):
    direction: Literal['in', 'out']
    trunk: Id
    match: Annotated[str, Field(pattern=r'^\+?[0-9]{0,20}$')] = ''
    length: Annotated[int, Field(ge=0, le=20)] = 0
    strip: Annotated[int, Field(ge=0, le=20)] = 0
    prepend: Annotated[str, Field(pattern=r'^\+?[0-9]{0,20}$')] = ''
    caller: Annotated[str, Field(pattern=r'^\+?[0-9]{1,20}$')] | None = None
    target: Number | None = None
    closed: Number | None = None
    windows: list[list[Id]] = []
    backup: Id | None = None
    timeout: Seconds | None = None
    greeting: Id | None = None
    cascade: bool = False
    notice: Id | None = None
    survey: Id | None = None
    announcement: Announcement | None = None


class Snapshot(Spec):
    protocol: Literal[1]
    revision: Id
    record: bool = False
    record_default: bool = True
    features: Features = Field(default_factory=Features)
    music: Id | None = None
    destinations: list[Destination]
    routes: list[Route] = []
    trunks: list[Trunk] = []
    media: dict[str, str] = {}

    @property
    def selective(self):
        return self.record and (not self.record_default or any(
            item.recording != 'inherit' for item in self.destinations + self.trunks))

    @model_validator(mode='after')
    def check_links(self):
        plan = {d.number: d for d in self.destinations}
        if len(plan) != len(self.destinations) or any(int(n) in self.features.numbers for n in plan):
            raise ValueError('Duplicate or reserved extension')
        if self.music and str(self.music) not in self.media:
            raise ValueError('Missing default hold music')
        logins = set()
        for d in self.destinations:
            if d.kind == 'user' and not d.peers:
                raise ValueError('Missing phone')
            if (d.supervisor or d.coachable) and (d.kind != 'user' or not d.owner):
                raise ValueError('Supervision requires a named employee')
            if d.mobile:
                if d.kind != 'user':
                    raise ValueError('Mobile forwarding requires an employee')
                d.mobile.resolve(self.routes)
            if d.kind == 'mailbox' and not d.owner:
                raise ValueError('Missing mailbox owner')
            if d.kind == 'ivr' and not (d.sound and d.choices):
                raise ValueError('Incomplete IVR')
            if d.kind == 'queue' and not d.members:
                raise ValueError('Empty queue')
            if (d.kind == 'application') != bool(d.steps):
                raise ValueError('Only applications can contain steps')
            if d.steps:
                if any((d.fallback, d.busy, d.unavailable, d.choices, d.escalation)):
                    raise ValueError('Use explicit application branches')
                if any(isinstance(step, (Transfer, End)) != (i == len(d.steps) - 1)
                       for i, step in enumerate(d.steps)):
                    raise ValueError('An application must end in a transfer or hangup')
                if sum(step.seconds for step in d.steps if isinstance(step, (Music, Pause))) > 120:
                    raise ValueError('Application exceeds maximum wait time')
                if any(str(step.sound) not in self.media for step in d.steps if isinstance(step, (Play, Music))):
                    raise ValueError('Missing application sound')
            if (bool(d.periodic) != bool(d.frequency) or bool(d.rounds) != bool(d.escalation)
                    or (d.estimate and not d.announce) or (d.callback and d.callback not in d.members)):
                raise ValueError('Incomplete queue settings')
            if any(m not in plan or plan[m].kind != 'user' for m in d.members):
                raise ValueError('Invalid member')
            for peer in d.peers:
                if peer.login in logins or peer.login.startswith(('provider-', 'transport-')) or peer.login == 'global':
                    raise ValueError('Duplicate or reserved peer')
                peer.options.validate_for(peer.transport)
                logins.add(peer.login)
            for key in (d.music, d.sound, d.periodic):
                if key and str(key) not in self.media:
                    raise ValueError('Missing audio')
        visited = set()

        def walk(number, path):
            if not number or number in visited:
                return
            if number in path or number not in plan:
                raise ValueError('Cyclic or missing destination')
            d = plan[number]
            for ref in (d.fallback, d.busy, d.unavailable, d.escalation, *d.choices.values()):
                walk(ref, path | {number})
            for step in d.steps:
                if isinstance(step, (Transfer, CallerBranch)):
                    walk(step.target, path | {number})
            visited.add(number)

        for number in plan:
            walk(number, set())
        ids = {t.id for t in self.trunks}
        primary = {t.id for t in self.trunks if not t.ingress}
        if len(ids) != len(self.trunks) or len({source(t) for t in self.trunks if not t.ingress}) != len(primary):
            raise ValueError('Ambiguous trunk')
        owners = {t.id: t.ingress or t.id for t in self.trunks}
        incoming = {}
        for t in self.trunks:
            t.options.validate_for(t.transport)
            if t.ingress and t.ingress not in primary:
                raise ValueError('Invalid shared inbound source')
            if bool(t.login) != bool(t.password) or (t.registration and not t.login):
                raise ValueError('Invalid trunk credentials')
        approved = set()
        for index, r in enumerate(self.routes):
            if r.announcement:
                if (r.direction != 'out' or not re.fullmatch(r'\+[1-9][0-9]{6,14}', r.caller or '')
                        or not re.fullmatch(r'[+]?[1-9][0-9]{0,14}', r.match)
                        or not 7 <= r.length <= 15 or r.prepend or r.backup
                        or r.strip not in (0, int(r.match.startswith('+')))
                        or str(r.announcement.sound) not in self.media or r.announcement.route in approved):
                    raise ValueError('Unsafe announcement route')
                approved.add(r.announcement.route)
            if r.trunk not in ids or (r.backup and r.backup not in ids):
                raise ValueError('Unknown trunk')
            if r.direction == 'in' and (r.target not in plan or (r.closed and r.closed not in plan)):
                raise ValueError('Invalid incoming route')
            if r.direction == 'in' and incoming.setdefault((owners[r.trunk], r.match), r.trunk) != r.trunk:
                raise ValueError('Ambiguous shared DID')
            if r.greeting and str(r.greeting) not in self.media:
                raise ValueError('Missing inbound greeting')
            if (r.survey and r.direction != 'in') or any(
                    key and str(key) not in self.media for key in (r.notice, r.survey)):
                raise ValueError('Invalid notice or survey')
            if (r.timeout or r.cascade) and (r.direction != 'in' or plan[r.target].kind not in ('user', 'queue')):
                raise ValueError('An inbound attempt must ring a phone or queue')
            if r.cascade and not any(later.direction == 'in' and owners.get(later.trunk) == owners[r.trunk]
                                     and (not r.match or not later.match or r.match == later.match)
                                     for later in self.routes[index + 1:]):
                raise ValueError('Missing next inbound rule')
            if any(len(w) != 2 or w[1] <= w[0] for w in r.windows):
                raise ValueError('Invalid schedule')
        return self


def pjsip(s):
    lines = []
    for d in s.destinations:
        for p in d.peers:
            lines += [f'[{p.login}]', 'type=auth', 'auth_type=userpass',
                      f'username={p.login}', f'password={p.password}',
                      f'[{p.login}]', 'type=aor', 'max_contacts=1',
                      'remove_existing=yes', f'qualify_frequency={p.options.qualify}', *proxy(p),
                      f'[{p.login}]', 'type=endpoint', 'context=from-internal',
                      f'callerid={d.number} <{d.number}>', f'aors={p.login}', f'auth={p.login}',
                      *endpoint(p), 'set_var=FORWARD_CONTEXT=pbx',
                      f'call_group={d.pickup_group}', f'pickup_group={d.pickup_group}', 'allow_subscribe=yes',
                      'subscribe_context=from-internal', 'set_var=TRANSFER_CONTEXT=from-internal']
            if s.selective:
                lines.append(f'set_var=PBX_DEVICE_RECORD={d.recording}')
    for t in s.trunks:
        name = f'provider-{t.id}'
        server = f'{t.host}:{t.port}'
        lines += [f'[{name}]', 'type=aor', 'contact=' + uri(server, t.transport),
                  f'qualify_frequency={t.options.qualify}', *proxy(t),
                  f'[{name}]', 'type=endpoint', f'context=in-{t.ingress or t.id}', f'aors={name}', 'identify_by=ip',
                  *endpoint(t), 'allow_transfer=no', 'redirect_method=user']
        if s.selective:
            lines.append(f'set_var=PBX_DEVICE_RECORD={t.recording}')
        if t.login:
            if t.login_from:
                lines += [f'from_user={t.login}', 'send_pai=yes']
            lines += [f'outbound_auth={name}', f'[{name}]', 'type=auth',
                      'auth_type=userpass', f'username={t.login}', f'password={t.password}']
        if not t.ingress:
            lines += [f'[{name}]', 'type=identify', f'endpoint={name}', f'match={source(t)}']
        if t.registration:
            lines += [f'[{name}]', 'type=registration', f'outbound_auth={name}',
                      'transport=transport-' + t.transport, *proxy(t),
                      'server_uri=' + uri(server, t.transport), f'client_uri=sip:{t.login}@{server}',
                      f'contact_user={t.login}', 'retry_interval=60']
    return lines


def jump(number):
    return f'Goto(pbx,{number},1)' if number else 'Hangup()'


def queue_call(d, limit, once=False, selective=False):
    flags = 't' if d.music or d.announce or d.periodic else 'tr'
    if once:
        flags += 'n'
    gosub = ',,pbx-record' if selective else ''
    return f'Queue(q{d.number},{flags}b(pbx-trace^s^1)' + '${PBX_QUEUE_RETURN},,,' + str(limit) + gosub + ')'


def queue_rounds(d, selective):
    # One Asterisk ringing round per pass. The original total deadline still wins.
    return [f'[rounds-{d.number}]', 'exten => s,1,Set(PBX_END=$[${EPOCH}+${ARG1}])',
            'same => n,Set(PBX_ROUNDS=0)', 'same => n(next),Set(PBX_LEFT=$[${PBX_END}-${EPOCH}])',
            'same => n,GotoIf($[${PBX_LEFT}<=0]?done)',
            'same => n,' + queue_call(d, '${PBX_LEFT}', once=True, selective=selective),
            'same => n,GotoIf($["${QUEUESTATUS}"!="TIMEOUT"]?done)',
            'same => n,Set(PBX_ROUNDS=$[${PBX_ROUNDS}+1])',
            'same => n,GotoIf($[${PBX_ROUNDS}<' + str(d.rounds) + ']?retry)',
            'same => n,Set(QUEUESTATUS=ESCALATED)', 'same => n,Goto(done)',
            'same => n(retry),Wait(0.5)', 'same => n,Goto(next)', 'same => n(done),Return()']


def attempt(d, users, timeout, snapshot, cascade=False):
    n = d.number
    body = [f'Set(PBX_DEST={d.kind}-{n})']
    if d.kind == 'user':
        hook = 'U(pbx-record)' if snapshot.selective else ''
        body += [f'Dial({users[n]},{timeout},tb(pbx-trace^s^1){hook}' + '${PBX_TRANSFER}${PBX_DIAL_RETURN})',
                 'ExecIf($["${DIALSTATUS}"="ANSWER" & "${PBX_REVIEW}"!=""]?Gosub(pbx-review,s,1))']
    else:
        action = (f'Gosub(rounds-{n},s,1({timeout}))'
                  if d.rounds and not cascade else queue_call(d, timeout, selective=snapshot.selective))
        body += [f'Set(PBX_QUEUE_INFO={snapshot.revision}-{n})', 'Answer()', f'Set(PBX_QUEUE={n})', action,
                 'Set(PBX_QUEUE_RESULT=${QUEUESTATUS})',
                 'ExecIf($["${QUEUESTATUS}"="CONTINUE" & "${ABANDONED}"!="TRUE"'
                 ' & "${PBX_REVIEW}"!=""]?Gosub(pbx-review,s,1))']
    return body


def mobile_attempt(d, snapshot):
    rule, target = d.mobile.resolve(snapshot.routes)

    def dial(trunk):
        hook = f'U(pbx-record^{d.recording})' if snapshot.selective else ''
        return f'Dial(PJSIP/{target}@provider-{trunk},{d.mobile.timeout},ib(pbx-trace^s^1){hook})'

    body = [
        'GotoIf($["${DIALSTATUS}"="ANSWER" | "${DIALSTATUS}"="CANCEL"]?done)',
        'Set(PBX_DESK_STATUS=${DIALSTATUS})',
        'Set(PBX_ORIGINAL_NUMBER=${CALLERID(num)})', 'Set(PBX_ORIGINAL_NAME=${CALLERID(name)})',
        f'Set(PBX_DEST=mobile-{d.number})',
        'Set(CALLERID(name)=)', f'Set(CALLERID(num)={rule.caller})', dial(rule.trunk)]
    if rule.backup:
        body += ['ExecIf($["${DIALSTATUS}"="CHANUNAVAIL" | "${DIALSTATUS}"="CONGESTION"]?'
                 + dial(rule.backup) + ')']
    return body + [
        'GotoIf($["${DIALSTATUS}"="ANSWER"]?done)',
        'Set(CALLERID(num)=${PBX_ORIGINAL_NUMBER})', 'Set(CALLERID(name)=${PBX_ORIGINAL_NAME})',
        'Set(DIALSTATUS=${PBX_DESK_STATUS})']


def application(steps):
    body = []
    answer = True
    for step in steps:
        if isinstance(step, CallerBranch):
            # Compare a literal prefix only after removing non-numeric caller ID data.
            body += ['Set(PBX_APP_CID=${FILTER(0-9+,${CALLERID(num)})})',
                     'GotoIf($[${LEN(${CALLERID(num)})}=${LEN(${PBX_APP_CID})} & '
                     '"x${PBX_APP_CID:0:' + str(len(step.value)) + '}"="x' + step.value
                     + '"]?pbx,' + step.target + ',1)']
            continue
        if isinstance(step, Transfer):
            body.append(jump(step.target))
            continue
        if isinstance(step, End):
            body.append('Hangup()')
            continue
        if answer:
            body.append('Answer()')
            answer = False
        if isinstance(step, Play):
            body += [f'Playback({ROOT}/sound-{step.sound})', 'GotoIf($["${PLAYBACKSTATUS}"!="SUCCESS"]?done)']
        elif isinstance(step, Say):
            body.append(f'SayDigits({step.value})')
        elif isinstance(step, Music):
            body.append(f'MusicOnHold(app-{step.sound},{step.seconds})')
        elif isinstance(step, Pause):
            body.append(f'Wait({step.seconds})')
    return body


def destination(d, users, snapshot):
    n = d.number
    if d.kind in ('user', 'queue'):
        limit = '${IF($["${PBX_LIMIT}"=""]?' + str(d.timeout) + ':${PBX_LIMIT})}'
        body = attempt(d, users, limit, snapshot) + ['Set(PBX_LIMIT=)']
    else:
        body = [f'Set(PBX_DEST={d.kind}-{n})']
    if d.kind == 'user':
        if d.mobile:
            body += mobile_attempt(d, snapshot)
        for status, target in [('BUSY', d.busy), ('CHANUNAVAIL', d.unavailable)]:
            if target:
                body.append('ExecIf($["${DIALSTATUS}"="' + status + '"]?' + jump(target) + ')')
        body += ['GotoIf($["${DIALSTATUS}"="ANSWER"]?done)']
    elif d.kind == 'queue':
        if d.escalation:
            body += ['ExecIf($["${QUEUESTATUS}"="ESCALATED"]?' + jump(d.escalation) + ')']
        if d.unavailable:
            body += ['ExecIf($["${QUEUESTATUS}"="JOINEMPTY" | "${QUEUESTATUS}"="LEAVEEMPTY"'
                     ' | "${QUEUESTATUS}"="JOINUNAVAIL" | "${QUEUESTATUS}"="LEAVEUNAVAIL"]?'
                     + jump(d.unavailable) + ')']
    elif d.kind == 'ivr':
        body += ['Answer()', 'Set(TRIES=0)',
                 f'ReadExten(PBX_INPUT,{ROOT}/sound-{d.sound},menu-{n},p,{d.timeout})']
        for digit, number in d.choices.items():
            body += ['GotoIf($["x${PBX_INPUT}"="x' + digit + f'"]?pbx,{number},1)']
        body += ['Set(TRIES=$[${TRIES}+1])', 'GotoIf($[${TRIES}<' + str(d.attempts) + ']?4)']
    elif d.kind == 'application':
        body += application(d.steps)
    elif d.kind == 'conference':
        body += ['Answer()']
        if d.pin:
            body.append(f'Set(CONFBRIDGE(user,pin)={d.pin})')
        body += [f'ConfBridge({n})']
    elif d.kind == 'mailbox':
        body += ['Answer()', 'ExecIf($["${MIXMONITOR_FILENAME}"!=""]?StopMixMonitor())']
        if d.sound:
            body += [f'Playback({ROOT}/sound-{d.sound})']
        body += [f'Set(PBX_MAILBOX={d.owner})', 'Record(/var/spool/asterisk/voicemail/'
                 + str(d.owner) + '-${UNIQUEID}.wav,4,120,kq)']
    body += [jump(d.fallback), 'Hangup()']
    return [f'exten => {n},1,{body[0]}'] + [
        'same => n' + ('(done)' if i == len(body)-1 else '') + ',' + app
        for i, app in enumerate(body[1:], 1)]


def routes(s, start, users):
    lines = ['[outbound]', 'exten => _[+0-9]!,1,NoOp(Outbound)',
             'same => n,GotoIf($[${REGEX("^[+]?[0-9]{1,20}$" ${EXTEN})}]?valid)',
             'same => n,Hangup(21)', 'same => n(valid),NoOp()']
    for i, r in enumerate(s.routes):
        if r.direction != 'out':
            continue
        prefix = r.match.replace('+', '[+]')
        count = r.length - len(r.match.lstrip('+'))
        if r.length and count < 0:
            raise ValueError('Prefix longer than number')
        pattern = prefix + ('[0-9]' * count if r.length else '[0-9]*')
        lines += ['same => n,GotoIf($[!${REGEX("^' + pattern + '$" ${EXTEN})}]?next' + str(i) + ')',
                  'same => n,Set(DEST=' + r.prepend + '${EXTEN:' + str(r.strip) + '})',
                  'same => n,Set(CALLERID(name)=)', 'same => n,GotoIf($["${DEST}"=""]?blocked)']
        if r.caller:
            lines.append(f'same => n,Set(CALLERID(num)={r.caller})')
        flags = 'Tb(pbx-trace^s^1)'
        if r.notice:
            flags += f'U(pbx-notice^{r.notice})'
        elif s.selective:
            flags += 'U(pbx-record)'
        lines.append('same => n,Dial(PJSIP/${DEST}@provider-' + str(r.trunk) + ',60,' + flags + ')')
        if r.backup:
            lines.append('same => n,ExecIf($["${DIALSTATUS}"="CHANUNAVAIL" | "${DIALSTATUS}"="CONGESTION"]?Dial(PJSIP/${DEST}@provider-' + str(r.backup) + ',60,' + flags + '))')
        lines += ['same => n,Hangup()', f'same => n(next{i}),NoOp()']
    lines += ['same => n(blocked),Hangup(21)']
    lines += inbound_routes(s, start, lambda d, limit: attempt(d, users, limit, s, cascade=True))
    return lines


def generate(s, directory):
    s.features.write(directory)
    users = {d.number: '&'.join(f'PJSIP/{p.login}' for p in d.peers)
             for d in s.destinations if d.kind == 'user'}
    # A transferred caller enters from-internal with its first MixMonitor still
    # running. Opening the same file again would truncate the earlier audio.
    start = ('ExecIf($["${MIXMONITOR_FILENAME}"=""]?'
             'MixMonitor(/var/spool/asterisk/monitor/${UNIQUEID}.wav,b))'
             if s.record else 'NoOp(Oduist PBX)')
    if s.selective:
        start = 'Set(__PBX_FROM_RECORD=${PBX_DEVICE_RECORD})'
    trace = 'Gosub(pbx-trace,s,1(in))'
    start = trace + '\nsame => n,' + start
    lines = ['[pbx-trace]', 'exten => s,1,Set(PBX_LOGID=${CHANNEL(callid)})',
             'same => n,GotoIf($["${CHANNEL(channeltype)}"!="PJSIP"]?done)',
             'same => n,Set(PBX_SIPID=${CHANNEL(pjsip,call-id)})',
             'same => n,GotoIf($["${ARG1}"!="in" | "${PBX_SECURE_ONLY}"!="1"]?done)',
             'same => n,GotoIf($["${CHANNEL(pjsip,secure)}"="1"]?done)',
             'same => n,Hangup(21)', 'same => n(done),Return()',
             '[from-internal]', f'exten => {s.features.pickup},1,' + trace, 'same => n,Pickup()',
             'exten => *43,1,' + trace, 'same => n,Answer()', 'same => n,Echo()']
    # Exact entries take precedence over the outbound wildcard in this context.
    for n in s.features.numbers:
        lines += [f'exten => {n},1,{trace}', f'same => n,Goto(parkedcalls,{n},1)']
    for d in s.destinations:
        if d.number in users:
            lines += [f'exten => {d.number},hint,{users[d.number]}']
        lines += [f'exten => {d.number},1,{start}', 'same => n,Set(PBX_TRANSFER=T)', 'same => n,' + jump(d.number)]
    # Keep collecting transfer digits until the caller presses # or times out.
    lines += ['exten => _[+0-9].,1,' + start,
              'same => n,Goto(outbound,${EXTEN},1)', '[pbx]',
              f'exten => pbx-revision,1,NoOp(revision-{s.revision})']
    queue = []
    music = []

    for key, data in s.media.items():
        if not key.isascii() or not key.isdecimal() or len(key) > 20:
            raise ValueError('Invalid audio ID')
        (directory / f'sound-{key}.wav').write_bytes(audio(data))

    def add_music(name, key):
        folder = directory / f'music-{key}'
        folder.mkdir(exist_ok=True)
        if not (folder / 'track.wav').exists():
            shutil.copyfile(directory / f'sound-{key}.wav', folder / 'track.wav')
        music.extend([f'[{name}]', 'mode=files', f'directory={ROOT}/{folder.name}'])

    if s.music:
        add_music('default', s.music)
    for key in sorted({step.sound for d in s.destinations for step in d.steps if isinstance(step, Music)}):
        add_music(f'app-{key}', key)
    for d in s.destinations:
        lines += destination(d, users, s)
        if d.kind != 'queue':
            continue
        queue += [f'[q{d.number}]', f'strategy={d.strategy}', f'timeout={d.ring}',
                  'retry=1', 'joinempty=unavailable,invalid,paused',
                  'leavewhenempty=unavailable,invalid,paused', 'timeoutpriority=app',
                  f'wrapuptime={d.wrap}', 'ringinuse=' + ('yes' if d.ring_in_use else 'no')]
        for m in d.members:
            for device in users[m].split('&'):
                queue.append(f'member => {device},0,{m}')
        if d.announce:
            queue += [f'announce-frequency={d.announce}', 'announce-position=yes',
                      'announce-holdtime=' + ('yes' if d.estimate else 'no')]
        if d.periodic:
            queue += [f'periodic-announce={ROOT}/sound-{d.periodic}',
                      f'periodic-announce-frequency={d.frequency}']
        if d.music:
            add_music(f'q{d.number}', d.music)
            queue += [f'musicclass=q{d.number}']
    for d in s.destinations:
        if d.kind == 'queue' and d.rounds:
            lines += queue_rounds(d, s.selective)
        if d.kind == 'ivr':
            # ReadExten resolves prefix overlaps only within this finite menu.
            lines += [f'[menu-{d.number}]'] + [f'exten => {key},1,NoOp()' for key in d.choices]
    if s.selective:
        lines += ['[pbx-record]',
                  'exten => s,1,GotoIf($["${PBX_FROM_RECORD}"="" | "${PBX_DEVICE_RECORD}"=""]?done)',
                  'same => n,GotoIf($["${PBX_FROM_RECORD}"="never" | "${PBX_DEVICE_RECORD}"="never"'
                  ' | "${ARG1}"="never"]?done)']
        if not s.record_default:
            lines += ['same => n,GotoIf($["${PBX_FROM_RECORD}"!="always" & "${PBX_DEVICE_RECORD}"!="always"'
                      ' & "${ARG1}"!="always"]?done)']
        lines += ['same => n,Set(PBX_SCOPED_RECORD=1)',
                  'same => n,MixMonitor(/var/spool/asterisk/monitor/${UNIQUEID}.wav,b)',
                  'same => n(done),Return()']
    if any(r.notice and r.direction == 'out' for r in s.routes):
        lines += ['[pbx-notice]', 'exten => s,1,Playback(' + ROOT + '/sound-${ARG1})',
                  'same => n,GotoIf($["${PLAYBACKSTATUS}"!="SUCCESS"]?done)',
                  'same => n,Set(MASTER_CHANNEL(SPYGROUP)=oduist-coaching)',
                  'same => n,Set(PBX_MONITOR_OK=1)', 'same => n(done),NoOp()']
        if s.selective:
            lines.append('same => n,Gosub(pbx-record,s,1)')
        lines.append('same => n,Return()')
    if any(r.survey for r in s.routes):
        lines += ['[pbx-review]', 'exten => s,1,Set(PBX_REVIEWING=1)',
                  'same => n,ExecIf($["${MIXMONITOR_FILENAME}"!=""]?StopMixMonitor())',
                  'same => n,Read(PBX_VOTE,' + ROOT + '/sound-${PBX_REVIEW},1,,1,6)',
                  'same => n,GotoIf($["${READSTATUS}"!="OK"]?done)',
                  'same => n,ExecIf($[${REGEX("^[1-5]$" ${PBX_VOTE})}]?Set(PBX_RATING=${PBX_VOTE}))',
                  'same => n(done),Hangup()']
    if any(d.supervisor for d in s.destinations):
        lines += ['[pbx-coach]']
        for mode, option in [('listen', ''), ('whisper', 'w')]:
            lines += [f'exten => {mode},1,Answer()', 'same => n,Set(TIMEOUT(absolute)=3600)',
                      'same => n,Playback(beep)',
                      'same => n,ChanSpy(${PBX_WATCH},qubESg(oduist-coaching)' + option + ')',
                      'same => n,Hangup()']
    announcements = [r.announcement for r in s.routes if r.announcement]
    if announcements:
        lines += ['[pbx-announcement]']
        for item in announcements:
            if (directory / f'sound-{item.sound}.wav').stat().st_size > 180 * 16000 + 44:
                raise ValueError('Announcement prompt exceeds three minutes')
            lines += [f'exten => {item.route},1,Set(PBX_ANNOUNCEMENT=answered)',
                      f'same => n,Read(PBX_RESPONSE,{ROOT}/sound-{item.sound},1,,1,5)',
                      'same => n,ExecIf($["${PBX_RESPONSE}"="9"]?Set(PBX_ANNOUNCEMENT=refused))',
                      'same => n,ExecIf($["${PBX_RESPONSE}"="1"]?Set(PBX_ANNOUNCEMENT=confirmed))',
                      'same => n,ExecIf($["${READSTATUS}"="TIMEOUT"]?Set(PBX_ANNOUNCEMENT=played))',
                      'same => n,Hangup()']
    lines += routes(s, start, users)
    for name, items in [('pjsip', pjsip(s)), ('queues', queue),
                        ('extensions', lines), ('musiconhold', music)]:
        (directory / (name + '.conf')).write_text('\n'.join(items) + '\n')
