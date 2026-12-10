# Media Cooker Product Requirements

Product requirement documents define who a capability serves, which problem it
addresses, what outcome it must produce, its scope, and how success is observed.
Read [`../SYSTEM_MAP.md`](../SYSTEM_MAP.md) for the full documentation hierarchy.

PRDs are a thin intent layer. They link to ADRs, `DESIGN.md`, `HOWTO.md`, `skills/`,
and executable tests in `tests/` instead of duplicating implementation details.

## Product flows

| ID | Product flow | Status | Last reviewed |
| --- | --- | --- | --- |
| [PRD-STILL-AND-TAKE-PIPELINE](PRD-STILL-AND-TAKE-PIPELINE.md) | Fixed still & take generation pipeline with project metaprompts and recipes | Implementing | 2026-12-10 |
| [PRD-PRE-PRESENT-REVIEW-GATE](PRD-PRE-PRESENT-REVIEW-GATE.md) | Fail-closed pre-present review gate and steering-agent vision handoff | Implementing | 2026-12-10 |
| [PRD-AGENT-SKILLS-AND-GOVERNANCE](PRD-AGENT-SKILLS-AND-GOVERNANCE.md) | Composable agent skills and consistent ADR/PRD governance | Implementing | 2026-12-10 |

## Lifecycle & Rules

- **Draft → Review → Approved → Implementing → Shipped → Superseded.**
- Every requirement has a stable `REQ-*` ID mapped to automated tests in `tests/`.
- Update the relevant PRD whenever an accepted ADR changes user-visible behavior,
  interfaces, or acceptance criteria (`skills/record-decision/SKILL.md`).
- Use [`_template.md`](_template.md) for new PRDs.
