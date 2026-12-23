#!/bin/bash
# The PBX writes its own loopback AMI configuration at startup.
set -eu
umask 077
python - <<'PY'
import os
import pwd
import secrets
from pathlib import Path
path = Path('/etc/asterisk/manager.conf')
path.write_text('#include /var/run/asterisk/manager-local.conf\n'
                '[oduist-firewall]\nsecret=' + secrets.token_hex(32) +
                '\nread=security\nwrite=none\n')
os.chown(path, 0, pwd.getpwnam('pbx').pw_gid)
path.chmod(0o440)
PY
# Tini signals the firewall's process group. Let the PBX supervisor drain
# HTTP requests over AMI before it sends its own signal to Asterisk.
setsid setpriv --reuid=pbx --regid=pbx --clear-groups --bounding-set=-all --no-new-privs \
    python -m connect_asterisk_agent.pbx &
pbx=$!
stop_pbx() {
    trap '' TERM INT
    kill -TERM "$pbx" 2>/dev/null || true
    wait "$pbx" || exit $?
    exit 0
}
trap stop_pbx TERM INT
# Keep serving calls if firewall setup fails. Surface the failure via health.
(
    while true; do
        /bin/sh /app/rules.sh start || echo 'Firewall stopped, retrying in 10 seconds' >&2
        sleep 10
    done
) &
wait "$pbx"
