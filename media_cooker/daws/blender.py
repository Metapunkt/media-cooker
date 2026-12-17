"""The Blender video sequence editor: one sound strip per stem, section markers, mixdown for the mix.

The session .blend is a normal VSE scene at the project's fps, so a music video's picture can be cut on top of it.
"""
import json
import subprocess
from pathlib import Path

NAME = "blender"
SUFFIX = ".blend"
SCRIPT = Path(__file__).resolve().parents[2] / "blender" / "song_session.py"


def binary(project):
    exe = (project.config.get("blender") or {}).get("binary")
    if exe and Path(exe).expanduser().is_file():
        return str(Path(exe).expanduser())
    return None


def _blender(project, *args):
    exe = binary(project)
    if not exe:
        raise RuntimeError("Blender not found: set blender.binary in project.yaml")
    subprocess.run([exe, "-b", "--factory-startup", "--python", str(SCRIPT), "--", *args], check=True,
                   stdin=subprocess.DEVNULL)


def build(project, session, path):
    spec = Path(path).with_suffix(".build.json")
    spec.write_text(json.dumps(session | {"fps": project.config.get("fps", 24)}), encoding="utf-8", newline="\n")
    try:
        _blender(project, "build", str(spec), str(path))
    finally:
        spec.unlink(missing_ok=True)
    return Path(path)


def render(project, path, out):
    _blender(project, "render", str(path), str(out))
    return Path(out)
