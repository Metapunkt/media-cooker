# Media Cooker Architectural Decision Records (ADRs)

This directory is the append-only record of pipeline-wide architectural and design
decisions for **Media Cooker**. ADRs explain **why** the harness has its boundaries.
Product intent lives in [`../product-requirements/`](../product-requirements/README.md),
normative technical design lives in [`../../DESIGN.md`](../../DESIGN.md), and
project-specific creative decisions live inside each project's own `decisions/` or
`decisions.log`.

New entries follow the `record-decision` skill (`skills/record-decision/SKILL.md`).
To reverse a decision, add a new ADR and mark the old one `Superseded by NNNN` —
never silently rewrite history.

| # | Title | Status | Date |
| --- | --- | --- | --- |
| [0001](0001-documentation-governance-and-prds.md) | Documentation governance, ADRs, and flow-level PRDs | Accepted | 2026-12-10 |
| [0002](0002-project-agnostic-pipeline-and-explicit-opt-in.md) | Project-agnostic pipeline and explicit feature opt-in | Accepted | 2026-12-10 |
| [0003](0003-project-metaprompting-and-versioned-recipes.md) | Project-owned metaprompting and versioned workflow recipes | Accepted | 2026-12-10 |
| [0004](0004-fail-closed-reviewer-and-declarative-checks.md) | Fail-closed pre-present reviewer, agent handoff, and declarative checks | Accepted | 2026-12-10 |
| [0005](0005-composable-skills-over-adhoc-scripts.md) | Composable procedural skills over ad-hoc per-task scripts | Accepted | 2026-12-10 |
| [0006](0006-standalone-core-peer-interfaces-and-deterministic-baseline.md) | Standalone core, peer interfaces, and deterministic baseline with proposal-gated evolution | Accepted | 2026-12-10 |
| [0007](0007-blackbox-mcp-reliability-and-two-stage-safety.md) | Black-box MCP reliability, anti-bypass gate enforcement, and clean-plate Stage-2 safety | Accepted | 2026-12-11 |
| [0008](0008-recipe-owned-stages-candidate-refinement-and-web-proposal-approval.md) | Recipe-owned pipeline stages, candidate refinement, and IDE-agnostic proposal approval | Accepted | 2026-12-12 |
| [0009](0009-autonomous-steering-checkpoint-web-approvals-and-void-recovery.md) | Autonomous technical steering, one-click checkpoint web approvals, and auto-void recovery | Accepted | 2026-12-12 |
| [0010](0010-decoupled-identity-costume-face-detail-guard-and-scoped-taste.md) | Decoupled identity/costume slots, opt-in guarded face detail, and shot-scoped taste themes | Accepted | 2026-12-15 |
| [0011](0011-togglable-autonomous-auto-reroll.md) | Togglable autonomous auto-reroll (max 2 retries before director escalation) | Accepted | 2026-12-16 |

## Historical lineage

Media Cooker originated inside its first film project (*Seam Allowance*), where early
kit decisions were recorded in `seam_allowance/production/decisions/ADR-023` through
`ADR-025`. Those records remain as historical provenance for that project; all
pipeline-wide decisions for `media_cooker` live here from 2026-12-10 onward.
