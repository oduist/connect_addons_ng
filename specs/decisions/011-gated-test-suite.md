# ADR-011: Gated Test Suite Architecture

## Status
Superseded by [ADR-145](145-colocated-module-tests.md)

## Context
This ADR previously described a private external test repository wired into the
addons tree. That design caused recurring branch and delivery friction.

## Superseded Decision
Do not use this architecture for current development. Tests now live directly
inside the owning Odoo module and are committed with the implementation they
verify. See [ADR-145](145-colocated-module-tests.md) for the active policy.
