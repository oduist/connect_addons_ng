# Oduist PBX 2.2.1 verification

Tested on 2026-12-23 with Odoo 19.0-20261215, PostgreSQL 17 and
Asterisk 24.0.0. Upgrade `connect` 19.0.4.6.4 and `connect_asterisk`
19.0.2.2.1 together. The managed server includes the agent. The separate
agent image serves installations that already run their own PBX.

| Published image | Linux platforms | Manifest list digest |
|---|---|---|
| `oduist/pbx:2.2.1` | amd64, arm64 | `sha256:063f3e76ed57fdd77b7af0d185f533b6c05183123f31332dfce715d17336a74a` |
| `oduist/asterisk-agent:2.2.1` | amd64, arm64 | `sha256:d784a814c6970f23b5d16479d4f67c08f2422e0a33dfb0a0b1dd2ed82478c184` |

Both images were built from `e304e3b9`. Each platform manifest was pulled
and checked against the tested image ID. At release, each `latest` tag
resolved to the same index as its version tag. The Oduflow firewall
bridge at `3054e6fe` pins the PBX digest.
Both standalone agent images connected to a live, isolated Asterisk AMI
listener and returned the expected version and connected status.

## Regression results

Every repository module with Odoo tests was included. Tests ran after
module upgrades in disposable databases. Each row is a separate run.

| Configuration | Passed | Total | Failures or errors |
|---|---:|---:|---:|
| Connect, Asterisk, Book and Telnyx | 1,351 | 1,351 | 0 |
| Release ZIP with Connect, Asterisk and Book, each of two upgrades | 507 | 507 | 0 |
| All 35 test suites across four provider configurations | 2,518 | 2,518 | 0 |
| All 35 in one database on this branch | 2,514 | 2,518 | 4 |
| All 35 in one database on unmodified 19.0 at `dd281c24` | 2,371 | 2,375 | 4 |
| Agent tests, Linux arm64 | 148 | 148 | 0 |
| Agent tests, Linux amd64 in an x86-64 VM | 148 | 148 | 0 |

The four configurations partitioned the same Odoo test tags. The first
group covered the core, Asterisk, Book, Bird, 3CX, FreeSWITCH, LiveKit
and business integrations (1,118 tests). The others covered Twilio and
ElevenLabs (313), Telnyx and its bridges (921), and 8x8, Infobip and
Vonage (166). The combined run exercised interactions across groups.

### Known failures when all modules share one database

