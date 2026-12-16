# 0004 — Fail-closed pre-present reviewer, agent handoff, and declarative checks

- **Status:** Accepted (consolidates and supersedes Seam Allowance `ADR-025` for Media Cooker core)
- **Date:** 2026-12-10
- **Area:** quality gates / review harness

## Context

Seam Allowance `ADR-025` introduced `cooker review --present` and taste memory, but real
production failures exposed critical gaps:

1. **Fail-open behavior & weak local vision:** Reviewer defaulted off, treated missing or
   errored vision as `unsure` (allowing presentation), and relied on local Ollama models
   that missed garbled anatomy, wrong costumes, and broken props.
2. **Self-approval & provenance leaks:** Agents could pass `--as director` or modify stills
   outside Cooker without detection, or present failing files left alongside passing ones.
3. **Monolithic, project-coupled `review.py`:** `review.py` grew to 2,740 lines by mixing
   generic deterministic checks with Seam Allowance-specific regexes (`outfitter`, `iya`,
   `abeokuta`), hardcoded thresholds, and inline vision prompts.
4. **Inadequate subject comparison:** Full-frame thumbnails hid cast silhouette and costume
   mismatches (e.g., thin 3D proxy paint-overs passing global MAD checks).

## Decision

### 1. Fail-closed gate ON by default
- `reviewer` defaults **ON** (`only director` may turn it off).
- Every candidate starts unverified. Missing, errored, or unparsed vision fails closed
  (`may_present=false`, `action: hold`).
- `may_approve` is always `false` for reviewers and agents. Direct director approval is
  enforced via runtime actor checks; C4 board previews are hash-locked and archived under
  `blocking/_history/` before overwrite.

### 2. Provider-agnostic vision routing & steering-agent handoff (`vision.py`)
- `auto` fallback chain:
  1. Steering vision-capable agent (`agent_vision` enabled or `COOKER_AGENT_VISION=1`) →
     returns `action: inspect_required` (`may_present=false`, exit code 6) with exact
     full-res inspection packet paths (`board`, `candidate`, `preserve_crop`,
     `subject_compare`, `cast_ref_look`, or C7 5-frame strip).
  2. Configured API vision model (`openai` / `anthropic` / `gemini` when key is set).
  3. Configured local Ollama vision model.
  4. Fail closed (`hold`).
- Steering-agent verdicts are submitted via `cooker review <shot> --verdict <json|@file>`
  (or MCP `review_inspect` → `review_verdict`), bound to each candidate's SHA-256, and
  schema-validated (non-empty literal observation notes, all booleans, split
  `character_likeness_ok` and `costume_match_ok` whenever a cast ref exists, and every
  shot `still_checks` answer).

### 3. Deterministic primitives + declarative project rubrics (Synesyn ADR 0006 style)
- Core deterministic checks in `media_cooker` remain strictly project-agnostic:
  - SHA-256 provenance verification (`guards.py`), void detection, latest ≤4 batch cap.
  - Global + tile-median board MAD, layout correlation, subject-region proxy MAD, and
    automatic 1:1 `[LOCKED CAST REF | BOARD PROXY | CANDIDATE]` comparison strips.
  - `face_visible: false` face detector lock (stills and all 5 take strip frames).
  - Color-keyed preserve matte IoU, shift-registered paste match, and perimeter seam check
    (matte hex color and thresholds configurable per project/shot).
  - Failing candidates are quarantined to `_failed_gate/`; held runs move to `_hold/` and
    enforce a 1-seed probe (`--seeds <N>`) and a 2-consecutive-hold stop rule.
- Project-specific taste-theme matchers, canon prop invariants, vision rubric addenda, and
  threshold overrides are declared in `<project>/metaprompts/review.yaml` (or `project.yaml`
  `review:`) — never hardcoded in `review.py`.

## Consequences

- Positive: No unverified, tampered, proxy-copied, or defect-flagged candidate can pass
  the automated floor.
- Positive: Adding project-specific review rules (e.g., Seam Allowance's Outfitter or
  Iya Àgbà rules) is a declarative YAML edit, not a `review.py` code change.
- Positive: Steering-agent vision inspection replaces weak local models without bypassing
  structured, auditable gate records.
- Trade-off: Every hold requires explicit diagnosis and 1-seed verification, intentionally
  trading raw seed volume for higher signal per GPU run.
