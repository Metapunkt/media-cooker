"""The Song panel: a song's brief (M1), rounds of takes (M2 go, M3 verdicts) and final pick (M4), then polish and
delivery. Every button is a `cooker song ...` or `cooker approve ...` command, like the film panels.
"""
import json
from pathlib import Path

import bpy
from bpy.props import BoolProperty, EnumProperty, FloatProperty, StringProperty

from . import client
from .client import state

ICON = {"approved": "CHECKMARK", "rejected": "X", "pending": "DOT", "changed": "ERROR", "blocked": "LOCKED",
        "stale": "TIME"}
VERDICT = {"approved": "close", "rejected": "not close", "pending": "no verdict", "changed": "changed"}
REVIEW_CHANNEL = 10
SONG_CHANNEL = 5

selected = set()
_items = []


def songs():
    return (state["status"] or {}).get("songs") or []


def current():
    sid = getattr(bpy.context.window_manager, "cooker_song", "")
    return next((s for s in songs() if s["id"] == sid), None)


def song_items(self, context):
    _items[:] = [(s["id"], s["id"], s["title"]) for s in songs()] or [("", "no songs", "")]
    return _items


def on_song(self, context):
    selected.clear()


def picked(ext):
    return sorted(f for f in selected if f.endswith(ext))


def take_round(song, path):
    return next((r for r in song["rounds"] for t in r["takes"] if t["file"] == path), None)


def abs_path(rel):
    root = client.project_root()
    return str(root / rel) if root else rel


# operators

class COOKER_OT_song_select(bpy.types.Operator):
    bl_idname = "cooker.song_select"
    bl_label = "Select"
    bl_description = "Select or deselect this score or take for the next action or decision"
    path: StringProperty()

    def execute(self, context):
        selected.symmetric_difference_update({self.path})
        return {"FINISHED"}


class COOKER_OT_song_open(bpy.types.Operator):
    bl_idname = "cooker.song_open"
    bl_label = "Open"
    bl_description = "Text opens in the Text Editor (save with Alt+S); audio plays in the system player"
    path: StringProperty()

    def execute(self, context):
        f = abs_path(self.path)
        if f.endswith((".yaml", ".txt", ".abc", ".json")):
            text = bpy.data.texts.load(f, internal=False)
            for area in context.screen.areas:
                if area.type == "TEXT_EDITOR":
                    area.spaces.active.text = text
                    break
            else:
                self.report({"INFO"}, f"opened {Path(f).name} as a text block; show it in a Text Editor")
        else:
            bpy.ops.wm.path_open(filepath=f)
        return {"FINISHED"}


