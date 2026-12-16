# ADR 0009 — Autonomous Technical Steering, One-Click Checkpoint Web Approvals & Auto-Void Recovery

- **Status:** Accepted
- **Date:** 2026-12-12
- **Related:** ADR 0006, ADR 0008, `prop-7be1a415`

## Context
Once Media Cooker is cordoned behind MCP with a fail-closed reviewer, overly aggressive stop rules and CLI-only checkpoint resets created unnecessary friction for routine technical steering:
1. `hold_streak >= 2` halted iterative prompt/collar tuning after only two probes.
2. Transient ComfyUI black/flat NaN voids incremented `hold_streak` and asked the director to restart ComfyUI manually instead of freeing VRAM and retrying automatically.
3. Approving a proposal for a shot via the localhost web UI did not clear that shot's `hold_streak`, forcing a separate CLI command.
4. Checkpoint approvals (`C4`–`C7`) and stop-rule unlocks lacked a localhost `approval_url` affordance.

## Decision
1. **Autonomous probe budget (`guards.HOLD_STREAK_LIMIT = 5`):** Raise consecutive hold hard-stop from `2` to `5` (`quarantined_since >= 6` for `retrospective_required`), while keeping `PICK_AFTER = 8` as the hard ceiling.
2. **Voids are infrastructure glitches, not creative holds:** `guards.record_run(..., held=False, voided=True)` never increments `hold_streak`. In `adapters/still.py`, a Stage-1 black/flat void automatically calls `comfy.free(unload=True)` and falls back to 4-step bf16 Lightning (`lightning=True, steps=4, cfg=1.0`) when `not lightning` (immune to bare-fp8 NaN) before voiding.
3. **Autonomous technical steering knobs vs structural Ring-2 locks:** `decisions.LOCKED_SHOT_KEYS` keeps structural pipeline/style keys (`still_workflow`, `still_size`, `still_subject_pass`, `still_style`, `still_style_insert`) director-locked, while unlocking routine technical steering knobs (`still_lightning`, `still_steps`, `still_cfg`, `still_denoise`, `still_lora_strength`, `still_cast_ref`) for autonomous `shot_set` tuning (including shot-level overrides on top of `still_recipe` defaults). `skills/cooker-diagnose/SKILL.md` documents the bare-fp8 NaN, reference-contradiction, and prop-enumeration diagnostic playbooks.
4. **Proposal approval auto-clears shot `hold_streak`:** `proposals.apply_proposal(...)` calls `guards.clear_hold_streak(...)` on any shot targeted by the proposal or its `shot_set`/`shot_sets` patch.
5. **One-click localhost `approval_url` for checkpoints & stop-rule resets:**
   - `approval_web.py` adds `/decision/<decision_id>?token=...` (single-use token + CSRF nonce, executing as `director (web)` and clearing `hold_streak` on the target shot).
   - `api.request_approval(...)` and MCP tool `request_approval(...)` issue one-click `approval_url`s for `C4`–`C7` approvals and `verdict="note"` unlocks.
   - MCP `submit(...)` catches `GateError` and returns a structured `{"status": "blocked", "error": ..., "approval_url": ..., "cli_command": ...}` payload instead of an opaque error.
6. **MCP C7 review parity, structured errors & `conform` (`prop-1fba1e0e`):**
   - `api.review_inspect(...)` reads `agent_review_requests` (returning full `items[]` with `images`, `required_schema`, and `instructions` for both `C5` stills and `C7` takes).
   - MCP `review_verdict`, `decide`, `shot_set`, `submit`, and `conform` return structured error payloads (`{"status": "error", "error": ...}`) instead of opaque tool exceptions.
   - `conform` is exposed both via `submit(kind="conform", target=<shot>)` and as a dedicated `conform` MCP tool.
   - `review.py` treats `still_refine_from` as satisfying `require_still_refs_or_prompt_groups` taste checks on single-image surgical edits.
   - Every MCP tool in `mcp_server.py` (`build_server()`) declares explicit MCP `ToolAnnotations` (`title`, `readOnlyHint`, `destructiveHint=False`, `idempotentHint`, `openWorldHint=False`) so MCP clients do not fall back to MCP's `destructiveHint=True` / `openWorldHint=True` defaults on read-only inspection or local pipeline tools.

## Consequences
- Creative gates (`C1`–`C7`, paid nodes/downloads) remain strictly director-owned, while routine steering and ComfyUI void recovery proceed without director interruption.
- Whenever a real director gate is hit, the agent always surfaces a one-click localhost `approval_url` rather than asking the director to paste CLI commands.
