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
    dst = path.parent / "_void" / path.name
    dst.parent.mkdir(exist_ok=True)
    path.replace(dst)
    voided.append(str(dst))
    print(f"COOKER VOID {dst}: came back black or flat", flush=True)
    return True


def void_note():
    if not voided:
        return ""
    return (f"{len(voided)} result(s) came back black or flat and were moved to _void/. A ComfyUI process that has "
            "run for a long time gives false failures like this: ask the director to restart ComfyUI, then rerun "
            "one seed with nothing else changed. If it is still black, change one thing at a time.")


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


def record_run(project, units, kind, held=False):
    path = _run_state_path(project)
    try:
        data = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
    except Exception:
        data = {}
    for u in units:
        data[f"{kind}:{u.id}"] = {
            "fingerprint": _input_fingerprint(project, u, kind),
            "held": bool(held),
            "time": time.time(),
        }
    path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8", newline="\n")


def rounds(project, units, kind, seeds=None):
    """Raise GateError if this run breaks the stop rules."""
    checkpoint = {"stills": "C5", "takes": "C7"}.get(kind)
    if not checkpoint:
        return
    records = decisions.read(project)
    state_path = _run_state_path(project)
    try:
        run_state = json.loads(state_path.read_text(encoding="utf-8")) if state_path.is_file() else {}
    except Exception:
        run_state = {}
    for u in units:
        n = len(seeds) if seeds else len((u.data.get("take") or {}).get("seeds", [1, 2, 3, 4])) if kind == "takes" else 4
        if n > MAX_PER_RUN:
            raise gates.GateError(f"{u.id}: {n} seeds in one run; a round is at most {MAX_PER_RUN}. Show those to the "
                                  "director first")
        prev = run_state.get(f"{kind}:{u.id}") or {}
        if prev.get("held") and prev.get("fingerprint") == _input_fingerprint(project, u, kind):
            raise gates.GateError(
                f"{u.id}: previous {kind} run was HELD and inputs have not changed; apply fix_hint "
                "(edit shot.yaml or re-render blocking) before retrying"
            )
        t0 = _since(project, u, checkpoint, records)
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