class COOKER_OT_song_action(bpy.types.Operator):
    bl_idname = "cooker.song_action"
    bl_label = "Song"
    bl_description = "Run this song step; steps that use the GPU or Blender go to the job queue"
    action: StringProperty()

    @classmethod
    def description(cls, context, properties):
        return {"check": "Advice on the style tags and lyrics (never decides)",
                "doctor": "Check, read-only, that ComfyUI, the YuE2 nodes and model, ffmpeg and the DAWs are there",
                "plan": "Plan this round's scores (no audio)",
                "round": "Open the next round with the one change written above",
                "render": "Render a take from the selected score (needs M2 go listing it)",
                "retake": "Edit Track retake of the bars above on the selected take (a take called close)",
                "tempo": "Write a copy of the selected score at the BPM above",
                "stems": "Separate the voice of the selected take",
                "lift": "Raise the voice of the final pick with its own stem",
                "archive": "Keep the final pick, its stems, score, lineage and verdicts in final/",
                "barmap": "Bar and section times of the final take",
                "session": "Lay the final take's stems out in the chosen DAW",
                }.get(getattr(properties, "action", ""), "Run this song step")

    def execute(self, context):
        wm, song = context.window_manager, current()
        a = self.action
        if a == "doctor":
            client.run(["song", "doctor"], lambda r: state.__setitem__("song_doctor", r))
            return {"FINISHED"}
        if song is None:
            self.report({"ERROR"}, "No song selected")
            return {"CANCELLED"}
        args = ["song", a, song["id"]]
        need = {"render": ".abc", "tempo": ".abc", "retake": ".flac", "stems": ".flac"}.get(a)
        if need:
            files = picked(need)
            if len(files) != 1:
                self.report({"ERROR"}, f"Select exactly one {'score' if need == '.abc' else 'take'}")
                return {"CANCELLED"}
        if a in ("render", "retake") and not wm.cooker_song_take.strip():
            self.report({"ERROR"}, "Name the new take first (A, B, C4c)")
            return {"CANCELLED"}
        if a == "render":
            args += ["--take", wm.cooker_song_take.strip(), "--score", files[0]]
        elif a == "retake":
            bars = [b.strip() for b in wm.cooker_song_bars.replace(";", ",").split(",") if b.strip()]
            if not bars:
                self.report({"ERROR"}, "Write the bars to retake, e.g. 43-46, 50-52")
                return {"CANCELLED"}
            args += ["--take", wm.cooker_song_take.strip(), "--source", files[0]]
            for b in bars:
                args += ["--bars", b]
        elif a == "tempo":
            args += ["--score", files[0], "--bpm", f"{wm.cooker_song_bpm:g}"]
        elif a == "stems":
            args += ["--file", files[0]]
        elif a == "round":
            if not wm.cooker_song_change.strip():
                self.report({"ERROR"}, "Write the round's one change first")
                return {"CANCELLED"}
            args += ["--change", wm.cooker_song_change.strip()]
        elif a == "lift":
            args += ["--file", (picked(".flac") or [song["final_file"]])[0], "--db", f"{wm.cooker_song_lift_db:g}"]
        elif a == "session":
            args += ["--daw", wm.cooker_song_daw] + (["--render"] if wm.cooker_song_mix else [])
        if a == "check":
            client.run(args, lambda r: state.__setitem__("song_check", r))
            return {"FINISHED"}
        if a in ("plan", "render", "retake", "stems", "archive", "session"):
            args.append("--detach")

        def done(r):
            if a == "round":
                wm.cooker_song_change = ""
            selected.clear()
            if isinstance(r, dict) and r.get("note"):
                state["song_note"] = r["note"]
        client.run(args, done)
        return {"FINISHED"}


class COOKER_OT_song_decide(bpy.types.Operator):
    bl_idname = "cooker.song_decide"
    bl_label = "Decide"
    bl_description = "Record your decision with your note, verbatim"
    checkpoint: StringProperty()
    verdict: StringProperty(default="approved")

    @classmethod
    def description(cls, context, properties):
        return {"M1": "Approve the brief: song.yaml and the lyrics, as they are now",
                "M2": "Go for the current round: its round.yaml and every selected score or source take",
                "M3": "Your verdict on each selected take of a round",
                "M4": "Pick the selected take as the final"}.get(getattr(properties, "checkpoint", ""), "Decide")

    def execute(self, context):
        wm, song = context.window_manager, current()
        note = wm.cooker_song_note.strip()
        if not note:
            self.report({"ERROR"}, "Write your note first: it is recorded verbatim")
            return {"CANCELLED"}
        if song is None:
            return {"CANCELLED"}
        calls = []
        if self.checkpoint == "M1":
            calls.append((f"song:{song['id']}", song["brief_files"]))
        elif self.checkpoint == "M2":
            r = song["rounds"][-1]
            calls.append((r["scope"], [r["file"]] + sorted(selected)))
        elif self.checkpoint == "M3":
            takes = picked(".flac")
            if not takes:
                self.report({"ERROR"}, "Select the takes this verdict is about")
                return {"CANCELLED"}
            for t in takes:
                r = take_round(song, t)
                if r is None:
                    self.report({"ERROR"}, f"{t} is not a take of a round")
                    return {"CANCELLED"}
                calls.append((r["scope"], [t]))
        elif self.checkpoint == "M4":
            takes = picked(".flac")
            if len(takes) != 1:
                self.report({"ERROR"}, "Select exactly one take (or its lift) as the final")
                return {"CANCELLED"}
            calls.append((f"song:{song['id']}", takes))

        checkpoint, verdict = self.checkpoint, self.verdict

        def step(r=None):
            if not calls:
                wm.cooker_song_note = ""
                selected.clear()
                return
            scope, files = calls.pop(0)
            args = ["approve", checkpoint, scope, "--note", note, "--verdict", verdict]
            for f in files:
                args += ["--file", f]
            client.run(args, step)
        step()
        return {"FINISHED"}


