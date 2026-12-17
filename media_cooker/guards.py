"""Stops that are enforced in code, not left to memory.

- Black or flat results (a NaN in the sampler) are voided at once into _void/, never shown as candidates.
- A run makes at most 4 candidates per unit (per state for stills). After 8 with no pick since the director's last
  word on that checkpoint, Cooker refuses more until a diagnosis is recorded as a note naming the one change.
- ComfyUI graphs use paid API nodes only when project.yaml opts in (allow_paid_nodes: true, or a list of node
  classes), and switch a node's download option on only with allow_downloads: true.
"""
import datetime
import hashlib
import io
import json
import re
import subprocess
import time
from pathlib import Path

from . import decisions, gates
from .runtime import is_direct_director

MAX_PER_RUN = 4
PICK_AFTER = 8
AUTO_REROLL_MAX = 2
HOLD_STREAK_LIMIT = AUTO_REROLL_MAX + 1  # 1 initial held run + 2 autonomous re-rolls
OFF = {"false", "none", "0", "", "off", "no", "disabled", "never"}

voided = []


def blank_image(im):
    lo, hi = im.convert("L").getextrema()
    return hi - lo <= 3 or hi <= 6


def blank(path):
    from PIL import Image
    path = Path(path)
    if path.suffix.lower() in (".png", ".jpg", ".jpeg", ".webp"):
        return blank_image(Image.open(path))
    out = subprocess.run(["ffmpeg", "-loglevel", "error", "-sseof", "-0.3", "-i", str(path), "-frames:v", "1",
                          "-f", "image2pipe", "-vcodec", "png", "-"], capture_output=True)
    if out.returncode or not out.stdout:
        return False
    return blank_image(Image.open(io.BytesIO(out.stdout)))


def void(path):
    """Move a black or flat result into _void/ beside it. True if it was voided."""
    path = Path(path)
    if not path.is_file() or not blank(path):
        return False
    return void_force(path, reason="came back black or flat")


def void_force(path, *, reason="came back black or flat"):
    """Unconditionally move an incomplete or failed output into _void/ beside it."""
    path = Path(path)
    if not path.is_file():
        return False
    dst = path.parent / "_void" / path.name
    dst.parent.mkdir(exist_ok=True)
    path.replace(dst)
    voided.append(str(dst))
    print(f"COOKER VOID {dst}: {reason}", flush=True)
    return True


def void_note():
    if not voided:
        return ""
    return (f"{len(voided)} result(s) came back black or flat and were moved to _void/. A ComfyUI process that has "
            "run for a long time gives false failures like this: clear VRAM or restart ComfyUI automatically, then "
            "rerun one seed with nothing else changed. If it is still black, change one thing at a time.")


def _since(project, unit, checkpoint, records):
    """When the director last spoke on this checkpoint for this unit (any verdict, a note included).
    Agent-authored notes do not reset the 8-candidate stop counter."""
    covering = set(gates.scopes_for(unit))
    for rec in reversed(records):
        if rec["checkpoint"] == checkpoint and rec["scope"] in covering:
            if is_direct_director(rec.get("by", "director")):
                return datetime.datetime.fromisoformat(rec["time"]).timestamp()
    return 0.0


def made(unit, checkpoint):
    folder = unit.folder / ("stills" if checkpoint == "C5" else "takes")
    pat = re.compile(rf"^{re.escape(unit.id)}_.+_s\d+\.png$" if checkpoint == "C5"
                     else rf"^{re.escape(unit.id)}_[A-Za-z]*\d+\.mp4$")
    ext = ".png" if checkpoint == "C5" else ".mp4"
    return [f for d in (folder, folder / "_hold", folder / "_failed_gate") if d.is_dir() for f in d.iterdir()
            if f.suffix == ext and pat.match(f.name)]


def _input_fingerprint(project, unit, kind):
    h = hashlib.sha256()
    for path in (unit.folder / "shot.yaml", project.root / "project.yaml"):
        if path.is_file():
            h.update(path.read_bytes())
    blk = unit.folder / "blocking"
    if blk.is_dir():
        for f in sorted(blk.glob(f"{unit.id}_*.png")):
            h.update(f.name.encode())
            h.update(str(int(f.stat().st_mtime_ns)).encode())
    h.update(kind.encode())
    return h.hexdigest()[:16]


def _run_state_path(project):
    p = project.root / ".media-cooker" / "run_state.json"
    p.parent.mkdir(parents=True, exist_ok=True)
    return p


def _provenance_path(project):
    p = project.root / ".media-cooker" / "provenance.json"
    p.parent.mkdir(parents=True, exist_ok=True)
    return p


