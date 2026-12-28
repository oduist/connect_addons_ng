# Configuration & Usage

The Project bridge has **no settings of its own**. Once installed, it works
automatically. This page explains how the automatic linking behaves, the create
button, recordings, and the two shared settings that influence it.

## How tasks and projects are matched

Matching runs inside `connect.call.process_call_event()` — the hook every provider
calls for each call event — after the core has updated the call and
resolved its partner:

1. If the call already has a task or a project, or somebody removed the
   link, nothing happens (a manual choice is never overwritten).
2. A call started from a task or project links to that record. A private task is
   never linked automatically.
3. Otherwise, if the call has a **partner**, the module searches for that partner's
   most recent **open task** — a task whose kanban stage is **not folded** and
   whose state is not Done or Cancelled. Tasks of a project without stages also
   count as open. Task templates and private tasks without a stage are skipped. If found,
   it is attached to the call's `task` field.
4. If no open task exists, the module searches for that partner's most recent
   **project** and attaches it to the call's `project` field. Project templates are
   skipped.

When the called number belongs to a company, only records of that company and shared
records are matched. A record of another company cannot be linked to such a call.

A call therefore ends up with a `task` **or** a `project`, never both.

### Fields added to tasks and projects

Both `project.task` and `project.project` gain `connect_calls` (all linked calls),
the `connect_calls_count` shown on the **Calls** smart button, `recorded_calls`
(recordings whose call is linked here), and read-only `partner_phone` /
`partner_mobile` fields (related to the partner).

## Working with a linked call

On the **Connect call form**:

- The **Project** notebook page shows the linked task and project and an **Unlink**
  button (visible whenever either is set). Unlink clears **both** fields.
  Later events of the same call do not restore a link removed this way or by clearing
  the field.
- A **Task** stat button (tasks icon) opens the linked task, or — if none is linked
  yet — a new **New Task** form pre-filled with the caller as customer and a name
  like *"Call from &lt;caller&gt;"*, or *"Call to &lt;number&gt;"* for an outgoing call.
  The button is visible to Project users only.
  A brand-new task created this way is back-linked onto the call automatically (the
  call id travels in the form context and `project.task.create()` reads it).

The call list gains optional `Task` and `Project` columns (right of `Partner`).

On the **task** and **project** forms, a **Calls** smart button (phone icon) opens
all calls linked to that record.


## Recorded Calls

The module extends `connect.recording` with `task` and `project` fields. A
recording always follows its call's current link — the call's task if it has one,
otherwise the call's project. Both the task form and the project form show a
**Recorded Calls** notebook page listing those recordings (start time, caller,
called number, and an inline player). The page is visible to Connect users only.

## Call summaries

If the core OpenAI transcription/summarization feature is enabled and the shared
**Register Summary** setting (`connect.settings.register_summary`) is on, then when a
call gains a summary, that summary is posted to the linked **task** (or the project,
if there is no task) chatter automatically.

!!! info "Register Summary is a core setting"
    `register_summary` lives on the shared `connect.settings` record and governs
    summary posting for **all** Connect bridges, not just Project. Configure it under
    the Connect core settings.