class COOKER_OT_song_review(bpy.types.Operator):
    bl_idname = "cooker.song_review"
    bl_label = "Review in Sequencer"
    bl_description = "Lay this round's takes as muted sound strips on the review channels; unmute one to listen"
    round: bpy.props.IntProperty()

    def execute(self, context):
        song = current()
        r = next((x for x in (song or {}).get("rounds", []) if x["round"] == self.round), None)
        if r is None:
            return {"CANCELLED"}
        scene = context.scene
        se = scene.sequence_editor or scene.sequence_editor_create()
        for i, t in enumerate(r["takes"]):
            name = f"{song['id']}_{Path(t['file']).stem}"
            old = se.strips.get(name)
            if old:
                se.strips.remove(old)
            s = se.strips.new_sound(name=name, filepath=abs_path(t["file"]), channel=REVIEW_CHANNEL + i,
                                    frame_start=scene.frame_start)
            s.mute = True
            s["cooker_take"] = t["file"]
        self.report({"INFO"}, f"{len(r['takes'])} takes on channels {REVIEW_CHANNEL}-"
                              f"{REVIEW_CHANNEL + len(r['takes']) - 1}, muted")
        return {"FINISHED"}


class COOKER_OT_song_to_edit(bpy.types.Operator):
    bl_idname = "cooker.song_to_edit"
    bl_label = "Put Song in This Edit"
    bl_description = ("Add the final take as a sound strip on channel 5 from the first frame, and a marker at the "
                      "start of each section from the bar map, so picture can be cut to the song")

    def execute(self, context):
        song = current()
        if not song or not song["final_file"]:
            self.report({"ERROR"}, "The song has no final pick (M4) yet")
            return {"CANCELLED"}
        scene = context.scene
        se = scene.sequence_editor or scene.sequence_editor_create()
        name = f"song_{song['id']}"
        old = se.strips.get(name)
        if old:
            se.strips.remove(old)
        s = se.strips.new_sound(name=name, filepath=abs_path(song["final_file"]), channel=SONG_CHANNEL,
                                frame_start=scene.frame_start)
        s["cooker_song"] = song["final_file"]
        fps = scene.render.fps / scene.render.fps_base
        bm = Path(abs_path(f"songs/{song['id']}/barmap.json"))
        added = 0
        if bm.is_file():
            for sec in json.loads(bm.read_text(encoding="utf-8"))["sections"]:
                frame = scene.frame_start + int(round(sec["start_s"] * fps))
                if not any(m.name == sec["name"] and m.frame == frame for m in scene.timeline_markers):
                    scene.timeline_markers.new(sec["name"], frame=frame)
                    added += 1
        self.report({"INFO"}, f"song on channel {SONG_CHANNEL}; {added} section markers"
                              + ("" if bm.is_file() else " (no bar map yet: run Bar map)"))
        return {"FINISHED"}


def _handle(strip, side, value=None):
    new, old = f"{side}_handle", f"frame_final_{'start' if side == 'left' else 'end'}"
    name = new if hasattr(strip, new) else old
    if value is None:
        return getattr(strip, name)
    setattr(strip, name, value)


class COOKER_OT_song_snap(bpy.types.Operator):
    bl_idname = "cooker.song_snap"
    bl_label = "Snap Cuts to Bars"
    bl_description = "Move the selected strips' in and out points to the nearest bar of the song in this edit"

    def execute(self, context):
        song = current()
        scene = context.scene
        se = scene.sequence_editor
        anchor = se and se.strips.get(f"song_{song['id']}") if song else None
        bm = Path(abs_path(f"songs/{song['id']}/barmap.json")) if song else None
        if anchor is None or not bm.is_file():
            self.report({"ERROR"}, "Put the song in this edit first, after its bar map is made")
            return {"CANCELLED"}
        fps = scene.render.fps / scene.render.fps_base
        bars = [int(round(anchor.frame_start + t * fps)) for t in json.loads(bm.read_text(encoding="utf-8"))["bars"]]
        moved = 0
        for s in [s for s in se.strips if s.select and s != anchor]:
            lo = min(bars, key=lambda b: abs(b - _handle(s, "left")))
            hi = min(bars, key=lambda b: abs(b - _handle(s, "right")))
            if hi <= lo:
                continue
            _handle(s, "left", lo)
            _handle(s, "right", hi)
            moved += 1
        self.report({"INFO"}, f"{moved} strips snapped to bars")
        return {"FINISHED"}


