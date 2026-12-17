"""Finding and loading a project: the folder that holds project.yaml."""
import os
from pathlib import Path

import yaml


class ProjectError(Exception):
    pass


class Project:
    def __init__(self, root):
        self.root = Path(root).resolve()
        cfg_path = self.root / "project.yaml"
        try:
            raw = yaml.safe_load(cfg_path.read_text(encoding="utf-8"))
        except yaml.YAMLError as e:
            raise ProjectError(f"malformed project.yaml ({cfg_path}): {e}") from None
        if raw is None:
            raw = {}
        if not isinstance(raw, dict):
            raise ProjectError(f"project.yaml ({cfg_path}) must be a YAML mapping, got {type(raw).__name__}")
        self.config = raw
        self.name = self.config.get("name", self.root.name)
        self.log = self.root / "decisions.log"
        self.shots_dir = self.root / "shots"

    def rel(self, path):
        """A path relative to the project root, as stored in the decisions log."""
        p = Path(path)
        if not p.is_absolute():
            cand = self.root / p
            p = cand if cand.exists() or not (Path.cwd() / p).exists() else Path.cwd() / p
        return p.resolve().relative_to(self.root).as_posix()


def create(folder, kind="song", name=None):
    """A new project folder with a project.yaml. ComfyUI and Blender are filled in from COOKER_COMFY_ROOT and
    COOKER_BLENDER (or blender on PATH) when they are set; otherwise edit them in by hand."""
    import json
    import shutil
    if kind == "video":
        kind = "film"
    if kind not in ("song", "music_video", "film"):
        raise ProjectError(f"unknown project kind {kind!r}; choose song, music_video, film, or video")
    root = Path(folder).expanduser().resolve()
    if (root / "project.yaml").exists():
        raise ProjectError(f"{root} already has a project.yaml")
    root.mkdir(parents=True, exist_ok=True)
    comfy = os.environ.get("COOKER_COMFY_ROOT", "")
    from .compat import find_blender
    blender = find_blender()
    if kind == "film":
        (root / "project.yaml").write_text(f"""name: {json.dumps(name or root.name)}
kind: film                  # song | music_video (a song, then picture cut to it) | film
fps: 24                     # lock at project start; changing later desyncs a frame-laid cut unless you retime strips
working_size: [1280, 720]   # Qwen still working resolution (w, h)

set: sets/set.blend         # Blender blocking set
edit: edit/edit.blend       # Blender VSE edit timeline

comfy:
  url: http://127.0.0.1:8188
  root: {json.dumps(comfy)}       # the ComfyUI folder (holds input/, output/, user/)

blender:
  binary: {json.dumps(blender)}   # headless Blender binary for blocking boards and VSE edit
  # hook: sets/board_hook.py      # optional per-project Blender blocking hook

# still_style: "35mm cinema still, natural grain, practical lighting."
# cast: {{}}
# models:                   # optional per-stage model overrides (GGUF files auto-select UnetLoaderGGUF / CLIPLoaderGGUF)
#   still:
#     unet: qwen_image_edit_2511_fp8mixed.safetensors
#   i2v:
#     unet: ltx-2.5-22b-distilled-transformer-comfy-int8-convrot.safetensors

# allow_paid_nodes: false   # ComfyUI API nodes cost credits: true, or a list of node classes, to opt in
""", encoding="utf-8", newline="\n")
        made = ["project.yaml"]
        for d in ("shots", "casting", "sets", "edit", "metaprompts", "recipes"):
            (root / d).mkdir(exist_ok=True)
            made.append(f"{d}/")
        (root / "decisions.log").touch()
        made.append("decisions.log")
        return {"project": str(root), "kind": kind, "made": made}

    (root / "project.yaml").write_text(f"""name: {json.dumps(name or root.name)}
kind: {kind}                # song | music_video (a song, then picture cut to it) | film
fps: 24                     # lock at project start; changing later desyncs a frame-laid cut unless you retime strips

comfy:
  url: http://127.0.0.1:8188
  root: {json.dumps(comfy)}       # the ComfyUI folder (holds input/, output/, user/)

blender:
  binary: {json.dumps(blender)}   # needed for the Blender session and for picture

music:
  daw: blender              # blender | lmms: where `song session` lays out the final take's stems
  options: {{}}               # YuE2 options for every song; on a GPU under 20 GB: {{low_vram: true, offload: "on"}}
  # lmms: {{binary: ~/Applications/lmms.AppImage}}
  # demucs_python: /path/to/python-with-demucs   # optional 4-stem split at archive
  # allow_downloads: false  # YuE2 may never fetch models unless this is true

# allow_paid_nodes: false   # ComfyUI API nodes cost credits: true, or a list of node classes, to opt in

# video:
#   fx_python: /path/to/python   # cv2, numpy, scipy for `cooker fx` (ComfyUI's venv is found on its own)
""", encoding="utf-8", newline="\n")
    (root / "songs").mkdir(exist_ok=True)
    if kind == "music_video":
        (root / "shots").mkdir(exist_ok=True)
    (root / "decisions.log").touch()
    return {"project": str(root), "kind": kind, "made": ["project.yaml", "songs/", "decisions.log"]
            + (["shots/"] if kind == "music_video" else [])}


def find(start=None):
    """The project named by --project or COOKER_PROJECT, else the nearest project.yaml above the working directory."""
    if start is None:
        start = os.environ.get("COOKER_PROJECT")
    if start is not None:
        root = Path(start)
        if not (root / "project.yaml").is_file():
            if (root / "production" / "project.yaml").is_file():
                return Project(root / "production")
            raise ProjectError(f"no project.yaml in {root}")
        return Project(root)
    here = Path.cwd().resolve()
    for d in (here, *here.parents):
        if (d / "project.yaml").is_file():
            return Project(d)
        if (d / "production" / "project.yaml").is_file():
            return Project(d / "production")
    raise ProjectError("no project.yaml found here or above; pass --project")
