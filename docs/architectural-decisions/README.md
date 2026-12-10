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

## Historical lineage

Media Cooker originated inside its first film project (*Seam Allowance*), where early
kit decisions were recorded in `seam_allowance/production/decisions/ADR-023` through
`ADR-025`. Those records remain as historical provenance for that project; all
pipeline-wide decisions for `media_cooker` live here from 2026-12-10 onward.
