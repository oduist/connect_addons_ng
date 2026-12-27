# Configure AI Copilot

Install **Oduist Connect Copilot for FreeSWITCH**. This includes the shared
Copilot addon. Review permission to send both voices to Deepgram and
recent text to OpenAI, provider retention, charges and participant consent.
Start with a separate test number and a short call between volunteers.

## Run the service

Build from the repository root with
`docker build -t oduist/connect-copilot:1.0.0 connect_copilot/deploy`.
Supply the following environment variables from your secret manager.

| Variable | Value |
| --- | --- |
| COPILOT_TOKEN | A private random token generated with `openssl rand -hex 32` |
| DEEPGRAM_API_KEY | Key with live Nova-3 access |
| OPENAI_API_KEY | API key for chat completions |
| OPENAI_MODEL | Optional model override, defaults to gpt-4.1-mini |

Run one instance. For a local TLS proxy and a protected environment file
outside the repository, use the following command.

```sh
docker run -d --name copilot --restart unless-stopped \
  --env-file /etc/connect/copilot.env -p 127.0.0.1:7861:7861 \
  oduist/connect-copilot:1.0.0
```

Terminate TLS on port 443 with a trusted certificate. Proxy HTTPS
`/sessions` and its children from Odoo and WebSocket upgrades on
`/media/` from the PBX to port 7861. Restrict each path to its source.
Disable proxy caching and request logs for these paths. Media URLs contain
one-use tickets and may appear in PBX logs. Restrict log access. Allow
outbound TLS to api.deepgram.com and api.openai.com.

## Authorize employees

In **Connect → Configuration → Settings → AI Copilot**, enter the service
origin such as `https://coach.example.com` without a trailing slash,
the shared token, a company and authorized Connect users. Choose the
speech language, for example `ru`, and write coaching instructions.
Enable live coaching, save and reload the employee's browser. The shared
settings support one company per database. Stop sessions before changing
service credentials or origin.

A single process supports up to 64 sessions. Recent captions and advice
live in memory. An expired session cannot be resumed. Separate call
recording settings and provider retention policies still apply.
