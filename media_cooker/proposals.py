"""Proposal inbox for controlled evolution without runtime baseline drift (ADR 0006 / ADR 0008).

Agents driving shot production never edit `media_cooker/`, `skills/`, `metaprompts/`, or
`recipes/` mid-shot. When repeated custom scripting is needed, a skill/recipe underperforms,
or a locked shot/baseline change is required, agents record a structured proposal in
`<project>/.media-cooker/proposals.jsonl` (optionally carrying a declarative `patch`) and
present the director with an IDE-agnostic approval link or CLI command.
"""
from __future__ import annotations

import hashlib
import hmac
import io
import json
import secrets
import uuid
from pathlib import Path

from . import decisions, guards
from .runtime import ClaimError, Runtime, is_direct_director, now

KINDS = ("primitive", "harness_primitive", "skill", "metaprompt", "recipe", "canon")
STATUSES = ("open", "accepted", "deferred", "dismissed", "rejected")
_PATCH_KEYS = frozenset({"shot_set", "shot_sets", "recipe"})


def _path(project) -> Path:
    p = project.root / ".media-cooker" / "proposals.jsonl"
    p.parent.mkdir(parents=True, exist_ok=True)
    return p


def _tokens_path(project) -> Path:
    p = project.root / ".media-cooker" / "approval_tokens.json"
    p.parent.mkdir(parents=True, exist_ok=True)
    return p


def _read_tokens(project) -> dict:
    p = _tokens_path(project)
    if not p.is_file():
        return {}
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _write_tokens(project, data: dict) -> None:
    p = _tokens_path(project)
    tmp = p.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(data, indent=1, sort_keys=True) + "\n", encoding="utf-8", newline="\n")
    tmp.replace(p)


def issue_token(project, proposal_id: str) -> str:
    """Issue a single-use approval token for `proposal_id` (stored hashed on disk)."""
    tok = secrets.token_urlsafe(24)
    digest = hashlib.sha256(tok.encode()).hexdigest()
    rt = Runtime(project)
    with rt.lock():
        tokens = _read_tokens(project)
        tokens[proposal_id] = {"sha256": digest, "issued_at": now()}
        _write_tokens(project, tokens)
    return tok


def verify_token(project, proposal_id: str, token: str) -> bool:
    """Constant-time verification of a single-use approval token."""
    if not proposal_id or not token:
        return False
    entry = _read_tokens(project).get(proposal_id)
    if not isinstance(entry, dict) or not entry.get("sha256"):
        return False
    got = hashlib.sha256(str(token).encode()).hexdigest()
    return hmac.compare_digest(str(entry["sha256"]), got)


def revoke_token(project, proposal_id: str) -> None:
    """Invalidate any stored approval token for `proposal_id`."""
    rt = Runtime(project)
    with rt.lock():
        tokens = _read_tokens(project)
        if proposal_id in tokens:
            tokens.pop(proposal_id, None)
            _write_tokens(project, tokens)


def validate_patch(patch: dict | None) -> dict | None:
    """Validate an optional declarative proposal patch (`shot_set`, `shot_sets`, `recipe`)."""
    if patch is None:
        return None
    if not isinstance(patch, dict) or not patch:
        raise ValueError("proposal patch must be a non-empty object")
    unknown = set(patch.keys()) - _PATCH_KEYS
    if unknown:
        raise ValueError(f"unknown proposal patch key(s): {sorted(unknown)} (allowed: {sorted(_PATCH_KEYS)})")
    out: dict = {}
    if "shot_set" in patch:
        ss = patch["shot_set"]
        if not isinstance(ss, dict) or not str(ss.get("shot") or "").strip() or not str(ss.get("key") or "").strip() or "value" not in ss:
            raise ValueError("patch.shot_set requires {'shot', 'key', 'value'}")
        out["shot_set"] = {"shot": str(ss["shot"]).strip(), "key": str(ss["key"]).strip(), "value": ss["value"]}
    if "shot_sets" in patch:
        items = patch["shot_sets"]
        if not isinstance(items, list) or not items:
            raise ValueError("patch.shot_sets must be a non-empty list of {'shot', 'key', 'value'}")
        cleaned = []
        for idx, ss in enumerate(items):
            if not isinstance(ss, dict) or not str(ss.get("shot") or "").strip() or not str(ss.get("key") or "").strip() or "value" not in ss:
                raise ValueError(f"patch.shot_sets[{idx}] requires {{'shot', 'key', 'value'}}")
            cleaned.append({"shot": str(ss["shot"]).strip(), "key": str(ss["key"]).strip(), "value": ss["value"]})
        out["shot_sets"] = cleaned
    if "recipe" in patch:
        rc = patch["recipe"]
        if not isinstance(rc, dict) or not str(rc.get("name") or "").strip() or not isinstance(rc.get("spec"), dict):
            raise ValueError("patch.recipe requires {'name': <str>, 'spec': <dict>}")
        out["recipe"] = {"name": str(rc["name"]).strip(), "spec": dict(rc["spec"])}
    return out