The same four test methods failed on the base branch and the PBX branch.
No tests were disabled. The last column describes a separate integration
experiment with [PR #317](https://github.com/oduist/connect_addons_ng/pull/317)
at `941f1bcf` and a test-only adjustment.

| Test | Observed cause | Verified resolution in the experiment |
|---|---|---|
| `TestBirdMessageSend.test_mass_composer_delegates_to_odoo` | Bulk SMS entered another provider's selector | PR #317 |
| `TestTelnyxMessaging.test_select_provider_before_sending_and_ignore_non_failed_retries` | Another provider performed selection during retry | PR #317 |
| `TestTwilioSmsComposer.test_retry_uses_the_original_sender_and_cannot_switch_an_identified_receipt` | A shared receipt had the wrong direction | PR #317 |
| `TestSaleCapture.test_own_company_partner_emits_nothing` | With stock installed, the physical product required an inter-warehouse transit route before the event check | Use the existing `self.service_product` in this test's order line |

PR #317 alone resolved the three messaging failures. Adding the service
product fixture gave **2,525 of 2,525** in a single database, including
the additional provider tests. Both changes were confined to the
experiment and are outside the PBX branch.

### Python statement coverage

The starting point was `80d16e22`. Odoo measurements exclude test files
and manifests. Worker measurements cover the firewall, service ACLs and
backup code imported by the module tests. Agent coverage uses its own
pytest suite. These figures do not measure JavaScript, XML or shell.

| Component | Before | Release | Executed / total |
|---|---:|---:|---:|
| Connect | 88.3% | 89.0% | 1,996 / 2,243 |
| Connect Asterisk | 88.9% | 90.4% | 3,791 / 4,195 |
| Firewall and backup workers | 50.7% | 88.3% | 561 / 635 |
| Managed and external agent | 71.1% | 88.8% | 2,301 / 2,592 |
| Connect Book | 91.2% | 91.2% | 454 / 498 |

To repeat the Odoo runs, install the selected modules and their dependencies
on a disposable Odoo 19 database. Include the required Enterprise add-ons
for the full suite. From the repository root, use the Odoo executable
and configuration for that test environment.

```bash
modules=$(find connect*/tests -maxdepth 1 -name 'test_*.py' | cut -d/ -f1 | sort -u | paste -sd, -)
tags="/${modules//,/,/}"
odoo -d "$TEST_DB" --stop-after-init --test-enable --test-tags "$tags" -u "$modules"
```

For the focused run set `modules=connect,connect_asterisk,connect_book,connect_telnyx`
before constructing the tags. For the agent run `python -m pip install -e '.[test]' coverage`
in a fresh Python 3.12 environment under `connect_asterisk/deploy/agent`.
Run `python -m coverage run --source=src -m pytest tests` followed by
`python -m coverage report`. Linux is required for the sealed capture
buffer test. Use a matching Linux architecture for the audio tests.
The x86-64 result used a full Linux guest because the translation layer
on the ARM host already exceeded the decoder's 512 MiB address-space limit.

## Concurrent calls and outage recovery

The lab used a private Docker network with separate SIPp phone and
carrier containers, the PBX with the firewall enabled, Odoo and PostgreSQL.
The phone authenticated as a desk endpoint. A private outbound route
sent calls back to the carrier's SIPp UAS with RTP echo. The phone sent
PCMU at 20 ms intervals with a distinct marker per stream. The PBX used
UDP 10000–10199. No load reached the public telephone network.

| Calls | Start rate | Hold | Peak channels | RTP sent / returned | Odoo completed |
|---:|---:|---:|---:|---:|---:|
| 40 | 20/s | 12 s | 80 | 22,400 / 22,400 | 40 |
| 48 | 16/s | 16 s | 96 | 36,480 / 36,480 | 48 |
| 50 | 20/s | 20 s | 100 | 48,000 / 48,000 | 50 |
| 20 while Odoo was paused | 10/s | 14 s | 40 | 13,200 / 13,200 | 20 after replay |

The first two runs used release candidates. The last two used the exact
Oduflow bridge image. The 50-call run produced 100 distinct completed
channels and zero unexpected media markers. With Odoo paused before the
first call through the last hangup, the local queue held 420 events.
It drained completely after Odoo resumed, producing 20 calls and 40
distinct channels. These short lab runs establish observed concurrency
for the tested codec and route. Production sizing also depends on
transcoding, encryption, recording, call duration and carrier limits.

## Network, recovery and documentation

- Installed the release ZIP from `8dbc397d` into an empty database. Repeated
  the joint upgrade twice to exercise the stored recording rule while the
  provider fields were still loading. In a separate upgrade from 2.2.0,
  the migration preserved all 201 audio attachments without a confirmed
  channel, restricted operator access to those records and preserved
  the original access to a control recording from another provider.
- On the isolated Linux bridge, Odoo's manual block stopped SIP UDP and
  TCP for one source. A second source retained access. Replaying a
  synthetic AMI failure sequence into the real worker created a timed
  kernel ban. Both an Odoo release and independent kernel expiry restored
  access. Only the failure events were synthetic.
- Trial ACLs dropped traffic on SIP 5060, WebSocket listener 8088,
  agent 8082 and a UDP echo probe on port 10198. Verified nftables
  counters and connectivity from both source addresses. Tested explicit
  cancellation, trial expiry during an Odoo outage, persistence of a
  confirmed policy after restart and restoration of the previous policy.
- Verified and restored an age-encrypted backup from a TLS S3-compatible
  test store to a separate database and empty volumes. Checked 51 completed
  calls, 39 attachments, 27 distinct filestore objects, the current PBX
  revision and both firewall policy files.
- The Oduflow upgrade preserved all three volumes, environment settings,
  network and capabilities. The AMI status action succeeded, the applied
  and requested revisions matched, the firewall reported active and the
  Telnyx trunk registered.
- Installed `connect_book` 19.0.1.0.4 on Oduflow. Opened all 11 administrator
  and two user chapters in the browser. All 28 images loaded. The strict
  MkDocs build and all 20 site checks passed.
