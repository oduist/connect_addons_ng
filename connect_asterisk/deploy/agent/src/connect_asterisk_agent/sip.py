"""Rendering helpers for the managed PJSIP and inbound dialplan profiles."""
import socket


HEADERS = {'to': 'To', 'from': 'From', 'pai': 'P-Asserted-Identity',
           'rpid': 'Remote-Party-ID', 'diversion': 'Diversion',
           'called': 'P-Called-Party-ID', 'original': 'X-Original-To'}


def source(t):
    return (t.source or t.options.proxy or t.host).lower().rstrip('.')


def check_sources(trunks):
    """Refuse two primary identify sections resolving to the same address."""
    addresses = set()
    for trunk in trunks:
        if trunk.ingress:
            continue
        ips = {row[4][0] for row in socket.getaddrinfo(
            source(trunk), None, family=socket.AF_INET, type=socket.SOCK_DGRAM)}
        if not ips or ips.intersection(addresses):
            raise ValueError('Ambiguous inbound source')
        addresses.update(ips)


def uri(host, transport):
    return 'sip:' + host + (r'\;transport=' + transport if transport != 'udp' else '')


def proxy(peer):
    options = peer.options
    if not options.proxy:
        return []
    port = options.proxy_port or (5061 if peer.transport == 'tls' else 5060)
    return ['outbound_proxy=' + uri(f'{options.proxy}:{port}', peer.transport) + r'\;lr']


def endpoint(peer):
    def flag(value):
        return 'yes' if value else 'no'
    options = peer.options
    lines = ['disallow=all', 'allow=' + ','.join(options.codecs), 'direct_media=no',
             'dtmf_mode=' + options.dtmf, 'force_rport=' + flag(options.rport),
             'rewrite_contact=' + flag(options.rewrite), 'rtp_symmetric=' + flag(options.symmetric)]
    if peer.transport == 'webrtc':
        return lines + ['webrtc=yes', 'dtls_auto_generate_cert=yes']
    if peer.transport == 'tls':
        lines += ['set_var=PBX_SECURE_ONLY=1']
    return lines + ['transport=transport-' + peer.transport, 'media_encryption=' + options.media] + proxy(peer)


def incoming_number(name, header, strip, prepend):
    """Route only validated user parts. No dynamic application or destination."""
    did = name == 'DID'
    if header == 'network' and not strip and not prepend:
        return []
    if header == 'request':
        raw = '${EXTEN}'
    elif header == 'network':
        raw = '${CALLERID(num)}'
    elif header == 'direct':
        raw = '${PJSIP_HEADER(read,' + ('X-DID' if did else 'X-Caller-ID') + ')}'
    else:
        raw = '${PJSIP_PARSE_URI(${PJSIP_HEADER(read,' + HEADERS[header] + ')},user)}'
    label = name.lower()
    # Legacy alphanumeric account names can still use the catch-all route.
    # A withheld or already rewritten caller ID must not reject the call.
    optional = header == 'network' or (header == 'request' and not (strip or prepend))
    no_match = label + '-done' if optional else 'bad-number'
    bad_result = no_match if header == 'network' else 'bad-number'
    lines = [
        f'same => n,Set(PBX_{name}=)',
        f'same => n,Set(PBX_RAW={raw})',
        'same => n,Set(PBX_DIGITS=${FILTER(0-9+,${PBX_RAW})})',
        'same => n,GotoIf($[${LEN(${PBX_RAW})}!=${LEN(${PBX_DIGITS})}]?' + no_match + ')',
        'same => n,GotoIf($[${LEN(${PBX_DIGITS})}<=' + str(strip) + ']?' + no_match + ')',
        'same => n,GotoIf($[!${REGEX("^[+]?[0-9]{1,20}$" ${PBX_DIGITS})}]?' + no_match + ')',
        'same => n,Set(PBX_RESULT=' + prepend + '${PBX_DIGITS:' + str(strip) + '})',
        'same => n,GotoIf($[!${REGEX("^[+]?[0-9]{1,20}$" ${PBX_RESULT})}]?' + bad_result + ')',
        f'same => n,Set(PBX_{name}=${{PBX_RESULT}})',
    ]
    if not did:
        lines += ['same => n,Set(CALLERID(num)=${PBX_CALLER})']
    return lines + [f'same => n({label}-done),NoOp()']


