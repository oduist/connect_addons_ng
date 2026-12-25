# FreeSWITCH and firewall services

Follow the [main-branch release rule](../../AGENTS.md#delivery). Work from this
directory. Consult [bootstrap](freeswitch/README.md) and the [production
stack](docker-compose.yml) before changing any service.

## Image selection

Compare the release to the last published revision of each image. Check the
Dockerfile and its build inputs, including any new COPY instructions.

| Image | Context | Inputs |
| --- | --- | --- |
| `oduist/freeswitch` | `.` | Dockerfile, patches, mod_audio_fork, freeswitch/conf, docker-entrypoint.sh |
| `oduist/freeswitch-firewall` | `firewall/` | firewall Dockerfile, pyproject.toml, src, dashboard |

A firewall-only change builds only the firewall. Compose, proxy, documentation
and test changes alone require no image build. Run the [firewall tests](firewall/README.md)
for changes there. For local builds use a unique candidate tag.

For each affected image in a main-branch release, strip the Odoo series from
the module manifest version. Build from the merged revision with
`--platform linux/amd64 --provenance=false --sbom=false`. Smoke-test the
candidate, check the version tag for conflicts, publish the versioned image,
then update `latest` to the same image and verify both digests. Update deployment
pins only after the image is available. Unchanged images keep their prior tags.

## Provisioning and updates

1. Install or upgrade the module first. Inspect existing service settings
   privately and update in place. Preserve unrelated variables, image pins,
   mounts, network mode, capabilities and dashboard settings.
2. Read `freeswitch_webhook_token` and `firewall_service_token` from
   `env["connect.settings"].sudo().get_param(...)` in the target database.
   If either is missing, use `ensure_deployment_tokens(env)` from
   `odoo.addons.connect_freeswitch` in an authorized maintenance transaction.
   Persist the repair and verify both are present. An ordinary upgrade can skip
   the versioned migration that originally called this helper.
   Keep existing values. Transfer secrets directly to service configuration
   without printing them or writing them into the checkout.
3. Both services use host networking, `ODOO_URL` and the same runtime
   `FS_ESL_PASSWORD`. Give `fs` the domain as `FS_DOMAIN` and the first token
   as `FS_WEBHOOK_TOKEN`. Preserve sounds and ACME mounts. Keep the image's
   `/usr/local/freeswitch/etc/freeswitch` directory unobstructed.
4. Give `firewall` the second token as `AGENT_TOKEN`, `NET_ADMIN`, its cache
   volume, `FS_ESL_HOST=127.0.0.1` and `FS_ESL_PORT=8021`. Explicitly set
   `HTTP_BIND_HOST=127.0.0.1` and `HTTP_BIND_PORT=8081` even with older images.
   Expose the dashboard and API only through the host TLS proxy.

## Verification

Run inside the FreeSWITCH container with its runtime environment.

```sh
fs_cli -p "$FS_ESL_PASSWORD" -x status
fs_cli -p "$FS_ESL_PASSWORD" -x "sofia status profile external reg"
fs_cli -p "$FS_ESL_PASSWORD" -x "show calls"
```

Check both logs, firewall `esl_connected`, and Odoo **Check Status** over HTTPS.
Verify host listeners for XML-RPC, ESL and firewall HTTP are loopback-only
on ports 8080, 8021 and 8081 respectively. Check the Verto WebSocket upgrade
through Traefik for proxy changes. For a live call, first identify a registered
test endpoint in this environment and verify the resulting CDR and hangup.
