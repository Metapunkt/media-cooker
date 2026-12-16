"""cooker stills: start-frame candidates for a shot's units, and one numbered contact sheet for the director.

Still models recompose freely, so a unit with still_reframe: board is generated larger (still_size) and cropped so the
face sits where the board put it; the uncropped frame is kept as <name>_raw.png.
"""
import json
from pathlib import Path

from . import faces, gates, guards, sheets
from .adapters import still
from .comfy import Comfy


def reframe(project, unit, state, made):
    board = unit.folder / "blocking" / f"{unit.id}_{state}_preview.png"
    found = faces.check(project, [board, *made])
    ref = found.get(str(board.resolve()), {}).get("bbox")
    if not ref:
        raise ValueError(f"no face found in {board}; still_reframe: board needs a visible face")
    size = tuple(project.config.get("working_size", (1280, 720)))
    for path in made:
        raw = path.with_name(path.stem + "_raw.png")
        path.rename(raw)
        bbox = found.get(str(path.resolve()), {}).get("bbox")
        if bbox:
            faces.match_board(raw, path, bbox, ref, size, size)
        else:
            from PIL import Image
            Image.open(raw).convert("RGB").resize(size, Image.LANCZOS).save(path)


def _needs_id_pass(project, unit, state):
    """True if still_preserve for this state expects Blender's <unit>_<state>_id.png in blocking/."""
    spec = unit.data.get("still_preserve") or {}
    if isinstance(spec, dict) and state in spec:
        spec = spec[state]
    if not isinstance(spec, dict) or not spec.get("id"):
        return False
    expected = unit.folder / "blocking" / f"{unit.id}_{state}_id.png"
    return (project.root / spec["id"]).resolve() == expected.resolve()


def _ensure_blocking(project, unit, state):
    from . import blocking
    preview = unit.folder / "blocking" / f"{unit.id}_{state}_preview.png"
    matte = unit.folder / "blocking" / f"{unit.id}_{state}_matte.png"
    id_file = unit.folder / "blocking" / f"{unit.id}_{state}_id.png"
    want_id = _needs_id_pass(project, unit, state)
    want_matte = bool(unit.cast)
    dirty = project.root / ".media-cooker" / "tmp" / f"block_dirty_{unit.shot}"
    stale_preview = not preview.is_file() or (dirty.is_file() and dirty.stat().st_mtime > preview.stat().st_mtime)
    stale_matte = want_matte and (
        not matte.is_file()
        or (preview.is_file() and matte.stat().st_mtime + 2.0 < preview.stat().st_mtime)
        or (dirty.is_file() and dirty.stat().st_mtime > matte.stat().st_mtime)
    )
    stale_id = want_id and (
        not id_file.is_file()
        or (preview.is_file() and id_file.stat().st_mtime + 2.0 < preview.stat().st_mtime)
        or (dirty.is_file() and dirty.stat().st_mtime > id_file.stat().st_mtime)
    )
    if stale_preview:
        passes = ["grey", "preview"] + (["matte"] if want_matte else []) + (["id"] if want_id else [])
        blocking.render(project, [unit], passes=tuple(passes))
        dirty.unlink(missing_ok=True)
    elif stale_matte or stale_id:
        extra = (["matte"] if stale_matte else []) + (["id"] if stale_id else [])
        blocking.render(project, [unit], passes=tuple(extra))


def _quarantine_failed(project, out_dir, report):
    """Move candidates that failed the present gate out of stills/ into stills/_failed_gate/."""
    moved = []
    dst_dir = out_dir / "_failed_gate"
    for cand in report.get("candidates") or []:
        if cand.get("status") != "fail" or not cand.get("file"):
            continue
        src = project.root / cand["file"]
        if src.is_file() and src.parent.resolve() == out_dir.resolve():
            dst_dir.mkdir(parents=True, exist_ok=True)
            dst = dst_dir / src.name
            src.replace(dst)
            moved.append(project.rel(dst))
    return moved


def _build_sheet(project, units, out_dir, show_only=None, cell_w=480, max_cols=4):
    rows, index, n = [], {}, 0
    for u in units:
        for state in (u.data.get("still") or {}):
            all_stills = sorted(
                (p for p in out_dir.glob(f"{u.id}_{state}_s*.png") if p.stem.rsplit("_s", 1)[1].isdigit()),
                key=lambda p: int(p.stem.rsplit("_s", 1)[1]),
            )
            if show_only is not None:
                filtered = [p for p in all_stills if project.rel(p) in show_only]
                if filtered:
                    all_stills = filtered
            # a unit that shows no face would score whatever face is in frame (a photograph, a poster)
            scores = faces.check(project, all_stills) if (all_stills and u.data.get("face_visible", True)) else {}
            cells = []
            for path in all_stills:
                n += 1
                index[n] = project.rel(path)
                r = scores.get(str(path.resolve()), {})
                face = f"   likeness {r['sim']:.2f}, yaw {r['yaw']:+.0f}" if r.get("sim") is not None else ""
                cells.append((path, f"{n}   {path.stem}{face}"))
            if cells:
                rows.append((f"{u.id} {state}: {u.data.get('framing', '').strip()[:90]}", cells))
    out_dir.mkdir(parents=True, exist_ok=True)
    sheet = out_dir / f"{units[0].shot}_stills.png"
    if rows:
        sheets.grid(rows, sheet, title=f"{units[0].shot} stills: pick one number per row", cell_w=cell_w, max_cols=max_cols)
    elif sheet.is_file():
        sheet.unlink()
    (out_dir / f"{units[0].shot}_stills.json").write_text(json.dumps(index, indent=1) + "\n", encoding="utf-8", newline="\n")
    return sheet if sheet.is_file() else None, index