def _read_provenance(project) -> dict:
    path = _provenance_path(project)
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def record_provenance(project, files, *, source="cooker", kind="stills", unit_id=None, by=None):
    """Record SHA-256 hashes of Cooker-generated (or director-resumed) candidates for tamper detection."""
    data = _read_provenance(project)
    now = time.time()
    for f in files:
        p = Path(f)
        if not p.is_file():
            continue
        try:
            rel = project.rel(p)
        except ValueError:
            continue
        data[rel] = {
            "sha256": decisions.sha256(p),
            "source": source,
            "kind": kind,
            "unit": unit_id,
            "by": by,
            "time": now,
        }
    _provenance_path(project).write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8", newline="\n")
    return data


def producer_of(project, rel_path: str) -> str | None:
    """Return the actor who produced a tracked candidate, if recorded in provenance."""
    data = _read_provenance(project)
    rec = data.get(str(rel_path).replace("\\", "/"))
    if isinstance(rec, dict) and rec.get("by"):
        return str(rec["by"])
    return None


def check_provenance(project, unit, path, *, kind="stills") -> tuple[bool, str | None]:
    """Verify candidate came from Cooker (or director manual handoff via cooker resume) and was not tampered with."""
    data = _read_provenance(project)
    if not data:
        return True, None
    p = Path(path)
    if not p.is_file():
        return False, "candidate file missing on disk"
    try:
        rel = project.rel(p)
    except ValueError:
        return True, None
    rec = data.get(rel)
    if rec is not None:
        actual = decisions.sha256(p)
        if actual != rec.get("sha256"):
            return False, (
                f"candidate modified outside Cooker (sha256 mismatch vs {rec.get('source', 'cooker')} provenance); "
                "re-run through Cooker or record a director manual handoff via `cooker resume`"
            )
        return True, None
    # If provenance is already active for this unit+kind, flag newer untracked files dropped in outside Cooker.
    unit_times = [
        float(v.get("time") or 0)
        for v in data.values()
        if isinstance(v, dict) and v.get("unit") == unit.id and v.get("kind") == kind
    ]
    if unit_times and p.stat().st_mtime > min(unit_times) + 1.0:
        return False, (
            "untracked candidate not written by Cooker or `cooker resume`; "
            "do not place out-of-pipeline edits into stills/takes"
        )
    return True, None


def clear_hold_streak(project, unit_ids, kind: str | None = None):
    """Clear active hold_streak for one or more unit IDs (e.g. after director approves a proposal for that shot)."""
    path = _run_state_path(project)
    if not path.is_file():
        return
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return
    if not isinstance(data, dict):
        return
    kinds = [kind] if kind else ["block", "stills", "takes"]
    changed = False
    for uid in unit_ids:
        for k in kinds:
            key = f"{k}:{uid}"
            if key in data and isinstance(data[key], dict):
                data[key]["held"] = False
                data[key]["voided"] = False
                data[key]["hold_streak"] = 0
                changed = True
    if changed:
        path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8", newline="\n")


def record_run(project, units, kind, held=False, *, voided=False):
    path = _run_state_path(project)
    try:
        data = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
    except Exception:
        data = {}
    checkpoint = {"block": "C4", "stills": "C5", "takes": "C7"}.get(kind)
    records = decisions.read(project) if checkpoint else []
    # Transient ComfyUI black/flat voids are infrastructure glitches, not creative holds —
    # never let a void increment hold_streak or trip retrospective_required.
    for u in units:
        key = f"{kind}:{u.id}"
        prev = data.get(key) or {}
        t0 = _since(project, u, checkpoint, records) if checkpoint else 0.0
        prev_streak = int(prev.get("hold_streak") or 0) if float(prev.get("time") or 0.0) >= t0 else 0
        if held:
            streak = prev_streak + 1
        elif voided:
            streak = prev_streak
        else:
            streak = 0
        data[key] = {
            "fingerprint": _input_fingerprint(project, u, kind),
            "held": bool(held),
            "voided": bool(voided),
            "hold_streak": streak,
            "time": time.time(),
        }
    path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8", newline="\n")


def reroll_status(project, unit, kind: str) -> dict:
    """Return autonomous re-roll budget and escalation state for a unit/stage (`block`, `stills`, `takes`)."""
    from .runtime import Runtime
    enabled = Runtime(project).auto_reroll()
    checkpoint = {"block": "C4", "stills": "C5", "takes": "C7"}.get(kind)
    records = decisions.read(project) if checkpoint else []
    t0 = _since(project, unit, checkpoint, records) if checkpoint else 0.0
    state_path = _run_state_path(project)
    try:
        run_state = json.loads(state_path.read_text(encoding="utf-8")) if state_path.is_file() else {}
    except Exception:
        run_state = {}
    prev = run_state.get(f"{kind}:{unit.id}") or {}
    held = bool(prev.get("held")) and float(prev.get("time") or 0.0) >= t0
    streak = int(prev.get("hold_streak") or 0) if held else 0
    used = max(0, streak - 1) if held else 0
    budget = AUTO_REROLL_MAX if enabled else 0
    remaining = max(0, budget - used) if held else budget
    return {
        "enabled": enabled,
        "max_rerolls": AUTO_REROLL_MAX,
        "used": min(used, budget) if enabled else 0,
        "remaining": remaining,
        "hold_streak": streak,
        "held": held,
        "should_reroll": bool(held and enabled and remaining > 0),
        "present_failure_to_director": bool(held and (not enabled or remaining == 0)),
    }


