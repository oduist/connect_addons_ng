#!/bin/sh
# The sets belong to this PBX. Never flush the host's INPUT chain.
set -eu
action="${1:-start}"
case "$action" in
    start)
        # The marker can outlive a crashed worker in the same container.
        rm -f /run/connected
        ipset create oduist_pbx_ban4 hash:ip family inet timeout 3600 maxelem 65536 -exist
        ipset create oduist_pbx_deny4 hash:net family inet -exist ;;
    check) test -f /run/connected ;;
    remove) ;;
    *) exit 2 ;;
esac
for name in oduist_pbx_ban4 oduist_pbx_deny4; do
    for listener in udp:5060 tcp:5060 tcp:5061; do
        set -- INPUT '!' -i lo -p "${listener%:*}" --dport "${listener#*:}" -m set --match-set "$name" src -j DROP
        if iptables -w 5 -C "$@" 2>/dev/null; then
            if [ "$action" = remove ]; then iptables -w 5 -D "$@"; fi
        elif [ "$action" = start ]; then
            iptables -w 5 -I "$@"
        elif [ "$action" = check ]; then
            exit 1
        fi
    done
    if [ "$action" = remove ]; then
        # A previous removal can have stopped halfway.
        if ipset list -n "$name" >/dev/null 2>&1; then ipset destroy "$name"; fi
    fi
done
if [ "$action" = remove ] && nft list table ip oduist_acl >/dev/null 2>&1; then
    nft delete table ip oduist_acl
fi
if [ "$action" != start ]; then exit 0; fi
# Drop setup capabilities before opening AMI or handling network input.
exec setpriv --bounding-set=-all,+net_admin --no-new-privs python /app/firewall.py
