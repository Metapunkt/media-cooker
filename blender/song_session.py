"""Headless Blender side of a song session (media_cooker.daws.blender).

    blender -b --factory-startup --python song_session.py -- build <session.build.json> <out.blend>
    blender -b --factory-startup --python song_session.py -- render <session.blend> <out.wav>
"""
import json
import sys

import bpy


def build(spec_path, out):
    s = json.load(open(spec_path, encoding="utf-8"))
    scene = bpy.context.scene
    scene.name = s.get("title") or "Song"
    scene.render.fps = int(s["fps"])
    scene.render.fps_base = 1.0
    scene.frame_start = 1
    scene.frame_end = 1 + int(round(s["duration_s"] * scene.render.fps))
    seq = scene.sequence_editor_create()
    strips = seq.strips if hasattr(seq, "strips") else seq.sequences
    for ch, t in enumerate(s["tracks"], 1):
        strip = strips.new_sound(name=t["name"], filepath=t["file"], channel=ch, frame_start=1)
        strip.volume = 10 ** (t.get("gain_db", 0.0) / 20)
        strip.mute = bool(t.get("muted"))
    for m in s["markers"]:
        scene.timeline_markers.new(m["name"], frame=1 + int(round(m["time_s"] * scene.render.fps)))
    bpy.ops.wm.save_as_mainfile(filepath=out)


def render(blend, out):
    """Mix the scene's unmuted sound strips as the director left them: file, position, trims and volume.
    bpy.ops.sound.mixdown writes a single buffer in background mode (Blender 5.2), so the mix is built with aud.
    Animated volume and fades are not followed."""
    import aud
    bpy.ops.wm.open_mainfile(filepath=blend)
    scene = bpy.context.scene
    fps = scene.render.fps / scene.render.fps_base
    strips = scene.sequence_editor.strips_all if hasattr(scene.sequence_editor, "strips_all") \
        else scene.sequence_editor.sequences_all
    mix = None
    for s in strips:
        if s.type != "SOUND" or s.mute or s.sound is None:
            continue
        left, right = (s.left_handle, s.right_handle) if hasattr(s, "left_handle") else \
            (s.frame_final_start, s.frame_final_end)
        trim = s.left_handle_offset if hasattr(s, "left_handle_offset") else s.frame_offset_start
        start = (left - scene.frame_start) / fps
        offset = trim / fps
        length = (right - left) / fps
        if start < 0:
            offset, length, start = offset - start, length + start, 0.0
        snd = aud.Sound(bpy.path.abspath(s.sound.filepath)).rechannel(2).resample(48000, False)
        snd = snd.limit(offset, offset + length).volume(s.volume * scene.audio_volume).delay(start)
        mix = snd if mix is None else mix.mix(snd)
    if mix is None:
        raise SystemExit("no unmuted sound strips to mix")
    end = (scene.frame_end + 1 - scene.frame_start) / fps
    mix.limit(0.0, end).write(out, 48000, 2, aud.FORMAT_S24, aud.CONTAINER_WAV, aud.CODEC_PCM, 0, 4096)


if __name__ == "__main__":
    argv = sys.argv[sys.argv.index("--") + 1:]
    {"build": build, "render": render}[argv[0]](*argv[1:])
