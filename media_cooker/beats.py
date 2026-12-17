"""Beat-synced picture for a music video: the song's bar map drives a glow on an approved take, and retimes reference
footage so its accents land on beats. The image work is in pipeline/fx/ and runs with video.fx_python (a Python with
cv2, numpy and scipy, e.g. ComfyUI's venv); Cooker installs nothing.

A unit says where it sits in the song: song_at (seconds into the song where its take starts) and, if the project has
more than one song, song: <id>. The song needs its M4 pick and a bar map.
"""
import json
import subprocess
from pathlib import Path

from . import decisions, gates, songs
from .comfy import Comfy
from .compat import venv_python

FX = Path(__file__).resolve().parents[1] / "fx"
DWPOSE = ("custom_nodes/comfyui_controlnet_aux/ckpts/yzd-v/DWPose/yolox_l.onnx",
          "custom_nodes/comfyui_controlnet_aux/ckpts/hr16/DWPose-TorchScript-BatchSize5/dw-ll_ucoco_384_bs5.torchscript.pt")


def python(p):
    cfg = (p.config.get("video") or {}).get("fx_python")
    comfy = Path((p.config.get("comfy") or {}).get("root", "")).expanduser()
    for c in ([cfg] if cfg else []) + [venv_python(comfy / v) for v in ("comfyVenv", ".venv", "venv")]:
        if c and Path(c).expanduser().is_file():
            return str(Path(c).expanduser())
    raise ValueError("no Python for the beat effects: set video.fx_python in project.yaml to a Python with cv2, "
                     "numpy and scipy (ComfyUI's venv has them)")


def barmap(p, unit):
    sid = unit.data.get("song")
    ids = [s.id for s in songs.load(p)]
    if not sid:
        if len(ids) != 1:
            raise ValueError(f"{unit.id}: set song: <id> on the card (songs: {', '.join(ids) or 'none'})")
        sid = ids[0]
    song = songs.get(p, sid)
    if songs.final(p, song, decisions.read(p)).status != "approved":
        raise gates.GateError(f"song {sid} has no M4 pick yet")
    bm = song.folder / "barmap.json"
    if not bm.is_file():
        raise ValueError(f"song {sid} has no bar map: cooker song barmap {sid}")
    return json.loads(bm.read_text(encoding="utf-8"))


def _run(p, script, args):
    out = subprocess.run([python(p), str(FX / script), *map(str, args)], capture_output=True, text=True)
    if out.returncode:
        raise RuntimeError(f"{script}: {out.stderr.strip()[-400:]}")
    return json.loads(out.stdout.strip().splitlines()[-1])


def keypoints(p, take):
    comfy = Comfy(p)
    missing = [m for m in DWPOSE if not (comfy.root / m).is_file()]
    if missing:
        raise gates.GateError("DWPose would download its models (" + ", ".join(Path(m).name for m in missing)
                              + "); that needs the director's permission")
    cache = take.with_name(take.stem + "_kps.json")
    if cache.is_file():
        return cache
    g = {"vid": {"class_type": "VHS_LoadVideoPath", "inputs": {
             "video": str(take), "force_rate": 0, "custom_width": 0, "custom_height": 0,
             "frame_load_cap": 0, "skip_first_frames": 0, "select_every_nth": 1}},
         "pose": {"class_type": "DWPreprocessor", "inputs": {
             "image": ["vid", 0], "detect_hand": "disable", "detect_body": "enable", "detect_face": "disable",
             "resolution": 512, "bbox_detector": "yolox_l.onnx",
             "pose_estimator": "dw-ll_ucoco_384_bs5.torchscript.pt"}},
         "save": {"class_type": "SavePoseKpsAsJsonFile", "inputs": {
             "pose_kps": ["pose", 1], "filename_prefix": f"cooker/kps_{take.stem}"}}}
    comfy.run(g)
    found = sorted((comfy.root / "output" / "cooker").glob(f"kps_{take.stem}_*.json"), key=lambda f: f.stat().st_mtime)
    if not found:
        raise RuntimeError("DWPose saved no keypoints")
    cache.write_text(found[-1].read_text(encoding="utf-8"), encoding="utf-8", newline="\n")
    return cache


def glow(p, unit, take=None, region="frame", mask=None, gain=1.2, threshold=120):
    """On the unit's C7-approved take only; the result is a new file the director approves at C7 to use it."""
    s = gates.state(p, "C7", unit)
    approved = [f for f in (s.record or {}).get("files", {}) if unit.owns(f)] if s.status == "approved" else []
    if not approved:
        raise gates.GateError(f"{unit.id}: glow is polish on the picked take; C7 is {s.status}")
    take = take or approved[0]
    if take not in approved:
        raise gates.GateError(f"{take} is not {unit.id}'s approved take ({', '.join(approved)})")
    if unit.data.get("song_at") is None:
        raise ValueError(f"{unit.id}: set song_at on the card, the second of the song where this take starts")
    bm = barmap(p, unit)
    src = p.root / take
    out = src.with_name(src.stem + "_glow.mp4")
    args = ["--take", src, "--out", out, "--song-start", unit.data["song_at"], "--bpm", bm["bpm"],
            "--bar0", bm["bar0_s"], "--beats-per-bar", bm["meter"].split("/")[0], "--gain", gain,
            "--threshold", threshold]
    if region == "chest":
        args += ["--kps", keypoints(p, src)]
    elif mask:
        args += ["--mask", p.root / mask]
    info = _run(p, "glow.py", args)
    note = "approve it at C7 to use it in the cut"
    if info.get("frames_without_body"):
        note = f"{info['frames_without_body']} of {info['frames']} frames had no body found; " + note
    return {"made": [p.rel(out)], "note": note}


def warp(p, unit, ref, start, frames=81, fps=16, mirror=False):
    """Reference footage retimed to the song's beat, for a pose-driven take of this unit."""
    bm = barmap(p, unit)
    out = unit.folder / "ref" / f"{unit.id}_warp.mp4"
    out.parent.mkdir(exist_ok=True)
    args = ["--ref", p.root / ref, "--start", start, "--beat", 60.0 / bm["bpm"], "--frames", frames, "--fps", fps,
            "--out", out] + (["--mirror"] if mirror else [])
    info = _run(p, "beatwarp.py", args)
    return {"made": [p.rel(out)], "note": f"speed {info['speed_min']}x to {info['speed_max']}x",
            "anchors": info["anchors"]}