# drawing

def wrap(layout, text, width=48, icon="NONE"):
    words, line, first = text.split(), "", True
    for w in words:
        if len(line) + len(w) + 1 > width and line:
            layout.label(text=line, icon=icon if first else "NONE")
            line, first = w, False
        else:
            line = f"{line} {w}".strip()
    if line:
        layout.label(text=line, icon=icon if first else "NONE")


def draw_file(col, path, label, icon="NONE", play=False):
    row = col.row(align=True)
    row.operator("cooker.song_select", text=label, depress=path in selected, icon=icon).path = path
    row.operator("cooker.song_open", text="", icon="PLAY" if play else "TEXT").path = path


def draw_song(self, context):
    layout, wm = self.layout, context.window_manager
    row = layout.row(align=True)
    row.prop(wm, "cooker_song", text="Song")
    row.operator("cooker.song_action", text="", icon="CHECKMARK").action = "doctor"
    doc = state.get("song_doctor")
    if doc:
        box = layout.box()
        for c in doc["checks"]:
            wrap(box, f"{c['check']}: {c['detail']}", icon="CHECKMARK" if c["ok"] else "ERROR")
    song = current()
    if song is None:
        wrap(layout, "No songs yet. Make one with: cooker song new <id>", icon="INFO")
        return
    box = layout.box()
    wrap(box, song["next"]["action"], icon="FORWARD")
    wrap(box, "why: " + song["next"]["why"])
    if state.get("song_note"):
        wrap(box, state["song_note"], icon="INFO")

    box = layout.box()
    box.label(text=f"M1 brief: {song['brief']}", icon=ICON.get(song["brief"], "DOT"))
    row = box.row(align=True)
    for f in song["brief_files"]:
        row.operator("cooker.song_open", text=Path(f).name, icon="TEXT").path = f
    row.operator("cooker.song_action", text="Check", icon="VIEWZOOM").action = "check"
    chk = state.get("song_check")
    if chk and chk.get("song") == song["id"]:
        for w in chk["warnings"]:
            wrap(box, w, icon="ERROR")
        if not chk["warnings"]:
            box.label(text=f"no warnings ({chk['style_words']} style words)", icon="CHECKMARK")

    last = song["rounds"][-1]["round"] if song["rounds"] else None
    for r in song["rounds"]:
        box = layout.box()
        head = box.row(align=True)
        head.label(text=f"r{r['round']:02d}  M2 go: {r['go']}", icon=ICON.get(r["go"], "DOT"))
        if r["takes"]:
            head.operator("cooker.song_review", text="", icon="SEQ_SEQUENCER").round = r["round"]
        wrap(box, r["change"])
        col = box.column(align=True)
        if r["round"] == last:
            for f in r["scores"]:
                draw_file(col, f, Path(f).name, icon="FILE_TEXT")
        for t in r["takes"]:
            label = f"{t['take']}  {t['op']}  {VERDICT.get(t['verdict'], t['verdict'])}"
            draw_file(col, t["file"], label, icon=ICON.get(t["verdict"], "DOT"), play=True)
            if t["words"]:
                wrap(col, f"\"{t['words']}\"")

    box = layout.box()
    box.label(text="This round")
    if last == 1 and not song["rounds"][0]["scores"]:
        box.operator("cooker.song_action", text="Plan scores", icon="FILE_TEXT").action = "plan"
    row = box.row(align=True)
    row.prop(wm, "cooker_song_take", text="New take")
    row.operator("cooker.song_action", text="Render", icon="PLAY_SOUND").action = "render"
    row = box.row(align=True)
    row.prop(wm, "cooker_song_bars", text="Bars")
    row.operator("cooker.song_action", text="Retake", icon="FILE_REFRESH").action = "retake"
    row = box.row(align=True)
    row.prop(wm, "cooker_song_bpm", text="BPM")
    row.operator("cooker.song_action", text="Tempo", icon="TIME").action = "tempo"
    row.operator("cooker.song_action", text="Stems", icon="SPEAKER").action = "stems"
    row = box.row(align=True)
    row.prop(wm, "cooker_song_change", text="Change")
    row.operator("cooker.song_action", text="New round", icon="ADD").action = "round"

    box = layout.box()
    box.label(text=f"Your decision ({len(selected)} selected)")
    box.prop(wm, "cooker_song_note", text="Note")
    row = box.row(align=True)
    row.operator("cooker.song_decide", text="Brief M1", icon="CHECKMARK").checkpoint = "M1"
    row.operator("cooker.song_decide", text="Go M2", icon="CHECKMARK").checkpoint = "M2"
    row = box.row(align=True)
    op = row.operator("cooker.song_decide", text="Close M3", icon="CHECKMARK")
    op.checkpoint, op.verdict = "M3", "approved"
    op = row.operator("cooker.song_decide", text="Not close M3", icon="X")
    op.checkpoint, op.verdict = "M3", "rejected"
    box.operator("cooker.song_decide", text="Pick final M4", icon="SOLO_ON").checkpoint = "M4"

    if song["final"] == "approved":
        box = layout.box()
        box.label(text=f"Final: {Path(song['final_file']).name}", icon="SOLO_ON")
        row = box.row(align=True)
        row.prop(wm, "cooker_song_lift_db", text="Voice dB")
        row.operator("cooker.song_action", text="Lift", icon="SPEAKER").action = "lift"
        if not song["archived"]:
            box.operator("cooker.song_action", text="Archive", icon="FILE_FOLDER").action = "archive"
            return
        box.label(text="Archived in final/", icon="CHECKMARK")
        row = box.row(align=True)
        row.operator("cooker.song_action", text="Bar map", icon="MARKER").action = "barmap"
        row.prop(wm, "cooker_song_daw", text="")
        row.prop(wm, "cooker_song_mix", text="Mix")
        row.operator("cooker.song_action", text="Session", icon="SEQUENCE").action = "session"
        row = box.row(align=True)
        row.operator("cooker.song_to_edit", icon="SOUND")
        row.operator("cooker.song_snap", icon="SNAP_ON")


