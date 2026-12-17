"""Datasets for a character LoRA: screened batches, a rejected/ folder, contact sheets, captions, export.

    datasets/<name>/dataset.yaml       cast, trigger, control, caption rules, coverage axes
    datasets/<name>/batches/bNN/       candidates: NN_<slug>.png|jpg and NN_<slug>.txt (the caption)
    datasets/<name>/contact/bNN.jpg    the numbered contact sheet the director screens
    datasets/<name>/rejected/          every image the director rejected, with its caption

Candidates come from any route (stills, inpaint, a hand edit); Cooker does not decide what goes in. Each image is
screened at D1 (scope dataset:<name>/bNN) in the director's words. The approval records the cast's canon version, so
an image screened under an older canon is held back from export until it is screened again. A drifted image is
rejected, never fixed by its caption.
"""
import json
import re
import shutil
from pathlib import Path

import yaml

from . import decisions, gates

IMAGES = (".png", ".jpg", ".jpeg", ".webp")
# action -> ({option: required}, help); the CLI and the MCP tool are built from this
ACTIONS = {
    "new": ({"cast": True, "trigger": True}, "a dataset folder and dataset.yaml for one cast member"),
    "batch": ({}, "the next empty batch folder to put candidates in"),
    "sheet": ({"batch": True}, "the numbered contact sheet of a batch, for the director to screen at D1"),
    "check": ({}, "caption and coverage advice (never screens an image)"),
    "export": ({"out": True}, "approved images screened under the current canon, with captions, for a trainer"),
}
READ_ONLY = ("check",)
TEMPLATE = """cast: {cast}                  # its C3 canon must be approved; a changed canon holds images back
trigger: {trigger}
control: null                 # a locked anchor image, paired with every image at export (Qwen-Image-Edit LoRA)
always: []                    # caption groups that must be named, e.g. [[eyes dark, eyes glowing red]]
fixed: []                     # canon words a caption should not repeat (they bind to the trigger)
coverage:                     # what the set must span; counted from the approved captions
  distance: [close-up, head and shoulders, waist up, full body, wide]
  angle: [front, three-quarter, profile, back, high angle, low angle]
"""


def root(p):
    return p.root / "datasets"


def names(p):
    return sorted(d.name for d in root(p).iterdir() if (d / "dataset.yaml").is_file()) if root(p).is_dir() else []


def config(p, name):
    path = root(p) / name / "dataset.yaml"
    if not path.is_file():
        raise ValueError(f"no dataset {name}: cooker dataset new {name} --cast <name> --trigger <TOKEN>")
    return yaml.safe_load(path.read_text(encoding="utf-8")) or {}


def batches(p, name):
    d = root(p) / name / "batches"
    return sorted(b.name for b in d.iterdir() if re.fullmatch(r"b\d\d", b.name)) if d.is_dir() else []


def images(p, name, batch):
    d = root(p) / name / "batches" / batch
    return sorted(f for f in d.iterdir() if f.suffix.lower() in IMAGES) if d.is_dir() else []


def scope(name, batch):
    return f"dataset:{name}/{batch}"


def screened(p, name, records=None):
    """rel path -> (status, record) for every image ever screened in this dataset, latest decision first."""
    records = decisions.read(p) if records is None else records
    cast = config(p, name).get("cast")
    version = decisions.canon(p, cast) if cast else None
    out = {}
    for rec in records:
        if rec["checkpoint"] != "D1" or not rec["scope"].startswith(f"dataset:{name}/") or rec["verdict"] == "note":
            continue
        for rel in rec.get("files", {}):
            out[rel] = rec
    states = {}
    for rel, rec in out.items():
        status = rec["verdict"]
        if status == "approved":
            if decisions.changed_files(p, {"files": {rel: rec["files"][rel]}}):
                status = "changed"
            elif rec.get("canon") and version and rec["canon"] != version:
                status = "old canon"
        states[rel] = (status, rec)
    return states


def status(p, records=None):
    out = []
    for name in names(p):
        cfg = config(p, name)
        states = screened(p, name, records)
        rows = []
        for b in batches(p, name):
            imgs = [p.rel(f) for f in images(p, name, b)]
            rows.append({"batch": b, "images": [{"file": f, "status": states.get(f, ("pending", None))[0]}
                                                 for f in imgs]})
        counts = {}
        for st, _ in states.values():
            counts[st] = counts.get(st, 0) + 1
        c3 = gates.state(p, "C3", cast=cfg["cast"]).status if cfg.get("cast") else "no cast"
        out.append({"name": name, "cast": cfg.get("cast"), "canon": c3, "batches": rows, "counts": counts})
    return out


def new(p, name, cast, trigger):
    if not re.fullmatch(r"[a-z0-9_]+", name or ""):
        raise ValueError("a dataset name is lower case letters, digits and _")
    if cast not in (p.config.get("cast") or {}):
        raise ValueError(f"{cast} is not in project.yaml cast")
    d = root(p) / name
    if (d / "dataset.yaml").exists():
        raise ValueError(f"dataset {name} exists")
    for sub in ("batches", "contact", "rejected"):
        (d / sub).mkdir(parents=True, exist_ok=True)
    (d / "dataset.yaml").write_text(TEMPLATE.format(cast=cast, trigger=trigger), encoding="utf-8", newline="\n")
    return {"made": [p.rel(d / "dataset.yaml")]}


