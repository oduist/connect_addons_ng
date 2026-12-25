# connect_pipecat

[Design and contracts](../specs/connect_pipecat.md)

Exercise the inbound FreeSWITCH answer, audio fork and park sequence. Keep the sidecar's L16
rate at 16 kHz in sync with the dialplan. Verify bearer checks, transfer and hangup against
both ends.

Check the worker with the deployment harness and run the Odoo suite.
For `oduist/pipecat-agent` releases use the short module version and the runtime Dockerfile in `deploy/`. Keep the end-to-end
harness separate.
