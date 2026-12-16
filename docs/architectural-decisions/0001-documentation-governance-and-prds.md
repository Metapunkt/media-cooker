# 0001 — Documentation governance, ADRs, and flow-level PRDs

- **Status:** Accepted
- **Date:** 2026-12-10
- **Area:** documentation / governance

## Context

Media Cooker was extracted from its first production (*Seam Allowance*), leaving
pipeline-wide ADRs (`ADR-023`–`ADR-025`) inside a single film project's folder while
`media_cooker` itself had no ADR directory, no PRD layer, and no consistent update
protocol. During rapid iteration on difficult shots, engine code was modified repeatedly
without updating specs, ADRs, or product requirements — causing old guarantees to regress
and leaving no clear source of truth for what the harness must uphold.

## Options considered

1. **Keep ADRs inside the active film project (`seam_allowance/production/decisions/`).**
   Mixes project-specific creative locks with multi-project engine architecture and makes
   `media_cooker` non-self-contained.
2. **Rely only on `DESIGN.md` and `LESSONS.md`.**
   Lacks append-only decision rationale, testable product-level `REQ-*` IDs, and an
   enforceable update procedure.
3. **Adopt a dedicated `docs/` governance structure with `SYSTEM_MAP.md`, append-only ADRs,
   thin flow-level PRDs, and a `record-decision` skill** (modeled on Synesyn ADR 0007).

## Decision

Option 3.

- `docs/SYSTEM_MAP.md` defines repository topology, document ownership, and the mandatory
  update protocol.
- `docs/architectural-decisions/` owns append-only pipeline-wide ADRs (`0001` onward).
- `docs/product-requirements/` owns thin flow-level PRDs with stable `REQ-*` IDs linked
  to ADRs and automated tests in `tests/`.
- `skills/record-decision/SKILL.md` operationalizes the update process so every
  architectural or contract change updates ADR + PRD + tests together.
- Historical project ADRs in `seam_allowance/production/decisions/ADR-023..025` remain
  intact as provenance, with cross-references to `media_cooker/docs/architectural-decisions/`.

## Consequences

- Positive: Every architectural invariant has one authoritative record, testable `REQ-*`
  coverage, and a repeatable update checklist that prevents silent regression.
- Positive: `media_cooker` becomes self-contained as a multi-project toolkit.
- Trade-off: Architectural changes require a short ADR/PRD update step before or alongside
  implementation.
