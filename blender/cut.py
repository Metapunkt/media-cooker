"""Build (and optionally render) the C8 Blender VSE edit timeline from conformed shot strips:

  blender -b --factory-startup -P blender/cut.py -- --manifest <manifest.json>

Manifest keys:
  edit_blend: absolute path to save edit.blend
  fps: int
  size: [w, h]
  clips: [{"unit": str, "shot": str, "path": str}, ...]
  cards: optional {"title": {...}, "intertitles": [{"before": shot, ...}], "end_card": {...}}
  audio: optional absolute path to project score WAV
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
    # Keep Standard view transform so AgX does not shift graded clips or cards
    scene.view_settings.view_transform = "Standard"
    scene.view_settings.look = "None"
    if out_path:
        scene.render.filepath = str(out_path)
        scene.render.image_settings.file_format = "FFMPEG"
        scene.render.ffmpeg.format = "MPEG4"
        scene.render.ffmpeg.codec = "H264"
        scene.render.ffmpeg.constant_rate_factor = "MEDIUM"
        scene.render.ffmpeg.audio_codec = "AAC"


def _add_card(strips, name, cfg, frame_start, fps):
    """Place a black color strip + centered text strip on VSE channels 2 and 3."""
    dur = max(1, int(round(float(cfg.get("seconds", 3.0)) * fps)))
    bg = strips.new_effect(
        name=f"{name}_bg", type="COLOR", channel=2,
        frame_start=frame_start, frame_end=frame_start + dur,
    )
    bg.color = (0.0, 0.0, 0.0)
    txt = strips.new_effect(
        name=f"{name}_txt", type="TEXT", channel=3,
        frame_start=frame_start, frame_end=frame_start + dur,
    )
    txt.text = str(cfg.get("text") or "")
    txt.font_size = float(cfg.get("font_size", 42))
    txt.location = (0.5, 0.5)
    txt.blend_type = "ALPHA_OVER"
    return dur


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

    cards = manifest.get("cards") or {}
    intertitles = {str(it.get("before")): it for it in (cards.get("intertitles") or []) if isinstance(it, dict) and it.get("before")}

    frame = 1
    placed = 0
    if isinstance(cards.get("title"), dict) and cards["title"].get("text"):
        frame += _add_card(strips, "title_card", cards["title"], frame, fps)

    for clip in manifest.get("clips", []):
        shot_id = str(clip.get("shot") or clip.get("unit"))
        if shot_id in intertitles:
            frame += _add_card(strips, f"intertitle_{shot_id}", intertitles.pop(shot_id), frame, fps)
        p = Path(clip["path"])
        if not p.is_file():
            continue
        movie = strips.new_movie(name=str(clip["unit"]), filepath=str(p), channel=2, frame_start=frame)
        dur = max(1, int(movie.frame_final_duration))
        if not manifest.get("audio"):
            try:
                strips.new_sound(name=f"{clip['unit']}_audio", filepath=str(p), channel=1, frame_start=frame)
            except Exception:
                pass
        frame += dur
        placed += 1

    if isinstance(cards.get("end_card"), dict) and cards["end_card"].get("text"):
        frame += _add_card(strips, "end_card", cards["end_card"], frame, fps)
        hold_s = float(cards["end_card"].get("hold_black_seconds", 0.0) or 0.0)
        if hold_s > 0:
            hold_f = max(1, int(round(hold_s * fps)))
            bg = strips.new_effect(name="end_black_hold", type="COLOR", channel=2, frame_start=frame, frame_end=frame + hold_f)
            bg.color = (0.0, 0.0, 0.0)
            frame += hold_f

    if manifest.get("audio") and Path(manifest["audio"]).is_file():
        strips.new_sound(name="project_score", filepath=str(manifest["audio"]), channel=1, frame_start=1)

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
