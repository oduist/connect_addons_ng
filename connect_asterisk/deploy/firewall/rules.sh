#!/bin/sh
# The set belongs to this PBX. Never flush the host's INPUT chain.
set -eu
name=oduist_pbx_ban4
action="${1:-start}"
case "$action" in
    start) ipset create "$name" hash:ip family inet timeout 3600 maxelem 65536 -exist ;;
    check) test -f /run/connected ;;
    remove) ;;
    *) exit 2 ;;
esac
for transport in udp tcp; do
    set -- INPUT '!' -i lo -p "$transport" --dport 5060 -m set --match-set "$name" src -j DROP
    if iptables -w 5 -C "$@" 2>/dev/null; then
        if [ "$action" = remove ]; then iptables -w 5 -D "$@"; fi
    elif [ "$action" = start ]; then
        iptables -w 5 -I "$@"
    elif [ "$action" = check ]; then
        exit 1
    fi
done
if [ "$action" = check ]; then exit 0; fi
if [ "$action" = remove ]; then
    ipset destroy "$name"
    exit 0
fi
# xt_set probes ipset through a raw socket. Drop both setup capabilities
# before opening AMI or handling any network-supplied values.
exec setpriv --bounding-set=-net_raw,-setpcap /usr/bin/tini -- python /app/firewall.py
