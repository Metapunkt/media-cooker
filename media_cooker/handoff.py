"""Where to open files when the director (or an agent) takes the reins on a shot or take.

Stable layout (do not invent alternate folders for delivery media):

  shots/<id>/blocking/   C4 board frames
  shots/<id>/stills/     C5 candidates (+ _hold/, _void/)
  shots/<id>/takes/      C7 candidates (+ _hold/, _void/)
  shots/<id>/edit/       conformed cut media (VSE points here)
  shots/<id>/polish/     optional post (upscale etc.); never overwrite takes/

The cut's strip timing stays valid when only the file at edit/<unit>.mp4 is replaced.
"""
from __future__ import annotations

import json
from pathlib import Path

from . import decisions, gates, shots


def polish_dir(unit) -> Path:
    """Derivation folder for post on an approved take. Never write polish into takes/."""
    return unit.folder / "polish"


def edit_path(unit) -> Path:
    return unit.folder / "edit" / f"{unit.id}.mp4"


def _file_entry(p, role, path: Path, *, open_with=None, note=None):
    abs_path = path.resolve() if path.is_absolute() else (p.root / path).resolve()
    try:
        rel = p.rel(abs_path)
    except ValueError:
        rel = str(abs_path)
    return {
        "role": role,
        "path": rel,
        "abs": str(abs_path),
        "exists": abs_path.is_file() or abs_path.is_dir(),
        "open_with": open_with,
        "note": note,
    }


def where(p, target: str) -> dict:
    """Map a shot id, unit id, or take/still filename to the files to open by hand."""
    target = target.strip()
    records = decisions.read(p)
    units = list(shots.load(p))
    matched = [u for u in units if target in (u.id, u.shot)]
    kind = "shot"
    take_hint = still_hint = None

    if not matched:
        name = Path(target).name
        for u in units:
            for sub in ("takes", "stills", "blocking", "edit", "polish"):
                folder = u.folder / sub
                if not folder.is_dir():
                    continue
                for f in folder.rglob("*"):
                    if not f.is_file():
                        continue
                    if f.name == name or p.rel(f) == target:
                        matched = [u]
                        kind = "file"
                        if sub == "takes":
                            take_hint = f
                        elif sub == "stills":
                            still_hint = f
                        break
                if matched:
                    break
            if matched:
                break

    if not matched:
        raise LookupError(f"no shot, unit, or media named {target}")

    shot = matched[0].shot
    group = [u for u in units if u.shot == shot]
    try:
        claims = json.loads((p.root / ".media-cooker" / "claims.json").read_text(encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError):
        claims = {}
    held = claims.get(shot)

    look, aside, lineage = [], [], []
    for u in group:
        look.append(_file_entry(p, "shot_card", u.folder / "shot.yaml", open_with="editor",
                                note="camera, prompt, seeds; Save camera from Studio after Blender tweaks"))
        look.append(_file_entry(p, "prompt_book", u.folder / "prompt_book.md", open_with="editor",
                                note="C6 motion plan"))
        for state in ("start", "end"):
            look.append(_file_entry(p, f"board_{state}", u.folder / "blocking" / f"{u.id}_{state}_preview.png",
                                    open_with="image", note="C4 Blender preview"))
        for c, label in (("C5", "still_approved"), ("C7", "take_approved")):
            st = gates.state(p, c, u, records=records)
            if st.record and st.status in ("approved", "changed"):
                for rel in st.record.get("files", {}):
                    if u.owns(rel):
                        look.append(_file_entry(
                            p, label, p.root / rel,
                            open_with="image" if c == "C5" else "video",
                            note=f"{c} approved; fix source here then re-generate, do not patch frames"))
        edit = edit_path(u)
        look.append(_file_entry(p, "edit_conform", edit, open_with="video",
                                note="VSE strip should point here; path-only swap keeps in/out and effects"))
        pol = polish_dir(u)
        look.append(_file_entry(p, "polish_dir", pol, open_with="files",
                                note="optional upscale/glow outputs; never replace takes/ in place"))
        for f in sorted((u.folder / "stills").glob(f"{u.id}_*_s*.png")):
            aside.append(_file_entry(p, "still_candidate", f, open_with="image"))
        for f in sorted((u.folder / "takes").glob(f"{u.id}_*.mp4")):
            aside.append(_file_entry(p, "take_candidate", f, open_with="video"))
        src_take = None
        st7 = gates.state(p, "C7", u, records=records)
        if st7.record and st7.status in ("approved", "changed"):
            for rel in st7.record.get("files", {}):
                if u.owns(rel) and str(rel).endswith(".mp4"):
                    src_take = rel
                    break
        lineage.append({
            "unit": u.id,
            "source_take": src_take,
            "polish_dir": p.rel(pol),
            "edit": p.rel(edit),
            "rule": "source → optional polish/ → conform to edit/; cut reads edit/ only",
        })

    if take_hint is not None:
        look.insert(0, _file_entry(p, "focus_take", take_hint, open_with="video",
                                   note="the file you named; open in ComfyUI, Blender, or an editor"))
    if still_hint is not None:
        look.insert(0, _file_entry(p, "focus_still", still_hint, open_with="image",
                                   note="the still you named; fix here, then re-take"))

    return {
        "target": target,
        "kind": kind,
        "shot": shot,
        "units": [u.id for u in group],
        "fps": p.config.get("fps", 24),
        "fps_note": "Project fps is locked in project.yaml. Changing it desyncs a frame-laid cut from "
                    "real-time audio unless you retime every strip (× new/old) on purpose.",
        "claim": held,
        "look": look,
        "aside": aside,
        "lineage": lineage,
        "edit_blend": _file_entry(p, "edit_blend", p.root / p.config.get("edit", "edit/edit.blend"), open_with="blender",
                                  note="director cut; agents must not save over it while you have it open"),
        "handoff": {
            "take_reins": f"cooker claim {shot} --note \"working in Blender/Comfy on …\"",
            "give_back": f"cooker release {shot}",
            "pause_agents": "cooker autopilot off",
            "reviewer": "cooker reviewer on|off; cooker review <shot> checks objectives without approving",
        },
    }