def list_proposals(project, *, status: str | None = None) -> list[dict]:
    path = _path(project)
    if not path.is_file():
        return []
    by_id: dict[str, dict] = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        try:
            row = json.loads(line)
        except json.JSONDecodeError:
            continue
        pid = row.get("id")
        if pid:
            by_id[pid] = row
    rows = list(by_id.values())
    if status:
        rows = [r for r in rows if r.get("status") == status]
    return rows


def get_proposal(project, proposal_id: str) -> dict | None:
    for row in list_proposals(project):
        if row.get("id") == proposal_id:
            return row
    return None


def propose(
    project,
    kind: str,
    summary: str,
    *,
    target: str = "",
    shot: str | None = None,
    evidence: list[str] | str | None = None,
    patch: dict | None = None,
    by: str = "agent",
) -> dict:
    k = str(kind or "").strip().lower()
    if k not in KINDS:
        raise ValueError(f"proposal kind must be one of {KINDS}, got {kind!r}")
    if k == "harness_primitive":
        k = "primitive"
    s = " ".join(str(summary or "").split())
    if len(s) < 10:
        raise ValueError("proposal summary must be at least 10 characters")
    if isinstance(evidence, str):
        ev = [evidence.strip()] if evidence.strip() else []
    elif isinstance(evidence, (list, tuple)):
        ev = [str(x).strip() for x in evidence if str(x).strip()]
    else:
        ev = []
    clean_patch = validate_patch(patch)
    rt = Runtime(project)
    rec = {
        "id": f"prop-{uuid.uuid4().hex[:8]}",
        "time": now(),
        "by": by,
        "kind": k,
        "target": str(target or "").strip(),
        "shot": str(shot).strip() if shot else None,
        "summary": s,
        "evidence": ev,
        "status": "open",
    }
    if clean_patch is not None:
        rec["patch"] = clean_patch
    with rt.lock():
        with open(_path(project), "a", encoding="utf-8", newline="\n") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    rt.emit("proposal", by, id=rec["id"], proposal_kind=k, shot=rec["shot"], summary=s[:160])
    return rec


def resolve(
    project,
    proposal_id: str,
    status: str,
    *,
    note: str = "",
    by: str = "director",
    extra: dict | None = None,
) -> dict:
    if not is_direct_director(by):
        raise ClaimError("only the director/developer can accept, defer, or dismiss baseline proposals")
    st = str(status or "").strip().lower()
    if st not in STATUSES:
        raise ValueError(f"proposal status must be one of {STATUSES}, got {status!r}")
    rows = {r["id"]: r for r in list_proposals(project)}
    if proposal_id not in rows:
        raise LookupError(f"no proposal {proposal_id!r}")
    updated = {
        **rows[proposal_id],
        "status": st,
        "resolved_at": now(),
        "resolved_by": by,
        "resolution_note": " ".join(str(note or "").split()),
    }
    if extra:
        updated.update(extra)
    rt = Runtime(project)
    with rt.lock():
        with open(_path(project), "a", encoding="utf-8", newline="\n") as f:
            f.write(json.dumps(updated, ensure_ascii=False) + "\n")
    revoke_token(project, proposal_id)
    rt.emit("proposal_resolved", by, id=proposal_id, status=st)
    return updated


def _apply_recipe_patch(project, name: str, spec: dict, *, proposal_id: str, summary: str, note: str, by: str) -> dict:
    from . import api
    stills_yaml = project.root / "metaprompts" / "stills.yaml"
    stills_yaml.parent.mkdir(parents=True, exist_ok=True)
    y = api._yaml()
    if stills_yaml.is_file():
        raw = stills_yaml.read_bytes()
        doc = y.load(raw) or {}
    else:
        raw = b""
        doc = {}
    if doc.get("recipes") is None or not isinstance(doc.get("recipes"), dict):
        doc["recipes"] = {}
    doc["recipes"][name] = spec
    buf = io.StringIO()
    y.dump(doc, buf)
    tmp = stills_yaml.with_suffix(".yaml.tmp")
    tmp.write_text(buf.getvalue(), encoding="utf-8", newline="\n")
    tmp.replace(stills_yaml)
    c1_note = f"Applied proposal {proposal_id} (recipe:{name}): {summary}"
    if note:
        c1_note += f" — {note}"
    c1_rec = api.approve(project, "C1", "project", c1_note, verdict="approved", by=by)
    return {"recipe": name, "path": project.rel(stills_yaml), "c1_baseline": c1_rec.get("baseline")}


