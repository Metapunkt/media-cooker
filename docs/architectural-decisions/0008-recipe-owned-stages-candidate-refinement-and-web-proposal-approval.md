# ADR 0008: Recipe-Owned Pipeline Stages, Candidate Refinement, and IDE-Agnostic Proposal Approval

- **Status:** Accepted
- **Date:** 2026-12-12
- **Related PRDs:** `PRD-STILL-AND-TAKE-PIPELINE` (`REQ-PIPE-011`), `PRD-AGENT-SKILLS-AND-GOVERNANCE` (`REQ-GOV-011`)

## Context

During Shot 2.01 production under ADR 0006/0007, a steering agent hit a deadlock when the director rejected a two-stage composited still (`still_subject_pass`) and asked for a single-pass full-frame re-render using the rejected candidate as reference:

1. **`still_subject_pass` was locked on `shot.yaml` and always ran regardless of `still_recipe`.** Switching `still_recipe` via unlocked `shot_set` could not disable the Stage-2 matte paste.
2. **No generic candidate-refinement recipe primitive existed.** `still_from` only accepts a *C5-approved* still from another unit; project recipes could not dynamically stage an unapproved candidate still (`still_refine_from`) alongside the unit's cast reference and still LoRAs.
3. **`propose(...)` was prose-only with no IDE-agnostic approval path.** Even when an agent legitimately needed a locked shot-key or C1 baseline change, `propose(...)` could not carry a declarative patch or offer a human-verified approval flow without tying Media Cooker to a single IDE (e.g. Cursor-specific tool approval).

## Decision

1. **Recipe-owned pipeline topology (`subject_pass`):**
   - Project still recipes in `<project>/metaprompts/stills.yaml` may declare `subject_pass: false`. When `false`, `_effective_subject_pass(...)` disables Stage-2 `still_subject_pass` in both `adapters/still.py` and `preflight.py`, even if `shot.yaml` contains a locked `still_subject_pass` block.
   - Switching `still_recipe` via unlocked `shot_set` therefore lets any steering agent cleanly switch between multi-stage compositing and single-pass full-frame rendering without mutating locked keys or invalidating `C4`.
2. **Generic candidate-refinement & dynamic recipe image roles:**
   - Add unlocked `still_refine_from` to `VALID_STILL_TOP_KEYS` (Ring-2 shot content, not in `LOCKED_SHOT_KEYS`).
   - Project recipes support dynamic image roles `shot_field` (resolving a project-relative path from a shot field such as `still_refine_from`), `cast_ref` (resolving the unit's cast references using `face_visible`/`cast_ref`/`costume` rules), and `still_refs`, plus `use_cast_loras: true` and `{triggers}`/`{canon}` prompt slots.
3. **Structured, director-applicable proposals + IDE-agnostic localhost approval UI:**
   - `propose(...)` accepts an optional validated `patch` (`shot_set`, `shot_sets`, `recipe`).
   - `proposals.apply_proposal(project, id, by=...)` (also `api.proposal_apply` and `cooker proposals --apply <id>`) requires `is_direct_director(by)`, applies the declarative patch atomically, automatically re-stamps `C1` baseline (for `recipe`) or `C4` `shot_locked` (for locked `shot_set`), marks the proposal `accepted`, and invalidates any approval token.
   - `media_cooker/approval_web.py` runs a zero-dependency stdlib HTTP server bound strictly to `127.0.0.1` on an ephemeral port. When `propose(...)` is invoked via MCP, it mints a single-use token (stored SHA-256 hashed in `.media-cooker/approval_tokens.json`) and returns `approval_url` plus `cli_command`. Clicking the link works identically in Cursor, Claude Code, Codex, Zed, or a terminal; POST submission requires both the single-use token and a per-page CSRF nonce and executes as `director (web)`.

## Consequences

- Steering agents never deadlock on a locked `still_subject_pass` when switching to a single-pass or refinement recipe.
- Directors can approve and apply locked shot-key or C1 recipe proposals in one browser click from any IDE, without IDE-specific adapters and without weakening anti-bypass gates (`agent:*` and `director (via ...)` remain refused).

## Enforcement

- Code: `media_cooker/adapters/still.py`, `media_cooker/preflight.py`, `media_cooker/proposals.py`, `media_cooker/approval_web.py`, `media_cooker/api.py`, `media_cooker/mcp_server.py`, `media_cooker/cli.py`.
- Tests: `tests/test_architecture_invariants.py::TestArchitectureInvariants::test_adr0008_recipe_owned_stages_refine_and_web_proposal_approval`.
