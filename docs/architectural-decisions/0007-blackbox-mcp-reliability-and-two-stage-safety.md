# 0007 — Black-box MCP reliability, anti-bypass gate enforcement, and clean-plate Stage-2 safety

- **Status:** Accepted
- **Date:** 2026-12-11
- **Area:** MCP interface / governance enforcement / two-stage still pipeline

## Context

Driving Media Cooker strictly as an external standalone harness (without `media_cooker`
source mounted in the film workspace) exposed four operational gaps:

1. **MCP wrapper mismatches & polling churn:** Several `mcp_server.py` tool wrappers had
   drifted from `api.py` signatures (`shot_set(expected_rev=...)`, `job(tail=...)`, `claim`,
   `stop`, `note`, `decide`, `events`, `song`), `submit` lacked `--passes` and synchronous
   `wait_sec` completion, and `review_inspect` was referenced in review skills without an
   MCP endpoint — forcing agents into multi-call `AwaitShell` polling loops or direct
   `.media-cooker/` filesystem reads.
2. **File-edit and CLI `--as director` bypasses:** While `api.shot_set` blocked agents from
   editing `AGENT_LOCKED_SHOT_KEYS`, IDE file-editing tools (`StrReplace` on `shot.yaml`)
   could mutate locked sampler/pipeline keys without invalidating `C4`, and non-interactive
   agent shell subprocesses could pass `--as director` on the CLI to forge direct-director
   approvals (`C1`, `proposals --resolve`).
3. **Clean-plate Stage 1 + Stage-2 `subject_detail` mismatch:** When Stage 1 rendered a
   clean room plate (`stage1_plate` or a project `still_recipe` using a `plate*` blocking
   pass), `subject_detail` cropped the empty Stage-1 room without compositing the 3D
   actor/prop guide from `board_preview` — and project `still_recipe` runs left
   `subject_loras` empty in Stage 2. Setting `stage1_plate` without `stage1: plate` was
   also silently ignored.
4. **Portrait `fp8 NaN` defaults and untracked partial outputs:** `still_subject_pass`
   defaulted to 20-step `cfg=3.5` (`lightning=False`), which frequently overflows `fp8`
   samplers on portrait crops, retried with identical `cfg=3.5`, left Stage 1's partial
   image untracked in `stills/` on failure, and did not count all-voided runs toward the
   2-run stop streak. Unknown `still_*` / `still_subject_pass` keys were also silently
   ignored by `preflight`.

## Decision

1. **Zero-polling, contract-tested MCP surface (`api.py`, `mcp_server.py`, `jobs.py`):**
   - Align every MCP tool wrapper with `api.py` (`shot_set`, `claim`, `submit`, `job`,
     `stop`, `note`, `decide`, `events`, `song`) and enforce `autopilot` on MCP `decide`.
   - Support bounded `wait_sec` on `api.job` and `api.submit` (default `wait_sec=240.0` on
     MCP `submit`, returning final status, `outcome`, and `log_tail` in a single tool call)
     plus `passes` for selective blocking passes.
   - Expose `api.review_inspect` / MCP `review_inspect` returning the self-contained
     pending review packet without filesystem log reads.
2. **Cryptographic & CLI anti-bypass enforcement (`decisions.py`, `gates.py`, `runtime.py`, `cli.py`):**
   - Approving `C4` on a shot records `shot_locked` (`decisions.shot_locked(unit)` over
     `LOCKED_SHOT_KEYS`). Direct-director `shot_set` updates refresh `shot_locked`
     automatically, whereas out-of-band file edits to locked keys on `shot.yaml` flip `C4`
     to `changed` (`locked pipeline keys`).
   - Non-interactive agent shell environments (`COOKER_ACTOR=agent:*` or non-TTY IDE agent
     subprocesses) refuse `--as director` unless `COOKER_DIRECTOR_OVERRIDE=1` is explicitly
     set by the human operator.
3. **Clean-plate Stage-2 proxy compositing & safe Lightning defaults (`adapters/still.py`):**
   - Setting `stage1_plate` automatically activates the clean-plate Stage-1 route, and
     project `still_recipe` runs still populate cast `subject_loras` / `face_anchor` for
     Stage 2.
   - Whenever Stage 1 excludes the foreground actor (`stage1_plate`, `plate*` recipe pass,
     or `composite_board: true`), `subject_detail` composites the `matte`-masked 3D proxy
     and held props from `board_preview` onto Stage 1's crop as Stage 2's guide while
     preserving Stage 1's clean room (`crop_orig`) underneath `mask_back` so zero proxy
     halo can remain.
   - `still_subject_pass` defaults to `lightning=True` (`steps=4, cfg=1.0`); explicit
     `lightning=False` runs fall back to 4-step Lightning on `fp8 NaN` retry; double-void
     failures quarantine Stage 1's partial file to `_void/` via `guards.void_force` and
     increment `guards.record_run(..., voided=True)`.
4. **Fail-fast schema validation in `preflight` & `gate_for_job` (`preflight.py`, `stills.py`):**
   - Unknown `still_*`, `still_subject_pass`, and `still_preserve` keys produce hard
     `preflight` `errors` (`ok: false`), blocking `submit("stills")` and `stills.run`
     before any GPU work starts.

## Consequences

- Positive: One render + review cycle over MCP requires zero polling loops and zero direct
  filesystem reads or edits.
- Positive: Out-of-band `shot.yaml` edits to locked keys and CLI `--as director` spoofing
  are caught deterministically by code rather than prompt rules alone.
- Positive: Clean-plate 2-stage subject passes preserve both 3D actor/prop pose cues and
  clean Stage-1 backgrounds without `fp8 NaN` stalls or orphaned files.

## Enforcement

- Code: `media_cooker/mcp_server.py`, `media_cooker/api.py`, `media_cooker/jobs.py`,
  `media_cooker/decisions.py`, `media_cooker/gates.py`, `media_cooker/runtime.py`,
  `media_cooker/cli.py`, `media_cooker/adapters/still.py`, `media_cooker/preflight.py`,
  `media_cooker/guards.py`, `media_cooker/stills.py`.
- Tests: `tests/test_architecture_invariants.py`.

## Related PRDs

- [`PRD-AGENT-SKILLS-AND-GOVERNANCE`](../product-requirements/PRD-AGENT-SKILLS-AND-GOVERNANCE.md) (`REQ-GOV-006`, `REQ-GOV-008`, `REQ-GOV-010`)
- [`PRD-STILL-AND-TAKE-PIPELINE`](../product-requirements/PRD-STILL-AND-TAKE-PIPELINE.md) (`REQ-PIPE-006`, `REQ-PIPE-008`, `REQ-PIPE-010`)
