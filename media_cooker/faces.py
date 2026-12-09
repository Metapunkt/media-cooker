"""Face checks through the project's own tool (project.yaml face_check: a command that takes image paths and prints
one JSON line per image with "image", "sim" (likeness to the cast anchor), "bbox" and "yaw").
Also: reframing a candidate so its face sits where the board put it."""
import json
import subprocess
from pathlib import Path

from PIL import Image


def check(project, paths):
    cmd = project.config.get("face_check")
    if not cmd or not paths:
        return {}
    argv = [str(project.root / a) if (project.root / a).exists() else a for a in cmd.split()]
    out = subprocess.run(argv + [str(Path(p).resolve()) for p in paths], capture_output=True, text=True, cwd=project.root)
    res = {}
    for line in out.stdout.splitlines():
        if line.startswith("{"):
            r = json.loads(line)
            res[str(Path(r["image"]).resolve())] = r
    return res


def match_board(src, dst, face, board_face, board_size, out_size):
    """Crop src to out_size's aspect so the face has the board's position and height, then scale to out_size.
    Returns the scale factor applied (above 1 means upscaled)."""
    im = Image.open(src).convert("RGB")
    W, H = im.size
    bw, bh = board_size
    aspect = out_size[0] / out_size[1]
    frac_h = (board_face[3] - board_face[1]) / bh
    cx_n, cy_n = (board_face[0] + board_face[2]) / 2 / bw, (board_face[1] + board_face[3]) / 2 / bh
    crop_h = min(H, W / aspect, (face[3] - face[1]) / frac_h)
    crop_w = crop_h * aspect
    fx, fy = (face[0] + face[2]) / 2, (face[1] + face[3]) / 2
    x0 = min(max(fx - cx_n * crop_w, 0), W - crop_w)
    y0 = min(max(fy - cy_n * crop_h, 0), H - crop_h)
    im.crop((round(x0), round(y0), round(x0 + crop_w), round(y0 + crop_h))).resize(out_size, Image.LANCZOS).save(dst)
    return out_size[1] / crop_h
