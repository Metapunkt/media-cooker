"""cooker takes: run a shot's prompt book (after C6) and make one contact sheet: a row per take, frames across its length,
with the face's likeness on the last frame where a face is visible (identity drift shows at the end of a take)."""
import subprocess
import time

from . import faces, gates, guards, identity, recipes, sheets
from .adapters import i2v, preserve, talk
from .comfy import Comfy

STRIP = (0.0, 0.25, 0.5, 0.75, 1.0)
INSPECT_STRIP = (0.0, 0.125, 0.25, 0.375, 0.5, 0.625, 0.75, 0.875, 1.0)


def strip(video, out_dir, frames, fps, points=STRIP):
    paths = []
    for f in points:
        t = min(f * (frames - 1), max(0, frames - 2)) / fps
        p = out_dir / f"{video.stem}_{int(round(f * 100)):03d}.png"
        subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-ss", f"{t:.3f}", "-i", str(video), "-frames:v", "1", str(p)],
                       check=True)
        paths.append(p)
    return paths


def row(project, unit, video, work, frames, fps):
    """A contact-sheet row: frames across the take, with the likeness of the last one where a face shows."""
    cells = strip(video, work, frames, fps)
    caption = f"{video.stem}"
    if unit.data.get("face_visible", True):
        r = faces.check(project, [cells[-1]]).get(str(cells[-1].resolve()), {})
        if r.get("sim") is not None:
            caption += f"   end likeness {r['sim']:.2f}, yaw {r['yaw']:+.0f}"
    return caption, [(c, f"{f:.0%}") for c, f in zip(cells, STRIP)]


