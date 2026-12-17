"""cooker cut: build the C8 Blender VSE edit.blend from conformed shot strips, and optionally render an excerpt or full cut."""
import json
import tempfile
from pathlib import Path

from . import blocking, shots
from .runtime import Runtime

RUNNER = Path(__file__).resolve().parents[1] / "blender" / "cut.py"


def edit_blend_path(project) -> Path:
    return project.root / project.config.get("edit", "edit/edit.blend")


def collect_clips(project) -> list[dict]:
    """Collect conformed shot strips (shots/<id>/edit/<unit>.mp4) in shot order."""
    clips = []
    for u in shots.load(project):
        strip = u.folder / "edit" / f"{u.id}.mp4"
        if strip.is_file():
            clips.append({"unit": u.id, "shot": u.shot, "path": str(strip.resolve()), "rel": project.rel(strip)})
    return clips


def _cut_config(project) -> dict:
    """Read optional declarative cut config (title, intertitles, end_card, audio) from edit/cut.yaml or project.yaml."""
    import yaml
    cfg = dict(project.config.get("cut") or {})
    cut_yaml = project.root / "edit" / "cut.yaml"
    if cut_yaml.is_file():
        loaded = yaml.safe_load(cut_yaml.read_text(encoding="utf-8")) or {}
        if isinstance(loaded, dict):
            cfg.update(loaded)
    return cfg


def build(project, *, render: bool = False, excerpt: float | None = None, out: str | Path | None = None, audio: str | Path | None = None) -> dict:
    """Assemble edit.blend from conformed strips and optionally render an excerpt or full cut via headless Blender."""
    rt = Runtime(project)
    sessions = rt.edit_sessions()
    if sessions:
        raise RuntimeError(
            f"edit session(s) open ({', '.join(sessions)}); close Blender before headless-saving edit.blend"
        )
    cfg = project.config.get("blender") or {}
    binary = cfg.get("binary")
    if not binary:
        raise ValueError("project.yaml needs blender.binary to build or render the cut")
    clips = collect_clips(project)
    if not clips:
        raise RuntimeError("no conformed shot strips found under shots/*/edit/*.mp4; run `cooker conform <shot>` first")

    blend_path = edit_blend_path(project)
    render_path = None
    if render:
        if out:
            p = Path(out)
            render_path = p if p.is_absolute() else (project.root / p)
        else:
            suffix = f"_excerpt_{int(round(float(excerpt)))}s" if excerpt else "_cut"
            render_path = blend_path.parent / f"{blend_path.stem}{suffix}.mp4"

    cut_cfg = _cut_config(project)
    raw_audio = audio or cut_cfg.get("audio")
    audio_abs = None
    if raw_audio:
        ap = Path(raw_audio)
        ap = ap if ap.is_absolute() else (project.root / ap)
        if ap.is_file():
            audio_abs = str(ap.resolve())
    cards = {k: cut_cfg[k] for k in ("title", "intertitles", "end_card") if k in cut_cfg}
    manifest = {
        "edit_blend": str(blend_path),
        "fps": int(project.config.get("fps", 24)),
        "size": list(project.config.get("working_size", [1280, 720])),
        "clips": [{"unit": c["unit"], "shot": c["shot"], "path": c["path"]} for c in clips],
        "cards": cards or None,
        "audio": audio_abs,
        "render_out": str(render_path) if render_path else None,
        "excerpt_seconds": float(excerpt) if excerpt else None,
    }
    tmp_dir = project.root / ".media-cooker" / "tmp"
    tmp_dir.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile("w", suffix=".json", dir=tmp_dir, delete=False, encoding="utf-8", newline="\n") as f:
        json.dump(manifest, f)
        manifest_path = Path(f.name)
    cmd = [binary, "-b", "--factory-startup", "-P", str(RUNNER), "--", "--manifest", str(manifest_path)]
    try:
        proc = blocking._run_blender(cmd)
    finally:
        manifest_path.unlink(missing_ok=True)
    if proc.returncode:
        tail = "\n".join((proc.stdout + proc.stderr).splitlines()[-30:])
        raise RuntimeError(f"Blender cut build/render failed (exit {proc.returncode}):\n{tail}")
    return {
        "edit_blend": project.rel(blend_path),
        "strips": [c["rel"] for c in clips],
        "rendered": project.rel(render_path) if render_path and render_path.is_file() else (str(render_path) if render_path else None),
        "excerpt_seconds": float(excerpt) if excerpt else None,
    }
