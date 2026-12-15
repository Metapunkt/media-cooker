"""cooker block: board and blocking frames for units, rendered headlessly in Blender through the project's hook."""
import json
import subprocess
import tempfile
from pathlib import Path

RUNNER = Path(__file__).resolve().parents[1] / "blender" / "board.py"


def manifest(project, units, passes):
    """One Blender run per shot: every unit of the shot with its camera, blocking and states."""
    out_units = []
    for u in units:
        states = list((u.data.get("blocking") or {}).get("states") or {"frame": {}})
        out_units.append({"id": u.id, "shot": u.shot, "costume": u.data.get("costume", u.parent.get("costume")),
                          "camera": u.data["camera"], "blocking": u.data.get("blocking", {}), "states": states})
    return {"hook": str(project.root / project.config["blender"]["hook"]), "out": str(units[0].folder / "blocking"),
            "size": project.config.get("working_size", [1280, 720]), "passes": passes, "units": out_units}


def render(project, units, passes=("grey", "preview", "matte", "plate")):
    cfg = project.config.get("blender", {})
    if not cfg.get("binary") or not cfg.get("hook"):
        raise ValueError("project.yaml needs blender.binary and blender.hook")
    by_shot = {}
    for u in units:
        if "camera" not in u.data:
            raise ValueError(f"{u.id} has no camera in shot.yaml")
        by_shot.setdefault(u.shot, []).append(u)
    outputs = []
    for group in by_shot.values():
        m = manifest(project, group, list(passes))
        tmp_dir = project.root / ".media-cooker" / "tmp"
        tmp_dir.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile("w", suffix=".json", dir=tmp_dir, delete=False, encoding="utf-8", newline="\n") as f:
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
