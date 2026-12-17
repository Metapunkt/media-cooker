"""Build (and optionally render) the C8 Blender VSE edit timeline from conformed shot strips:

  blender -b --factory-startup -P blender/cut.py -- --manifest <manifest.json>

Manifest keys:
  edit_blend: absolute path to save edit.blend
  fps: int
  size: [w, h]
  clips: [{"unit": str, "path": str}, ...]
  render_out: optional absolute path to render MP4
  excerpt_seconds: optional float (render only the first N seconds)
"""
import json
import sys
from pathlib import Path

import bpy


def _configure_render(scene, fps, size, out_path):
    scene.render.fps = int(fps)
    scene.render.fps_base = 1.0
    scene.render.resolution_x, scene.render.resolution_y = int(size[0]), int(size[1])
    scene.render.resolution_percentage = 100
    scene.render.use_sequencer = True
    if out_path:
        scene.render.filepath = str(out_path)
        scene.render.image_settings.file_format = "FFMPEG"
        scene.render.ffmpeg.format = "MPEG4"
        scene.render.ffmpeg.codec = "H264"
        scene.render.ffmpeg.constant_rate_factor = "MEDIUM"
        scene.render.ffmpeg.audio_codec = "AAC"


def main():
    argv = sys.argv[sys.argv.index("--") + 1:] if "--" in sys.argv else []
    manifest = json.loads(Path(argv[argv.index("--manifest") + 1]).read_text(encoding="utf-8"))

    scene = bpy.context.scene
    if not scene.sequence_editor:
        scene.sequence_editor_create()
    seq = scene.sequence_editor
    strips = getattr(seq, "strips", None)
    if strips is None:
        strips = seq.sequences

    for s in list(strips):
        strips.remove(s)

    fps = int(manifest.get("fps", 24))
    size = manifest.get("size", [1280, 720])
    _configure_render(scene, fps, size, manifest.get("render_out"))

    frame = 1
    placed = 0
    for clip in manifest.get("clips", []):
        p = Path(clip["path"])
        if not p.is_file():
            continue
        movie = strips.new_movie(name=str(clip["unit"]), filepath=str(p), channel=2, frame_start=frame)
        dur = max(1, int(movie.frame_final_duration))
        try:
            strips.new_sound(name=f"{clip['unit']}_audio", filepath=str(p), channel=1, frame_start=frame)
        except Exception:
            pass
        frame += dur
        placed += 1

    scene.frame_start = 1
    total_end = max(1, frame - 1)
    excerpt = manifest.get("excerpt_seconds")
    if excerpt:
        scene.frame_end = min(total_end, max(1, int(round(float(excerpt) * fps))))
    else:
        scene.frame_end = total_end

    edit_blend = Path(manifest["edit_blend"])
    edit_blend.parent.mkdir(parents=True, exist_ok=True)
    bpy.ops.wm.save_as_mainfile(filepath=str(edit_blend))
    print(f"COOKER EDIT_BLEND {edit_blend} strips={placed} frames={total_end}", flush=True)

    render_out = manifest.get("render_out")
    if render_out:
        Path(render_out).parent.mkdir(parents=True, exist_ok=True)
        bpy.ops.render.render(animation=True)
        print(f"COOKER CUT {render_out}", flush=True)


if __name__ == "__main__":
    main()