def batch(p, name):
    """The next empty batch folder to put candidates in."""
    config(p, name)
    n = len(batches(p, name)) + 1
    d = root(p) / name / "batches" / f"b{n:02d}"
    d.mkdir(parents=True)
    return {"made": [p.rel(d)], "note": "put NN_<slug>.png and NN_<slug>.txt captions here, then make the sheet"}


def sheet(p, name, batch):
    b = batch
    from . import sheets
    imgs = images(p, name, b)
    if not imgs:
        raise ValueError(f"batch {b} of {name} has no images")
    states = screened(p, name)
    cells = []
    for f in imgs:
        st = states.get(p.rel(f), ("pending", None))[0]
        cells.append((f, f"{f.stem}  [{st}]" + ("" if f.with_suffix(".txt").is_file() else "  NO CAPTION")))
    rows = [(f"{b} ({len(cells)} images)", cells[i:i + 4]) for i in range(0, len(cells), 4)]
    out = root(p) / name / "contact" / f"{b}.jpg"
    sheets.grid(rows, out, title=f"{name} {b}: screen each image; reject what drifts from the canon", cell_w=360)
    return {"made": [p.rel(out)], "images": [p.rel(f) for f in imgs]}


def check(p, name):
    """Caption and coverage advice. It never screens an image."""
    cfg = config(p, name)
    trigger = str(cfg.get("trigger") or "")
    states = screened(p, name)
    warn, approved = [], []
    for b in batches(p, name):
        for f in images(p, name, b):
            cap = f.with_suffix(".txt")
            if not cap.is_file():
                warn.append(f"{f.name}: no caption")
                continue
            text = cap.read_text(encoding="utf-8").strip()
            low = text.lower()
            if trigger and not text.startswith(trigger):
                warn.append(f"{f.name}: the caption should start with {trigger}")
            for group in cfg.get("always") or []:
                if not any(str(g).lower() in low for g in group):
                    warn.append(f"{f.name}: names none of {', '.join(map(str, group))}")
            fixed = [w for w in cfg.get("fixed") or [] if str(w).lower() in low]
            if fixed:
                warn.append(f"{f.name}: repeats canon words ({', '.join(fixed)}); they should bind to the trigger")
            if states.get(p.rel(f), ("",))[0] == "approved":
                approved.append(low)
    coverage = {axis: {v: sum(str(v).lower() in c for c in approved) for v in values}
                for axis, values in (cfg.get("coverage") or {}).items()}
    gaps = [f"{axis}: {v}" for axis, vs in coverage.items() for v, n in vs.items() if n == 0]
    return {"dataset": name, "approved": len(approved), "warnings": warn, "coverage": coverage, "gaps": gaps}


def run(p, action, name, **opts):
    fn = {"new": new, "batch": batch, "sheet": sheet, "check": check, "export": export}[action]
    missing = [o for o, req in ACTIONS[action][0].items() if req and not opts.get(o)]
    if missing:
        raise ValueError(f"dataset {action} needs --{', --'.join(missing)}")
    return fn(p, name, **{o: opts.get(o) for o in ACTIONS[action][0]})


def reject_moves(p, scope_, files):
    """After a D1 rejection: the image and its caption go to rejected/."""
    name = scope_.split(":", 1)[1].split("/")[0]
    dst = root(p) / name / "rejected"
    dst.mkdir(parents=True, exist_ok=True)
    for rel in files:
        src = p.root / rel
        for f in (src, src.with_suffix(".txt")):
            if f.is_file():
                f.replace(dst / f.name)


def export(p, name, out):
    """Approved images screened under the current canon, with captions (and the control image), for a trainer."""
    cfg = config(p, name)
    cast = cfg.get("cast")
    c3 = gates.state(p, "C3", cast=cast)
    if c3.status != "approved":
        raise gates.GateError(f"C3 cast {cast}: {c3.status}{' (' + c3.detail + ')' if c3.detail else ''}")
    out = Path(out).expanduser().resolve()
    if out.exists() and any(out.iterdir()):
        raise ValueError(f"{out} is not empty; export into a new folder")
    states = screened(p, name)
    kept, held = [], []
    control = p.root / cfg["control"] if cfg.get("control") else None
    if control is not None and not control.is_file():
        raise FileNotFoundError(control)
    for rel, (st, rec) in sorted(states.items()):
        src = p.root / rel
        if st != "approved":
            if st in ("changed", "old canon"):
                held.append(f"{rel}: {st}")
            continue
        cap = src.with_suffix(".txt")
        if not cap.is_file():
            held.append(f"{rel}: no caption")
            continue
        (out / "images").mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, out / "images" / src.name)
        shutil.copy2(cap, out / "images" / cap.name)
        if control is not None:
            (out / "control").mkdir(exist_ok=True)
            shutil.copy2(control, out / "control" / (src.stem + control.suffix))
        kept.append({"file": rel, "screened": rec["note"], "by": rec["by"], "time": rec["time"]})
    if not kept:
        raise ValueError("no approved images to export")
    manifest = {"dataset": name, "cast": cast, "canon": decisions.canon(p, cast), "trigger": cfg.get("trigger"),
                "control": cfg.get("control"), "images": kept, "held_back": held}
    (out / "manifest.json").write_text(json.dumps(manifest, indent=1, ensure_ascii=False) + "\n", encoding="utf-8", newline="\n")
    return {"made": [str(out)], "images": len(kept), "held_back": held}