def apply_proposal(
    project,
    proposal_id: str,
    *,
    note: str = "",
    by: str = "director",
) -> dict:
    """Director-only: apply an open proposal's structured patch, re-stamp C1/C4 locks, and mark accepted."""
    if not is_direct_director(by):
        raise ClaimError("only the director/developer can approve and apply proposals")
    rec = get_proposal(project, proposal_id)
    if rec is None:
        raise LookupError(f"no proposal {proposal_id!r}")
    if rec.get("status") != "open":
        raise ValueError(f"proposal {proposal_id!r} is already {rec.get('status')!r}")

    from . import api
    patch = rec.get("patch")
    applied: list[dict] = []
    if isinstance(patch, dict):
        shot_ops = []
        if "shot_set" in patch:
            shot_ops.append(patch["shot_set"])
        if "shot_sets" in patch:
            shot_ops.extend(patch["shot_sets"])
        for op in shot_ops:
            res = api.shot_set(project, op["shot"], op["key"], op["value"], by=by)
            applied.append({"op": "shot_set", "unit": res["unit"], "key": res["key"], "new": res["new"], "changed": res["changed"]})
        if "recipe" in patch:
            rc = patch["recipe"]
            r_res = _apply_recipe_patch(
                project, rc["name"], rc["spec"],
                proposal_id=proposal_id, summary=rec.get("summary", ""), note=note, by=by,
            )
            applied.append({"op": "recipe", **r_res})

    resolved = resolve(
        project,
        proposal_id,
        "accepted",
        note=note or ("applied patch" if applied else "accepted"),
        by=by,
        extra={"applied": bool(applied), "applied_ops": applied},
    )
    # Auto-clear hold_streak on any shot targeted by this proposal so the agent can immediately probe
    # without needing a separate director CLI command to unlock C5/C7.
    touched_shots: set[str] = set()
    if rec.get("shot"):
        touched_shots.add(str(rec["shot"]).strip())
    if isinstance(patch, dict):
        if "shot_set" in patch and patch["shot_set"].get("shot"):
            touched_shots.add(str(patch["shot_set"]["shot"]).strip())
        for ss in patch.get("shot_sets") or []:
            if isinstance(ss, dict) and ss.get("shot"):
                touched_shots.add(str(ss["shot"]).strip())
    cleared_units: list[str] = []
    for sh in sorted(touched_shots):
        try:
            u_list = api.units_for(project, sh)
        except Exception:
            u_list = []
        uids = [u.id for u in u_list] if u_list else [sh]
        guards.clear_hold_streak(project, uids)
        cleared_units.extend(uids)
    Runtime(project).emit("proposal_applied", by, id=proposal_id, ops=len(applied), cleared_units=cleared_units)
    return {"proposal": resolved, "applied": applied, "cleared_units": cleared_units}


def retrospective_status(project, unit, kind: str = "stills") -> dict:
    """Return deterministic underperformance / churn telemetry for a unit and stage (`stills` or `takes`)."""
    checkpoint = "C5" if kind == "stills" else "C7"
    records = decisions.read(project)
    t0 = guards._since(project, unit, checkpoint, records)
    state_path = guards._run_state_path(project)
    run_state = {}
    if state_path.is_file():
        try:
            run_state = json.loads(state_path.read_text(encoding="utf-8"))
        except Exception:
            run_state = {}
    prev = run_state.get(f"{kind}:{unit.id}") or {}
    active = float(prev.get("time") or 0.0) >= t0
    hold_streak = int(prev.get("hold_streak") or 0) if active and prev.get("held") else 0
    sub = "stills" if kind == "stills" else "takes"
    qdir = unit.folder / sub / "_failed_gate"
    quarantined = sorted(f.name for f in qdir.iterdir() if f.is_file()) if qdir.is_dir() else []
    quarantined_since = (
        sorted(f.name for f in qdir.iterdir() if f.is_file() and f.stat().st_mtime > t0)
        if qdir.is_dir() else []
    )
    required = hold_streak >= guards.HOLD_STREAK_LIMIT or len(quarantined_since) >= 6
    return {
        "retrospective_required": bool(required),
        "hold_streak": hold_streak,
        "quarantined_since_director": len(quarantined_since),
        "quarantined_total": len(quarantined),
        "guidance": (
            "Stop probing seeds. Follow skills/cooker-retrospective/SKILL.md: classify whether a skill, "
            "project recipe, or harness primitive is underperforming, record `propose(...)`, and inform "
            "the director before executing any baseline change."
            if required else None
        ),
    }
