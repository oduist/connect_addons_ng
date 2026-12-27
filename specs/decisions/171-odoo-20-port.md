# 171 — Odoo 20 port: unified ir.access, typed config parameters, schedule-owned timezone

## Problem

Odoo 20 (series `20.0`) breaks four APIs the suite relies on:

1. `ir.model.access` and `ir.rule` were merged into a single `ir.access`
   model (`operation` = subset of `crud`, optional `domain`; a group access
   is a *permission* unioned with the user's other accesses, a group-less
   access is a *restriction* intersected with them).
2. `ir.config_parameter.get_param()/set_param()` were replaced by typed
   accessors (`get_str`, `set_str`, …).
3. `Registry.clear_cache()` was removed; the replacement is
   `env.transaction.invalidate_ormcache()`.
4. `resource.calendar` lost its `tz` field (calendars became
   timezone-agnostic; timezone now lives on the resource/company).

## Decision

**Security.** Use `ir.access` on this branch. See [core permissions](../../connect/security/ir.access.csv). Conversion rules:

- old ACL → `ir.access` with `operation` letters from the `perm_*` flags;
- an `ir.rule` whose domain is `[(1,'=',1)]` is dropped — under union
  semantics the group's plain access already grants everything, so the
  "admin/webhook sees all" opener rules are redundant;
- an `ir.rule` with a real domain (user sees own records) is folded into
  the same group's access record as its `domain` field. This is only
  equivalent when the ACL's operations are a subset of the rule's — the
  converter asserted that, and it holds everywhere in the suite.

**Python APIs.** Use the [system parameter helpers](../../connect/system_parameters.py)
for typed configuration access. Invalidate ORM caches with
`env.transaction.invalidate_ormcache()` where appropriate.

**Schedule timezone.** On ≥ 20, `connect.schedule.tz` is an owned, required
Selection (default: user tz) instead of a related field onto the calendar;
`_get_tz()` and `connect_freeswitch_website` read `schedule.tz`, which
behaves identically on every series. Admins now pick the timezone on the
schedule form on Odoo 20 — there is nowhere else to inherit it from.

## Rejected

- Emitting converted rules as separate `ir.access` records next to the
  ACLs: under 20's union semantics the domain-less ACL access would win,
  silently widening user access — the rules must be *folded*, not copied.


## Owl 3 frontend port (amendment, 2026-10-04)

Odoo 20 ships Owl 3 (3.0.0-alpha.49). Three breaks hit every connect
widget; JS/XML assets may differ per series, so the 20.0 branch carries
the Owl 3 form with no cross-version shims:

- `useState` is gone → `this.state = proxy({...})`.
- `useRef("name")` + `t-ref="name"` + `.el` are gone →
  `this.fooRef = signal.ref()`, `t-ref="this.fooRef"`, read via
  `this.fooRef()`.
- `static props`/`defaultProps` throw (Odoo's owl2→3 layer) →
  `props = useProps({...})` with `t` schemas; `standardFieldProps` is
  already a `t` schema in Odoo 20 so spreads keep working.
- Template expressions no longer resolve bare component members (the
  render context only exposes `this`): every `state.x`, `props.x` and
  bare handler name in the 43 Owl templates got a `this.` prefix, and the
  Owl 2 `and`/`or`/`not` word-operators became `&&`/`||`/`!`.
- `t-model` now requires a signal → the two dial inputs use
  `t-att-value` + `t-on-input` instead.
- `useEffect` (Owl 2 deps signature) → `useLayoutEffect` from the
  compatibility layer.
- `web.FormPhoneField` no longer exists; the per-provider phone-field
  template inheritances were replaced by extending the new
  `PhoneField.actionButtons` getter (the standard Call button is routed
  through `connect.settings.originate_call`; Twilio/Infobip/Telnyx append
  their WhatsApp buttons). Telnyx installs a `PhoneField` subclass as the
  `phone` field component, so its device choice stays above the other
  providers' patches in any load order. The old `phone_field.xml` files are kept empty
  so manifests stay aligned.
- Odoo 20 loads no FontAwesome styles, and view buttons print an unknown
  icon name as text. Telnyx and Twilio addons use the names from `web/icons.py`:
  `<i class="oi" data-icon="phone"/>` and `icon="phone"`, converted with the
  mapping in `odoo/upgrade_code`. Their icon tests check every name and class
  against the loaded styles.

## Consequences

Follow the [current branch policy](../../AGENTS.md#versions-and-ports) for equivalent behavior on other series. `connect_vonage` (pre-ADR-031, uninstallable) and the two
Enterprise-helpdesk modules were not exercised by the 20.0 install test.
