# Record Decision (ADR + PRD Governance)

Follow this checklist whenever an architectural decision is made, a pipeline invariant changes, or a new capability/gate is added to Media Cooker. Governed by `docs/SYSTEM_MAP.md` and `docs/architectural-decisions/0001-documentation-governance-and-prds.md`.

## Mandatory 5-Step Protocol

1. **Record the ADR (append-only):**
   - Pick the next sequential four-digit number under `docs/architectural-decisions/NNNN-kebab-title.md`.
   - Include: `Status`, `Date`, `Context`, `Decision`, `Consequences`, `Enforcement` (concrete code + test paths), and `Related PRDs`.
   - Add the entry to `docs/architectural-decisions/README.md`.
   - Never silently edit an accepted historical ADR to say the opposite; supersede it with a new ADR that links back to the original.
2. **Update the affected PRD(s):**
   - Locate the owning PRD in `docs/product-requirements/` (`PRD-STILL-AND-TAKE-PIPELINE.md`, `PRD-PRE-PRESENT-REVIEW-GATE.md`, `PRD-AGENT-SKILLS-AND-GOVERNANCE.md`, or create a new PRD from `_template.md` and index it in `docs/product-requirements/README.md`).
   - Add or update stable requirement IDs (`REQ-<DOMAIN>-NNN`) with clear acceptance criteria and linked test names.
3. **Update `docs/SYSTEM_MAP.md`:**
   - If the decision introduces or modifies a system invariant, layer boundary, or document ownership rule, update `docs/SYSTEM_MAP.md` immediately.
4. **Sync Skills & Operator Docs:**
   - Update any affected `skills/*/SKILL.md`, `DESIGN.md`, or `HOWTO.md` so instructions never contradict the ADRs or code.
   - Keep all skills and engine code 100% project-agnostic (ADR 0002).
5. **Enforce in Automated Tests:**
   - Add or update regression tests in `tests/test_architecture_invariants.py` (or the relevant unit test file) so any future regression fails CI immediately.
   - Run the full test suite (`unittest discover tests`) before finishing.

## Rules

- Do not leave architectural conclusions only in chat transcripts or commit messages.
- Do not mix film-project canon decisions into `media_cooker/docs/`; film-specific decisions belong in `<project>/decisions.log` or the project's own decision folder.
