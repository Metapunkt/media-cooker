"""cooker block: board and blocking frames for units, rendered headlessly in Blender through the project's hook."""
import datetime
import json
import shutil
import subprocess
import tempfile
from pathlib import Path

from . import gates

RUNNER = Path(__file__).resolve().parents[1] / "blender" / "board.py"
BOARD_PASSES = {"preview", "grey"}


def manifest(project, units, passes):
    """One Blender run per shot: every unit of the shot with its camera, blocking and states."""
    out_units = []
    for u in units:
        states = list((u.data.get("blocking") or {}).get("states") or {"frame": {}})
        out_units.append({"id": u.id, "shot": u.shot, "costume": u.data.get("costume", u.parent.get("costume")),
                          "camera": u.data["camera"], "blocking": u.data.get("blocking", {}), "states": states})
    return {"hook": str(project.root / project.config["blender"]["hook"]), "out": str(units[0].folder / "blocking"),
            "size": project.config.get("working_size", [1280, 720]), "passes": passes, "units": out_units}


def _target_files(unit, passes):
    states = list((unit.data.get("blocking") or {}).get("states") or {"frame": {}})
    blk = unit.folder / "blocking"
    out = [blk / f"{unit.id}_{st}_{p}.png" for st in states for p in passes]
    if blk.is_dir():
        seen = set(out)
        for p in passes:
            for existing in sorted(blk.glob(f"{unit.id}_*_{p}.png")):
                if existing not in seen:
                    out.append(existing)
                    seen.add(existing)
    return out


def _archive_existing(units, passes):
    """Snapshot any existing blocking passes into blocking/_history/ before overwriting them."""
    stamp = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
    archived = []
    for u in units:
        for path in _target_files(u, passes):
            if not path.is_file():
                continue
            hist = path.parent / "_history"
            hist.mkdir(parents=True, exist_ok=True)
            dst = hist / f"{stamp}_{path.name}"
            idx = 1
            while dst.exists():
                dst = hist / f"{stamp}_{idx}_{path.name}"
                idx += 1
            shutil.copy2(path, dst)
            archived.append(dst)
    return archived


def _guard_approved(project, units, passes, force=False):
    """Refuse overwriting C4-approved board previews unless --force or the board was explicitly dirtied."""
    if force or not (BOARD_PASSES & set(passes)):
        return
    for u in units:
        dirty = project.root / ".media-cooker" / "tmp" / f"block_dirty_{u.shot}"
        if dirty.is_file():
            continue
        c4 = gates.unit_states(project, u)[0]
        if c4.status != "approved":
            continue
        existing = [p.name for p in _target_files(u, BOARD_PASSES & set(passes)) if p.is_file()]
        if existing:
            raise gates.GateError(
                f"{u.id}: C4 board is already approved ({', '.join(existing)}). "
                "Refusing to overwrite an approved board: pass --force (or reject C4 / edit camera or blocking) "
                "to re-render; previous boards are archived under blocking/_history/."
            )


def render(project, units, passes=("grey", "preview", "matte", "plate"), force=False):
    cfg = project.config.get("blender", {})
    if not cfg.get("binary") or not cfg.get("hook"):
        raise ValueError("project.yaml needs blender.binary and blender.hook")
    passes = list(passes)
    by_shot = {}
    for u in units:
        if "camera" not in u.data:
            raise ValueError(f"{u.id} has no camera in shot.yaml")
        by_shot.setdefault(u.shot, []).append(u)
    _guard_approved(project, units, passes, force=force)
    _archive_existing(units, passes)
    outputs = []
    for group in by_shot.values():
        m = manifest(project, group, passes)
        tmp_dir = project.root / ".media-cooker" / "tmp"
        tmp_dir.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile("w", suffix=".json", dir=tmp_dir, delete=False) as f:
            json.dump(m, f)
        cmd = [cfg["binary"], "-b", "--factory-startup", str(project.root / project.config["set"]), "-P", str(RUNNER),
               "--", "--manifest", f.name]
        proc = subprocess.run(cmd, capture_output=True, text=True)
        Path(f.name).unlink(missing_ok=True)
        made = [line.split(" ", 2)[2] for line in proc.stdout.splitlines() if line.startswith("COOKER RENDERED ")]
        if proc.returncode or len(made) != sum(len(u["states"]) for u in m["units"]) * len(passes):
            tail = "\n".join((proc.stdout + proc.stderr).splitlines()[-30:])
            raise RuntimeError(f"Blender blocking render failed (exit {proc.returncode}):\n{tail}")
        outputs += made
    return outputs