class SongBase:
    bl_region_type = "UI"
    bl_category = "Cooker"
    bl_label = "Song"

    @classmethod
    def poll(cls, context):
        return "songs" in (state["status"] or {})

    def draw(self, context):
        draw_song(self, context)


OPERATORS = (COOKER_OT_song_select, COOKER_OT_song_open, COOKER_OT_song_action, COOKER_OT_song_decide,
             COOKER_OT_song_review, COOKER_OT_song_to_edit, COOKER_OT_song_snap)
PROPS = ("cooker_song", "cooker_song_note", "cooker_song_take", "cooker_song_bars", "cooker_song_bpm",
         "cooker_song_change", "cooker_song_lift_db", "cooker_song_daw", "cooker_song_mix")


def register():
    for c in OPERATORS:
        bpy.utils.register_class(c)
    panels = [type(f"COOKER_PT_{space.lower()}_song", (SongBase, bpy.types.Panel),
                   {"bl_idname": f"COOKER_PT_{space.lower()}_song", "bl_space_type": space})
              for space in ("VIEW_3D", "SEQUENCE_EDITOR")]
    for c in panels:
        bpy.utils.register_class(c)
    wm = bpy.types.WindowManager
    wm.cooker_song = EnumProperty(name="Song", items=song_items, update=on_song)
    wm.cooker_song_note = StringProperty(name="Note", description="Your words, recorded verbatim in decisions.log")
    wm.cooker_song_take = StringProperty(name="New take", description="Name of the take to make (A, B, C4c)")
    wm.cooker_song_bars = StringProperty(name="Bars", description="Bars to retake, from 0, end excluded: 43-46, 50-52")
    wm.cooker_song_bpm = FloatProperty(name="BPM", default=96.0, min=30.0, max=240.0)
    wm.cooker_song_change = StringProperty(name="Change", description="The one change the next round makes, and why")
    wm.cooker_song_lift_db = FloatProperty(name="Voice dB", default=3.0, min=0.5, max=9.0)
    wm.cooker_song_daw = EnumProperty(name="DAW", items=[("blender", "Blender", "The Blender video sequence editor"),
                                                        ("lmms", "LMMS", "LMMS")])
    wm.cooker_song_mix = BoolProperty(name="Mix", description="Also render a mix of the session")
    return panels


def unregister(panels):
    wm = bpy.types.WindowManager
    for p in PROPS:
        if hasattr(wm, p):
            delattr(wm, p)
    for c in reversed(panels):
        bpy.utils.unregister_class(c)
    for c in reversed(OPERATORS):
        bpy.utils.unregister_class(c)