def run(project, units, seeds, sheet_only=False):
    """sheet_only rebuilds the sheet and index from the candidates already on disk."""
    from .runtime import Runtime
    if not sheet_only:
        for u in units:
            gates.require(project, u, "C4")
        guards.rounds(project, units, "stills", seeds)
        guards.voided.clear()
    comfy = None if sheet_only else Comfy(project)
    out_dir = units[0].folder / "stills"
    out_dir.mkdir(parents=True, exist_ok=True)
    made_now = []
    if not sheet_only:
        from . import preflight, workspace
        pf = preflight.check(project, units[0].shot)
        if pf.get("errors"):
            raise gates.GateError("preflight failed:\n  " + "\n  ".join(pf["errors"]))
        for w in pf.get("warnings") or []:
            print(f"COOKER PREFLIGHT WARN {w}", flush=True)
        for u in units:
            for state in (u.data.get("still") or {}):
                if not u.data.get("still_from"):
                    _ensure_blocking(project, u, state)
                custom_wf = workspace.workflow_status(project, u, "still")["custom"]
                if custom_wf:
                    paths, prompt = [], ""
                    board = u.folder / "blocking" / f"{u.id}_{state}_preview.png"
                    workspace.stage_custom_still_inputs(project, comfy, u, state)
                    for s in seeds:
                        loaded = workspace.load_custom_workflow(project, u, "still", seed=s, prefix=f"cooker/{u.id}_{state}")
                        if loaded is None:
                            continue
                        g, out_node = loaded
                        dst = out_dir / f"{u.id}_{state}_s{s}.png"
                        comfy.fetch(comfy.run(g), dst, node=out_node)
                        if board.is_file():
                            still.preserve_locked_print(project, u, state, dst, board)
                        if not guards.void(dst):
                            print(f"COOKER STILL {dst} (custom workflow)", flush=True)
                            paths.append(dst)
                else:
                    paths, prompt = still.generate(project, comfy, u, state, seeds, out_dir)
                if u.data.get("still_reframe") == "board":
                    reframed = [out_dir / f"{u.id}_{state}_s{s}.png" for s in seeds
                                if (out_dir / f"{u.id}_{state}_s{s}.png").is_file()]
                    if reframed:
                        reframe(project, u, state, reframed)
                guards.record_provenance(project, paths, source="cooker", kind="stills", unit_id=u.id)
                made_now.extend(paths)
                if prompt:
                    (out_dir / f"{u.id}_{state}_prompt.txt").write_text(prompt + "\n", encoding="utf-8", newline="\n")
    if comfy:
        comfy.free(unload=True)

    if not sheet_only and seeds and not made_now:
        guards.record_run(project, units, "stills", held=True, voided=True)

    reviewer_on = Runtime(project).reviewer()
    if reviewer_on and not sheet_only:
        from . import review as review_mod
        report = review_mod.after_generation(project, units[0].shot, candidates=made_now)
        quarantined = _quarantine_failed(project, out_dir, report)
        if quarantined:
            report["quarantined"] = quarantined
            review_mod.write_report(project, report)
            print(f"COOKER QUARANTINE {units[0].shot}: moved {len(quarantined)} failing still(s) to _failed_gate/", flush=True)
        sheet = out_dir / f"{units[0].shot}_stills.png"
        if report.get("action") == "inspect_required":
            # Keep awaiting_agent_review candidates in place for steering-agent inspection,
            # but withhold any stale contact sheet until structured verdict clears them.
            if sheet.is_file():
                hold_dir = out_dir / "_hold"
                hold_dir.mkdir(parents=True, exist_ok=True)
                sheet.replace(hold_dir / f"pending_{sheet.name}")
            (out_dir / f"{units[0].shot}_stills.json").write_text("{}\n", encoding="utf-8", newline="\n")
            return None, {}, report
        held = not bool(report.get("may_present"))
        guards.record_run(project, units, "stills", held=held, voided=bool(seeds and not made_now))
        if held:
            held_moved = []
            hold_dir = out_dir / "_hold"
            for cand_p in made_now:
                cand_p = Path(cand_p)
                if cand_p.is_file() and cand_p.parent.resolve() == out_dir.resolve():
                    hold_dir.mkdir(parents=True, exist_ok=True)
                    dst = hold_dir / cand_p.name
                    cand_p.replace(dst)
                    held_moved.append(project.rel(dst))
            if held_moved:
                report["held_files"] = held_moved
                review_mod.write_report(project, report)
                print(f"COOKER HOLD {units[0].shot}: moved {len(held_moved)} remaining still(s) to _hold/", flush=True)
            if sheet.is_file():
                hold_dir.mkdir(parents=True, exist_ok=True)
                sheet.replace(hold_dir / f"held_{sheet.name}")
            (out_dir / f"{units[0].shot}_stills.json").write_text("{}\n", encoding="utf-8", newline="\n")
            return None, {}, report
        show_set = set(report.get("show") or [])
        sheet_out, index = _build_sheet(project, units, out_dir, show_only=show_set or None, cell_w=640, max_cols=2)
        return sheet_out, index, report

    sheet_out, index = _build_sheet(project, units, out_dir, show_only=None, cell_w=480, max_cols=4)
    if not sheet_only:
        guards.record_run(project, units, "stills", held=False)
    return sheet_out, index, None
