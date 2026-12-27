# Voice Insights

Open **Connect → Twilio → Voice Insights → Settings and quality** as a
Connect administrator. Connect uses the configured US1 account. All four
local switches start off. Changing the account or region resets the switches.
Reading a call card never sends a request to Twilio.

## Account features

Use **Check account and review** with both choices at *Keep current value*
to check the account. [Advanced Features](https://www.twilio.com/docs/voice/voice-insights/advanced-features)
is required for call and conference diagnostics. Check pricing first. Voice
Trace is an independent account setting. Review which information it collects
before changing it.

To change [account features](https://www.twilio.com/docs/voice/voice-insights/api/call/voice-insights-settings-resource),
enable **Allow account feature changes**. On the **Account features** tab,
choose what to enable or disable and record the fee and privacy review.
Check the account and preview the proposed settings. Only the same administrator
can apply this review within 15 minutes. A change to the current remote values
requires a new review. After an uncertain result, read the account again.
If Twilio rejects the change, Connect shows the error code and keeps your
entries for a correction.
Turning off a local switch does not turn off billing in Twilio.

## Diagnose an ended call

1. Enable **Read call and conference quality**. Open a completed call and use
   **Twilio → Refresh primary connection quality**. For a transfer, inspect
   each connection separately under **Channels**.
2. On the channel's **Voice Insights** tab, refresh the summary or choose an
   edge and stream direction and use **Check events and metrics**. Blank
   choices use Twilio defaults. The direction applies to metrics. SDK events
   are available on the SDK edge. Up to 200 events and numeric aggregates
   of up to 10,000 samples are shown. A missing measurement is unknown.
3. For an ended conference, use **Refresh conference and match participants**
   in the conference's **Voice Insights** tab. For matching channels, select
   **Check conference participant** on the channel. The [conference summary](https://www.twilio.com/docs/voice/voice-insights/api/conference/conference-summary-resource)
   and [participant metrics](https://www.twilio.com/docs/voice/voice-insights/api/conference/participant-summary-resource)
   describe different parts of the conversation.

[Events](https://www.twilio.com/docs/voice/voice-insights/api/call/call-events-resource)
and [metrics](https://www.twilio.com/docs/voice/voice-insights/api/call/call-metrics-resource)
may arrive before the [final summary](https://www.twilio.com/docs/voice/voice-insights/api/call/call-summary-resource).
Allow up to 30 minutes for processing. Review [quality tags](https://www.twilio.com/docs/voice/voice-insights/api/call/details-call-tags)
with the affected connection and direction in mind. The call card shows a
limited summary to employees with access to that connection. Ended conference
summaries are private to administrators. Operators can still see their own
matched participant's audio metrics without seeing room or moderation events.

To refresh multiple records, choose an elapsed window on **Quality history**
or leave both dates blank for the last four hours. Call type, direction and
tag filters apply to calls. Conference lookup uses creation time. Searches
cover up to 30 days and 1,000 results. Narrow the window when prompted.
Only existing ended records visible to the administrator are updated.

**Quality tag** requests summaries containing tags and matches the exact
tag in Odoo. Optional filters use one `Name=value` per line. All administrators
share this form. Extra filters clear after a successful search. Remove sensitive
values manually if a search fails or is abandoned.

| Search | Supported dimensions |
|---|---|
| Call routing | `From`, `To`, `FromCarrier`, `ToCarrier`, `FromCountryCode`, `ToCountryCode`, `CallState`, `VerifiedCaller`, `AbnormalSession` |
| Answer and feedback | `AnsweredBy`, `AnsweredByAnnotation`, `ConnectivityIssueAnnotation`, `QualityIssueAnnotation`, `CallScoreAnnotation`, `SpamAnnotation` |
| Branding | `BrandedEnabled`, `BrandedLogo`, `BrandedType`, `BrandedUseCase`, `BrandedCallReason`, `BrandedBundleSid` |
| Business profile | `BusinessProfileIdentity`, `BusinessProfileIndustry`, `BusinessProfileType`, `BusinessProfileBundleSid`, `VoiceIntegrityEnabled`, `VoiceIntegrityUseCase`, `VoiceIntegrityBundleSid` |
| Conference | `ConferenceSid`, `FriendlyName`, `MixerRegion`, `Tags`, `DetectedIssues`, `EndReason` |

For example, `CallScoreAnnotation=1,2` finds poorly rated calls.
Use `true` or `false` for flags, such as `SpamAnnotation=false`.
Read the [call summary search parameters](https://www.twilio.com/docs/voice/voice-insights/api/call/call-summaries-resource)
for the values supported by your account. Cross-account filters are unavailable.

## Quality feedback

Enable **Allow call annotation updates** in addition to quality reads to
change [annotations](https://www.twilio.com/docs/voice/voice-insights/api/call/call-annotation-resource).
Use **Call annotation → Read and review** on an ended channel. Leave fields blank
to omit them. Enter issue codes such as `echo,low_volume` or use `no_quality_issue`
alone. A score of 1 is bad and 5 is excellent. Use only a non-personal ticket
code and a short comment without personal data. An update changes the
provider's annotation and leaves measured values intact. Remote comments
and ticket codes are excluded from the displayed result.

## Export reports

!!! warning "Account-wide data"
    [Twilio Reports](https://www.twilio.com/docs/voice/voice-insights/api/reports-api)
    can cover calls outside Odoo. Do not use this API in workflows subject
    to HIPAA. Verify permission to process and export phone numbers first.

Enable **Allow Voice Insights reports**. Open **Voice Insights → Reports**
and create a job for the [account](https://www.twilio.com/docs/voice/voice-insights/api/reports-api/account-report-resource),
[inbound numbers](https://www.twilio.com/docs/voice/voice-insights/api/reports-api/inbound-phone-number-report-resource)
or [outbound numbers](https://www.twilio.com/docs/voice/voice-insights/api/reports-api/outbound-phone-number-report-resource).
Select the elapsed period. The default is seven days. Number reports allow
1 to 6,000 numbers. Account filters take one line per dimension.

| Dimension | Example |
|---|---|
| Call state | `call_state=completed,busy` |
| Direction | `call_direction=outbound` |
| Type | `call_type=carrier,sip,client` |
| Twilio regions | `twilio_regions=us1,ie1` |
| Origin | `caller_country_code=US,CA` |
| Destination | `callee_country_code=GB` |
| Silence | `silent=true` |

Record the approval, review and submit once. **Fetch report** checks that
job. An empty number result can be checked again. It does not confirm zero
calls. Check Twilio before ordering another report after an uncertain submission.
If Twilio rejects a report or an annotation, Connect shows the error code and
keeps your input for a correction.

![Voice Insights report in Ready state with JSON and CSV downloads](../images/insights-report.png)

*Check the report period and call count before downloading a file.*

Download JSON or the phone CSV summary as an administrator. The CSV prefixes
numbers with an apostrophe to keep international numbers as spreadsheet text.
Download access expires five days after submission. The hourly cleanup clears
the stored results and leaves job metadata. Earlier downloads and remote
reports are separate copies. Deleting the local job cannot delete those copies.
