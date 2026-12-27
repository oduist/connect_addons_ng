# 090. Web phone network checks and per-leg quality

A call can contain several WebRTC legs, each with a separate microphone,
network path and employee. A shared call-wide client report would let one
participant overwrite another participant's data. Provider AI assessments
describe the conversation and cannot identify the browser's network path.

Collect a small set of audio counters from each local peer connection
while its line is active. The web phone shows a network estimate during
the call. The optional pre-call check uses a bounded SDK speed test over
the registered connection. It makes no call and does not request audio.
Label it as signalling bandwidth, never as a prediction of audio quality.
Skip the SDK's verbose debug mode and full stats frames. They include
data such as network addresses and device information.

An administrator may enable persistence per web phone. Submit a single
bounded diagnostic summary at hangup, validated against the same employee
and verified browser channel as recording control. Accept a short race
with a signed completion without allowing recording on ended calls.
The first summary wins. Client metrics are diagnostic only. They never
affect billing, recording, call outcomes or routing. Odoo derives estimated
MOS and loss from counters, preserving missing RTT separately from zero.

Use the existing channel and call record rules. Connect users see their
own leg's summary on accessible calls. Administrators may see each
accessible leg in their selected companies. Metadata follows normal
channel retention. Audio, IP addresses, SDP, raw SDK events and device
identifiers have no place in this report.
