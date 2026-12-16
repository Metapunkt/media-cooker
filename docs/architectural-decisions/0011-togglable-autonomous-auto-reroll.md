# ADR 0011 — Togglable Autonomous Auto-Reroll (Max 2 Retries Before Director Escalation)

- **Status:** Accepted
- **Date:** 2026-12-16
- **Related PRDs:** `docs/product-requirements/PRD-PRE-PRESENT-REVIEW-GATE.md` (`REQ-REV-011`)

## Context

When Media Cooker's fail-closed pre-present reviewer holds a board (`C4`), still (`C5`), or take (`C7`), interrupting the director on every first-attempt defect wastes director attention when the steering agent can diagnose the flagged defect and apply a targeted fix strategy (adjusting blocking/camera, recipe/references, or prompt/negative). Conversely, unbounded autonomous retries burn GPU time and drift away from director intent, and some directors prefer immediate escalation on the first hold.

## Decision

1. **Togglable `auto_reroll` control (`Runtime` / `state.json`):**
   - Persisted per project in `.media-cooker/state.json` under `auto_reroll` (default `true`), togglable exclusively by the director via `api.auto_reroll(p, on, by)` (`cooker auto-reroll on|off`, MCP `auto_reroll`, and the Blender Studio Shot panel `Auto-reroll` toggle).
   - Exposed in `api.status(p)` as `auto_reroll` (`bool`) and `auto_reroll_max` (`2`).
2. **Bounded 2-reroll budget across boards (`block`/`C4`), stills (`C5`), and takes (`C7`):**
   - `guards.AUTO_REROLL_MAX = 2` and `guards.HOLD_STREAK_LIMIT = AUTO_REROLL_MAX + 1` (`3` = 1 initial failed run + 2 autonomous re-rolls).
   - `guards.reroll_status(project, unit, kind)` computes `{enabled, max_rerolls, used, remaining, hold_streak, held, should_reroll, present_failure_to_director}` and is attached as `report["auto_reroll"]` on finalized reviews (`review.after_generation` and `review.submit_agent_verdicts`).
   - **When `auto_reroll` is ON:** After a held review, while `remaining > 0`, `should_reroll` is `true` and `present_failure_to_director` is `false`. The steering agent applies its best targeted fix strategy (changed inputs, 1-seed verification for stills/takes) and re-rolls without presenting the intermediate failure to the director. Only after both re-rolls fail (`hold_streak >= 3`, `remaining == 0`) does `present_failure_to_director` flip to `true` and `guards.rounds()` block further runs until the director responds.
   - **When `auto_reroll` is OFF:** Any review hold immediately sets `should_reroll = false`, `present_failure_to_director = true`, and `guards.rounds()` blocks retrying until the director records a note/decision.
3. **Fail-closed and approval boundaries unchanged:**
   - `may_present` remains `false` on every held run, `may_approve` remains `false`, and blind retries with unchanged inputs remain refused.

## Consequences

- Directors are insulated from routine 1st/2nd-attempt generation defects when `auto_reroll` is on, while strictly capping autonomous retries at 2 per unit/stage before escalating.
- Directors can toggle immediate escalation on/off at any time from Blender Studio, CLI, or API.

## Enforcement

- `media_cooker/runtime.py` (`Runtime.auto_reroll`, `Runtime.set_auto_reroll`)
- `media_cooker/guards.py` (`AUTO_REROLL_MAX`, `HOLD_STREAK_LIMIT`, `reroll_status`, `rounds`, `record_run`, `clear_hold_streak`)
- `media_cooker/blocking.py` (`render` calls `guards.rounds(..., "block")`)
- `media_cooker/review.py` (`report["auto_reroll"]`, `fix_hint` escalation)
- `media_cooker/api.py`, `media_cooker/cli.py`, `media_cooker/mcp_server.py`, `blender/extensions/media_cooker/__init__.py`
- `tests/test_architecture_invariants.py` (`test_adr0011_togglable_auto_reroll_max_two_and_escalation`)
