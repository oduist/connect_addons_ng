# Scheduled backup and recovery

The standalone worker in `connect_asterisk/deploy/backup/` reads the
active PBX configuration, event database, pending upload state,
recording and voicemail directories, PostgreSQL database and the
filestore entries referenced by that database. The firewall override
includes its last saved ban policy and confirmed service ACLs. A trial ACL
is never restored. For older backups without `access.json`, check service
access in Odoo before reconnecting the restored server to public networks.
Keep TLS certificates, deployment
credentials, matching images and any external recording bucket under
their own backup policies. This worker does not copy external S3 media,
manage bucket retention or export live runtime IP bans.

Use a separate private off-host bucket. Grant access only to
`oduist-pbx/backups/`. Give the writer upload, multipart and verification
read permissions. Grant the restore account read-only access. Configure
retention and access logs on the destination. Keep the **backup receipt**
from each verified run in an independent restricted log. It identifies
the object and the expected SHA-256 of the encrypted file.

## Prepare the worker

1. On a separate trusted machine use `age-keygen -o restore.age`.
   Keep the private identity offline. Copy only the public recipient
   printed by `age-keygen -y restore.age` to the backup environment.
2. Use a PostgreSQL role with read access to the entire Odoo database.
   Check client compatibility with your server. The image uses the
   PostgreSQL 18 tools. Configure TLS verification on remote connections.
3. Put the following variables in a mode 0600 file outside the repository.
   Use actual values and store passwords in your secret manager. The
   worker accepts standard libpq and AWS SDK variables. For a private
   CA mount its certificate and set AWS_CA_BUNDLE to the container path.

```dotenv
PGHOST=postgres
PGPORT=5432
PGDATABASE=odoo
PGUSER=odoo_backup
PGPASSWORD=replace-with-secret
BACKUP_ENDPOINT=https://s3.eu-west-1.amazonaws.com
BACKUP_BUCKET=example-pbx-backups
AWS_DEFAULT_REGION=eu-west-1
AWS_ACCESS_KEY_ID=replace-with-id
AWS_SECRET_ACCESS_KEY=replace-with-secret
AGE_RECIPIENT=replace-with-public-recipient
```

The worker needs readable mounts of the active volumes. Its temporary
directory holds the database dump, SQLite snapshot and encrypted output.
Use protected storage with sufficient free space. Restore needs additional
space for the decrypted archive and extracted data.

## Test and enable

Run these commands from `connect_asterisk/deploy/backup` on a Docker
host with the data volumes. Supply the actual network and volume names.
The Odoo volume must contain `filestore/<database>`. If using the
Oduflow firewall cache, add `-f compose.firewall.yml` after
`-f compose.yml` and set PBX_FIREWALL_VOLUME. Otherwise omit the override.

```bash
export BACKUP_ENV_FILE=/private/backup.env DB_NETWORK=odoo_default
export ODOO_DATA_VOLUME=odoo_data BACKUP_UTC_HOUR=2
export PBX_STATE_VOLUME=oduist-pbx_settings PBX_SPOOL_VOLUME=oduist-pbx_messages
docker compose -f compose.yml build
docker compose -f compose.yml run --rm backup backup
```

Check the receipt after upload and full read-back. Run a restore drill
before enabling the daily schedule with `docker compose -f compose.yml up
-d backup`. Use a quiet UTC hour. Busy calls, unstable publication,
changes in pending events, uploads, voicemail or missing attachments prevent a successful
snapshot. The scheduled job tries up to twelve times at five-minute
intervals. Alert on a missing daily receipt or a failed job.

## Restore drill

Use a trusted, isolated recovery host with the same worker image.
Keep restored services disconnected from live providers, outgoing mail,
external workflows and other Odoo instances. Supply a separate restore
environment with S3 read credentials, the new PostgreSQL server and a
role allowed to create a database. Set `PBX_OWNER` and `ODOO_OWNER` to
numeric user and group IDs such as `999:999` and `100:101` after checking
the service images. Mount the identity only on the recovery host.
Use KEY and SHA256 from the independent receipt.

```bash
docker run --rm --network recovery --env-file /private/restore.env \
  -v /private/restore.age:/run/identity:ro oduist-pbx-backup:local \
  verify --key "$KEY" --sha256 "$SHA256" --identity /run/identity

docker run --rm --network recovery --env-file /private/restore.env \
  -v /private/restore.age:/run/identity:ro \
  -v recovered-state:/restore/state -v recovered-spool:/restore/spool \
  -v recovered-files:/restore/filestore -v recovered-firewall:/restore/firewall \
  oduist-pbx-backup:local restore --database odoo_recovered \
  --key "$KEY" --sha256 "$SHA256" --identity /run/identity
```

Verification reads back the ciphertext, checks the independent digest,
decrypts with age and checks the archive structure, database inventory,
event queue, revision and file count. Restore requires a new database
and four empty target directories. Inspect a failed restore in isolation.
The worker never drops a database or clears a volume.

Compare the creation time, revision and file count in the two results.
This example shows the formatted JSON output of a recovery drill. Both
operations returned `ok` for the same backup.

![Successful verify and restore results for revision 1 with 27 filestore files](images/pbx/backup-restore.png)

Mount recovered-files at `/var/lib/odoo/filestore`, recovered-state at
`/var/lib/connect-asterisk`, recovered-spool at `/var/spool/asterisk`
and, where used, recovered-firewall at `/var/lib/oduist-firewall`.
Start Odoo on the new database with matching add-ons and cron disabled.
Supply the matching PBX deployment credentials. Verify the acknowledged
revision, announcements and existing attachments. Register test phones
and check a test call, its journal and its recording. Keep the original
system offline before switching real traffic to a restored instance.
