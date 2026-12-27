# connect_freeswitch_website — Website Widgets for Working Schedules

## Module Info

- **Name:** Oduist Connect FreeSWITCH Website
- **Technical:** `connect_freeswitch_website`
- **Version:** 20.0.1.0.4
- **Depends:** `connect_freeswitch`, `website`
- **Application:** False
- **Auto-install:** False (explicit opt-in: it adds public endpoints)
- **License:** Business Source License 1.1

## Overview

Website snippets showing the working-schedule state of FreeSWITCH phone
numbers to site visitors (issue #57, [ADR-153](decisions/153-working-schedule.md)). This bridge owns the
`website` dependency for FreeSWITCH. Core `connect` owns the schedule
engine and `connect_freeswitch` owns routing.

Two snippets (group "content" in the website builder):

- **Phone Status** (`s_connect_phone_status`) — inline status for footers:
  phone number, 🟢/🔴 indicator and an optional "(available until 16:00)" /
  "(opens tomorrow 08:00)" suffix. Options: phone number, show time,
  `tel:` link on the number, web page linked from the indicator.
- **Phone Opening Hours** (`s_connect_phone_opening_hours`) — table of the
  effective opening hours for the next N days for contact pages. Options:
  phone number, days ahead (1–60), show holiday/special-day labels, long or
  short date format.

## Models (`models/number.py`)

The `connect.freeswitch.number` extension exposes `website_schedule_numbers()`
to website designers. The method returns only ids and phone numbers for
enabled schedules. The legacy `name` alias is retained for existing views.
The two former designer read grants are disabled on upgrade.

## Controllers (`controllers/main.py`)

Public, read-only, JSON responses; only numbers with `schedule_enabled` and
a schedule are exposed — anything else is a uniform 404. Rendering data is
read via sudo; dates and times are localized server-side (babel patterns via
`format_date`/`format_time`) in the website visitor's language
(`website=True` routes).

| Route | Purpose |
|---|---|
| `GET /freeswitch/schedule/status/<number_id>` | `{available, phone_number, status_text}` where `status_text` is a localized "available until …" / "opens at … / tomorrow … / <weekday> …" string built from `connect.schedule.get_status()`. Adjacent windows (shifts, midnight) are joined; `status_text` is empty when the line does not close within a week |
| `GET /freeswitch/schedule/opening_hours/<number_id>?days=N` | `{phone_number, days: [{date_short, date_long, hours, label, closed}]}` from `connect.schedule.get_day_data()`; `days` clamped to 1–60, default 10 |

## Frontend

- `static/src/snippets/` — public `Interaction`s
  (`public.interactions` registry, `web.assets_frontend`): fetch the JSON
  endpoint on start, replace the snippet placeholder with the rendered
  status line / hours table, restore the placeholder on cleanup. Snippet
  parameters are read from `data-*` attributes
  (`data-number-id`, `data-show-time`, `data-link-phone`, `data-link-page`,
  `data-days`, `data-show-labels`, `data-date-format`).
- `static/src/website_builder/` — builder options
  (`website-plugins` registry, `website.website_builder_assets` bundle):
  both options use a filtered `BuilderSelect` and store the selected id in
  `data-number-id`. Both inner blocks register in `snippet_content`.
  Phone status refreshes once per minute and restores the original content
  on removal. Dates a week or more away include the month and day.

## Tests

`tests/test_controllers.py` (HttpCase): available/unavailable status,
404 for numbers without a schedule and unknown ids, the `days`
clamping, all-closed calendars and holiday labels in opening hours.