def inbound_routes(snapshot, start, attempt):
    plan = {d.number: d for d in snapshot.destinations}
    lines = []
    owners = {t.id: t.ingress or t.id for t in snapshot.trunks}
    recording = {t.id: t.recording for t in snapshot.trunks}
    notices = any(r.notice for r in snapshot.routes if r.direction == 'in')
    surveys = any(r.survey for r in snapshot.routes)
    for t in snapshot.trunks:
        if t.ingress:
            continue
        # Asterisk also searches this context for its special hangup extension.
        lines += [f'[in-{t.id}]', 'exten => h,1,NoOp()', 'exten => _[+0-9a-zA-Z]!,1,' + start,
                  'same => n,Set(__TRANSFER_CONTEXT=pbx)', 'same => n,Set(__FORWARD_CONTEXT=pbx)']
        lines += incoming_number('DID', t.did_source, t.did_strip, t.did_prepend)
        lines += incoming_number('CALLER', t.caller_source, t.caller_strip, t.caller_prepend)
        for i, r in enumerate(snapshot.routes):
            if r.direction != 'in' or owners[r.trunk] != t.id:
                continue
            if r.match:
                lines.append('same => n,GotoIf($["x${PBX_DID}"!="x' + r.match + f'"]?skip{i})')
            lines += [f'same => n,Set(PBX_PROVIDER=provider-{r.trunk})']
            if snapshot.selective:
                # The endpoint carries the primary provider's policy. A transfer to
                # from-internal reads the channel value again.
                lines += [f'same => n,Set(__PBX_FROM_RECORD={recording[r.trunk]})',
                          f'same => n,Set(PBX_DEVICE_RECORD={recording[r.trunk]})']
            if notices:
                lines += ['same => n,Set(__SPYGROUP=)', 'same => n,Set(PBX_MONITOR_OK=0)']
            if surveys:
                lines += ['same => n,Set(PBX_REVIEW=)', 'same => n,Set(PBX_DIAL_RETURN=)',
                          'same => n,Set(PBX_QUEUE_RETURN=)']
            if r.closed:
                for begin, end in r.windows:
                    lines.append('same => n,GotoIf($[${EPOCH}>=' + str(begin)
                                 + ' & ${EPOCH}<' + str(end) + f']?open{i})')
                lines += [f'same => n,Goto(pbx,{r.closed},1)', f'same => n(open{i}),NoOp()']
            if r.notice:
                lines += [f'same => n,Set(PBX_DEST=greeting-{r.notice})',
                          f'same => n,Playback(/var/lib/connect-asterisk/current/sound-{r.notice})',
                          'same => n,ExecIf($["${PLAYBACKSTATUS}"="SUCCESS"]?Set(__SPYGROUP=oduist-coaching))',
                          'same => n,ExecIf($["${PLAYBACKSTATUS}"="SUCCESS"]?Set(PBX_MONITOR_OK=1))']
            if r.survey:
                lines += [f'same => n,Set(PBX_REVIEW={r.survey})',
                          'same => n,Set(PBX_DIAL_RETURN=g)', 'same => n,Set(PBX_QUEUE_RETURN=c)']
            if r.greeting:
                lines += [f'same => n,Set(PBX_DEST=greeting-{r.greeting})',
                          f'same => n,Playback(/var/lib/connect-asterisk/current/sound-{r.greeting})']
            if r.cascade:
                target = plan[r.target]
                lines += ['same => n,' + step for step in attempt(target, r.timeout or target.timeout)]
                if target.kind == 'user':
                    statuses = ('BUSY', 'CHANUNAVAIL', 'CONGESTION', 'NOANSWER')
                    variable = 'DIALSTATUS'
                else:
                    statuses = ('JOINEMPTY', 'LEAVEEMPTY', 'JOINUNAVAIL', 'LEAVEUNAVAIL', 'FULL', 'TIMEOUT')
                    variable = 'QUEUESTATUS'
                condition = ' | '.join('"${' + variable + '}"="' + value + '"' for value in statuses)
                lines += ['same => n,GotoIf($[' + condition + f']?skip{i})', 'same => n,Hangup()']
            else:
                if r.timeout:
                    lines += [f'same => n,Set(PBX_LIMIT={r.timeout})']
                lines += [f'same => n,Goto(pbx,{r.target},1)']
            lines += [f'same => n(skip{i}),NoOp()']
        lines.append('same => n(bad-number),Hangup(21)')
    return lines
