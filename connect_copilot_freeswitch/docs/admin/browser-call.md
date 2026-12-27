# Check a FreeSWITCH browser call

Use a FreeSWITCH image with mod_audio_fork loaded and configure the
FreeSWITCH XML-RPC connection in Odoo. Check Status must succeed.
Enable WebRTC on the employee's Connect user and configure the same
FreeSWITCH domain for the phone and the directory. Complete the AI
Copilot service setup and refresh Odoo.

Test an answered browser call with one peer and consent from both people.
Start Copilot, speak on each side, check the **You** and **Caller** labels
and stop it. Verify the call stays connected. A new peer requires a
fresh start. Desk phones, unbridged calls and bot destinations are outside
this workflow.

If the panel disappears on start, check the Verto identity and bridge,
the WSS certificate and upgrade path, and both AI credentials. Check the
module with `fs_cli -x 'module_exists mod_audio_fork'` inside FreeSWITCH
using your configured ESL credentials. Do not copy ticket URLs into logs
or support messages.
