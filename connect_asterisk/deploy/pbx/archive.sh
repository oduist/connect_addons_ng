#!/bin/sh
# Offline backup and restore for the two Oduist PBX data volumes.
set -eu
umask 077

compose() {
    docker compose -f "$(dirname "$0")/compose.yml" "$@"
}

if [ "$#" -ne 2 ]; then
    echo "Usage: $0 backup|restore /private/path/pbx.tar.gz" >&2
    exit 2
fi
running=$(compose ps --status running -q pbx)
if [ -n "$running" ]; then
    echo "Drain calls and stop the pbx service before archiving its volumes." >&2
    exit 1
fi

case "$1" in
    backup)
        # Refuse to overwrite any existing archive.
        set -C
        : > "$2"
        set +C
        # Remove a truncated archive so it cannot pass for a backup.
        compose run --rm --no-deps -T pbx sh -eu -c '
            test -L /var/lib/connect-asterisk/stable
            exec tar -czf - -C / var/lib/connect-asterisk var/spool/asterisk
        ' > "$2" || { rm -f "$2"; echo "Backup failed." >&2; exit 1; }
        ;;
    restore)
        # Restore only to fresh volumes, using the unprivileged PBX account.
        compose run --rm --no-deps -T pbx sh -eu -c '
            test -z "$(find /var/lib/connect-asterisk -mindepth 1 -print -quit)"
            test -z "$(find /var/spool/asterisk -mindepth 1 ! -type d -print -quit)"
            tar -xzf - -C / --no-same-owner --no-overwrite-dir
            test -d /var/lib/connect-asterisk/stable
        ' < "$2"
        ;;
    *)
        echo "Expected backup or restore." >&2
        exit 2
        ;;
esac