def rounds(project, units, kind, seeds=None):
    """Raise GateError if this run breaks the stop rules."""
    from .runtime import Runtime
    checkpoint = {"block": "C4", "stills": "C5", "takes": "C7"}.get(kind)
    if not checkpoint:
        return
    auto_reroll_on = Runtime(project).auto_reroll()
    records = decisions.read(project)
    state_path = _run_state_path(project)
    try:
        run_state = json.loads(state_path.read_text(encoding="utf-8")) if state_path.is_file() else {}
    except Exception:
        run_state = {}
    for u in units:
        if kind in ("stills", "takes"):
            n = len(seeds) if seeds else len((u.data.get("take") or {}).get("seeds", [1, 2, 3, 4])) if kind == "takes" else 4
            if n > MAX_PER_RUN:
                raise gates.GateError(f"{u.id}: {n} seeds in one run; a round is at most {MAX_PER_RUN}. Show those to the "
                                      "director first")
        else:
            n = 1
        t0 = _since(project, u, checkpoint, records)
        prev = run_state.get(f"{kind}:{u.id}") or {}
        held_active = bool(prev.get("held")) and float(prev.get("time") or 0.0) >= t0
        if held_active:
            if not auto_reroll_on:
                raise gates.GateError(
                    f"{u.id}: previous {kind} run was HELD and auto-reroll is off — present the failure to the "
                    f"director or record a director note on {checkpoint} before retrying"
                )
            if prev.get("fingerprint") == _input_fingerprint(project, u, kind):
                raise gates.GateError(
                    f"{u.id}: previous {kind} run was HELD and inputs have not changed; apply fix_hint "
                    "(edit shot.yaml or re-render blocking) before retrying"
                )
            streak = int(prev.get("hold_streak") or 1)
            if streak >= HOLD_STREAK_LIMIT:
                raise gates.GateError(
                    f"{u.id}: {streak} consecutive HELD {kind} runs ({AUTO_REROLL_MAX} autonomous re-rolls exhausted) "
                    f"with no director word since — stop tweaking prompts; diagnose visual inputs (board, references, "
                    f"route) and present the failure to the director or record a director note on {checkpoint}"
                )
            if kind in ("stills", "takes") and n > 1:
                raise gates.GateError(
                    f"{u.id}: previous {kind} run was HELD — verify your fix on 1 seed first (--seeds <N>) before "
                    f"spending a {n}-seed batch (or record a director note on {checkpoint})"
                )
        if kind in ("stills", "takes"):
            since = [f for f in made(u, checkpoint) if f.stat().st_mtime > t0]
            if len(since) >= PICK_AFTER and gates.state(project, checkpoint, u, records=records).status != "approved":
                raise gates.GateError(
                    f"{u.id}: {len(since)} {'stills' if kind == 'stills' else 'takes'} since the director's last word on "
                    f"{checkpoint} and none picked. Stop and diagnose: record the diagnosis and the one change as a note, "
                    f"cooker approve {checkpoint} shot:{u.id} --verdict note --note '...', then run again")


def paid_allowed(project, cls):
    """allow_paid_nodes in project.yaml: false (the default), true, or a list of node classes."""
    allow = project.config.get("allow_paid_nodes", False)
    return allow is True or (isinstance(allow, list) and cls in allow)


def graph(comfy, g, project):
    """Refuse paid API nodes and download switches unless the project opts in to them."""
    allow_dl = bool(project.config.get("allow_downloads") or (project.config.get("music") or {}).get("allow_downloads"))
    for nid, node in g.items():
        cls = node.get("class_type", "")
        info = comfy.node_info(cls)
        if info.get("api_node") and not paid_allowed(project, cls):
            raise gates.GateError(f"node {nid} ({cls}) is a paid API node; the director opts in with "
                                  f"allow_paid_nodes: [{cls}] (or true) in project.yaml")
        if not allow_dl:
            for k, v in (node.get("inputs") or {}).items():
                if "download" in k.lower() and not isinstance(v, list) and str(v).lower() not in OFF:
                    raise gates.GateError(f"node {nid} ({cls}) has {k}={v!r}; downloads need the director's "
                                          "permission (allow_downloads: true in project.yaml)")
