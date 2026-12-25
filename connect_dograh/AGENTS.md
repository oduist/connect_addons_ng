# connect_dograh

[Design and contracts](../specs/connect_dograh.md)

Keep the inbound run request, media WebSocket and FreeSWITCH dialplan consistent. Check L16
audio at 16 kHz and bearer authentication on control routes. Test originate validation
before sending commands to FreeSWITCH.

The Dograh API overlay lives in `deploy/`. Rebuild `oduist/dograh-api` only for changes to
its build inputs.