def run(project, units, only_seeds=None):
    for u in units:
        gates.require(project, u, "C6")
        gates.verify_take_inputs(project, u)
    guards.rounds(project, units, "takes", only_seeds)
    guards.voided.clear()
    comfy = Comfy(project)
    fps = project.config.get("fps", 24)
    out_dir = units[0].folder / "takes"
    work = out_dir / "_frames"
    work.mkdir(parents=True, exist_ok=True)
    rows, made, failed = [], [], []
    comfy.free(unload=True)
    for u in units:
        t = u.data["take"]
        if u.route == "talk":
            audio = project.root / t["audio"]
            frames = talk.frames_for(audio, fps)
            prompt = identity.prompt(project, u, t["prompt"])
            neg = talk.NEG + (", " + " ".join(t["negative"].split()) if t.get("negative") else "")
            for seed in only_seeds or t.get("seeds", [1, 2, 3]):
                t0 = time.time()
                try:
                    talk_models = recipes.resolve_models(project, "talk", talk.MODELS)
                    video = talk.take(comfy, project.root / t["start"], audio, prompt, neg, seed, f"cooker/{u.id}",
                                      out_dir / f"{u.id}_{t.get('name', 's')}{seed}.mp4", fps,
                                      audio_scale=t.get("audio_scale", 1.0), models=talk_models,
                                      mux_audio=project.root / t["mux_audio"] if t.get("mux_audio") else None)
                except RuntimeError as e:      # one bad window costs one seed, not the run
                    print(f"COOKER FAILED {e}", flush=True)
                    failed.append(str(e))
                    continue
                if guards.void(video):
                    continue
                print(f"COOKER TAKE {video} {time.time() - t0:.0f}s", flush=True)
                made.append(video)
            continue
        i2v_models = i2v.resolve_models(project)
        i2v_size = i2v.size_for(project, t, i2v_models)
        frames = t.get("frames") or i2v.frames_for(u.data["duration"], fps)
        image = i2v.stage(comfy, project.root / t["start"], f"fk_{u.id}_start.png", size=i2v_size)
        neg = i2v.NEG + (", " + " ".join(t.get("negative", "").split()) if t.get("negative") else "")
        guides = []
        if t.get("end") and i2v.family(i2v_models) != "wan":
            end = i2v.stage(comfy, project.root / t["end"], f"fk_{u.id}_end.png", size=i2v_size)
            guides = [(end, t.get("end_at", -1), t.get("end_strength", 0.8))]
            if t.get("hold_strength") and t.get("end_at", -1) != -1:
                guides.append((end, -1, t["hold_strength"]))
        # Mid-roll prop / set-dressing locks (see adapters/preserve.py). Built once per unit.
        if i2v.family(i2v_models) != "wan":
            for path, idx, strength in preserve.build(project, u, t, frames, out_dir / "_preserve"):
                name = i2v.stage(comfy, path, f"fk_{u.id}_preserve_{path.stem}.png", size=i2v_size)
                guides.append((name, idx, strength))
        loras, triggers = [], []
        cast = project.config.get("cast") or {}
        for who in u.cast:
            c = cast.get(who) or {}
            if c.get("video_lora"):
                loras.append((c["video_lora"], float(c.get("video_lora_strength", 0.75))))
                if c.get("trigger"):
                    triggers.append(str(c["trigger"]).strip().rstrip(","))
            elif u.route == "i2v" and who:
                fam_label = "Wan" if i2v.family(i2v_models) == "wan" else "LTX"
                print(f"COOKER WARN {u.id}: cast.{who} has no video_lora - {fam_label} i2v may drift "
                      f"(still LoRA does not apply to takes)", flush=True)
        prompt = identity.prompt(project, u, t["prompt"])
        if triggers:
            head = " ".join(triggers)
            if not prompt.lower().startswith(head.lower()):
                prompt = f"{head}, {prompt}"
        from . import workspace
        for seed in only_seeds or t.get("seeds", [1, 2, 3, 4]):
            t0 = time.time()
            custom_loaded = workspace.load_custom_workflow(
                project, u, "take", seed=seed, prefix=f"cooker/{u.id}", prompt=prompt, negative=neg
            )
            if custom_loaded is not None:
                g, out_node = custom_loaded
                video = comfy.fetch(comfy.run(g), out_dir / f"{u.id}_{t.get('name', 's')}{seed}.mp4", node=out_node)
            else:
                if guides:
                    g = i2v.guided_graph(image, guides, prompt, neg, seed, f"cooker/{u.id}", frames, fps, size=i2v_size,
                                         strength=t.get("strength", 0.7), models=i2v_models, loras=loras)
                else:
                    g = i2v.graph(image, prompt, neg, seed, f"cooker/{u.id}", frames, fps, size=i2v_size,
                                  strength=t.get("strength", 0.7), models=i2v_models, loras=loras)
                video = comfy.fetch(comfy.run(g), out_dir / f"{u.id}_{t.get('name', 's')}{seed}.mp4", node="33")
            if t.get("audio"):
                talk.mux(video, project.root / t["audio"], frames, fps, video)
            if guards.void(video):
                continue
            print(f"COOKER TAKE {video} {time.time() - t0:.0f}s", flush=True)
            made.append(video)
    comfy.free(unload=True)
    if not made:
        raise RuntimeError("no take survived: " + "; ".join(failed + [guards.void_note()] if guards.voided else failed))
    for u in units:
        u_made = [v for v in made if u.owns(str(project.rel(v)))]
        if u_made:
            guards.record_provenance(project, u_made, source="cooker", kind="takes", unit_id=u.id)
    # Extract strip frames for newly made takes so the reviewer can inspect them before building the sheet
    for u in units:
        t = u.data["take"]
        frames = (talk.frames_for(project.root / t["audio"], fps) if u.route == "talk"
                  else t.get("frames") or i2v.frames_for(u.data["duration"], fps))
        for video in made:
            if u.owns(str(project.rel(video))):
                strip(video, work, frames, fps)

    from . import review as review_mod
    from .runtime import Runtime
    label = units[0].shot if len(units) > 1 else f"{units[0].id}_{units[0].data['take'].get('name', 's')}"
    sheet = out_dir / f"{label}_takes.png"
    reviewer_on = Runtime(project).reviewer()
    report = review_mod.after_generation(project, units[0].shot, candidates=made) if reviewer_on else None
    if reviewer_on and report is not None:
        quarantined = review_mod.quarantine_failed(project, report)
        if quarantined:
            report["quarantined"] = quarantined
            review_mod.write_report(project, report)
            print(f"COOKER QUARANTINE {units[0].shot}: moved {len(quarantined)} failing take(s) to _failed_gate/", flush=True)
        if report.get("action") == "inspect_required":
            if sheet.is_file():
                hold_dir = out_dir / "_hold"
                hold_dir.mkdir(parents=True, exist_ok=True)
                sheet.replace(hold_dir / f"pending_{sheet.name}")
            return made, None, report
        held = not bool(report.get("may_present"))
        guards.record_run(project, units, "takes", held=held)
        if held:
            held_moved = []
            hold_dir = out_dir / "_hold"
            for cand_p in made:
                if cand_p.is_file() and cand_p.parent.resolve() == out_dir.resolve():
                    hold_dir.mkdir(parents=True, exist_ok=True)
                    dst = hold_dir / cand_p.name
                    cand_p.replace(dst)
                    held_moved.append(project.rel(dst))
            if held_moved:
                report["held_files"] = held_moved
                review_mod.write_report(project, report)
                print(f"COOKER HOLD {units[0].shot}: moved {len(held_moved)} remaining take(s) to _hold/", flush=True)
            if sheet.is_file():
                hold_dir.mkdir(parents=True, exist_ok=True)
                sheet.replace(hold_dir / f"held_{sheet.name}")
            return made, None, report
    else:
        guards.record_run(project, units, "takes", held=False)

    show_set = set(report.get("show") or []) if (report and report.get("show")) else None
    sheet_out = rebuild_sheet(project, units, show_only=show_set)
    return made, sheet_out, report


def rebuild_sheet(project, units, *, show_only: set[str] | None = None):
    """Build or update the takes contact sheet from surviving (or show_only) takes on disk."""
    fps = int(project.config.get("fps", 24))
    out_dir = units[0].folder / "takes"
    work = out_dir / "_frames"
    label = units[0].shot if len(units) > 1 else f"{units[0].id}_{units[0].data['take'].get('name', 's')}"
    sheet = out_dir / f"{label}_takes.png"
    rows = []
    for u in units:
        t = u.data["take"]
        frames = (talk.frames_for(project.root / t["audio"], fps) if u.route == "talk"
                  else t.get("frames") or i2v.frames_for(u.data["duration"], fps))
        prefix = f"{u.id}_{t.get('name', 's')}"
        takes_list = [p for p in out_dir.glob(f"{prefix}*.mp4") if p.stem[len(prefix):].isdigit()]
        if show_only is not None:
            filtered = [p for p in takes_list if project.rel(p) in show_only]
            if filtered:
                takes_list = filtered
        for video in sorted(takes_list, key=lambda p: int(p.stem[len(prefix):])):
            rows.append(row(project, u, video, work, frames, fps))
    if rows:
        sheets.grid(rows, sheet, title=f"{units[0].shot} takes: frames at 0, 25, 50, 75, 100% of each take", cell_w=320)
    elif sheet.is_file():
        sheet.unlink()
    return sheet if sheet.is_file() else None
