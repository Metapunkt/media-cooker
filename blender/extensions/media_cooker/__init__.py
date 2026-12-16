"""Cooker Studio: the director's panels for Media Cooker — The Generative Media Kit, in the 3D View and the Sequencer.

A thin client: every action is a `cooker` command (see client.py), so the director, the CLI and any agent see the same
state, and gates, claims and autopilot apply here exactly as they do everywhere else. Storytools and Storypencil work
alongside; nothing here depends on them.
"""
import importlib.util
import json
import os
import subprocess
import sys
import webbrowser
from pathlib import Path

import bpy
import bpy.utils.previews
from bpy.props import BoolProperty, EnumProperty, FloatProperty, StringProperty

from . import client
from .client import state

ICON = {"approved": "CHECKMARK", "rejected": "X", "pending": "DOT", "changed": "ERROR", "blocked": "LOCKED",
        "stale": "TIME"}
CHECKPOINT_HELP = {
    "C1": "C1 — Checkpoint for the Brief: The project brief (story ask, visual look, taboos, target length, GPU/time budget).",
    "C2": "C2 — Checkpoint for Script and Voice: The locked dialogue script, voice recordings/TTS, and timing map.",
    "C3": "C3 — Checkpoint for Cast: Character identity lock (lola anchor face, reference sheets, and LoRA).",
    "C4": "C4 — Checkpoint for Board: The shot card (camera lens, position, framing) and Blender 3D blocking render. Approving C4 unlocks C5 Stills.",
    "C5": "C5 — Checkpoint for Stills: Photorealistic AI start/end frame candidates generated from the C4 blocking preview. Approving a still locks its SHA-256 hash for C6.",
    "C6": "C6 — Checkpoint for Go / Prompt Book: The motion plan (prompt_book.md: approved start frame, frame count, motion prompt, seeds, GPU time). Approving C6 unlocks C7 Takes.",
    "C7": "C7 — Checkpoint for Takes: Generated video clips from the prompt book. Approving a take at C7 unlocks Conform into the edit timeline.",
    "C8": "C8 — Checkpoint for Cut: Final approval of the assembled film cut in the Sequencer after all shots pass C7.",
}
GATE_EXPLANATION = (
    "C1 through C8 are Cooker's director checkpoints (gates). Each checkpoint is an approval gate "
    "where the director signs off on one stage before Cooker allows the next stage to run."
)
HOWTO_SECTIONS = {
    "CHECKPOINTS": (
        "1. Checkpoints (C1–C8)",
        "Descriptions of every film and per-shot approval gate",
        (
            GATE_EXPLANATION,
            CHECKPOINT_HELP["C1"],
            CHECKPOINT_HELP["C2"],
            CHECKPOINT_HELP["C3"],
            CHECKPOINT_HELP["C4"],
            CHECKPOINT_HELP["C5"],
            CHECKPOINT_HELP["C6"],
            CHECKPOINT_HELP["C7"],
            CHECKPOINT_HELP["C8"],
        ),
    ),
    "WORKFLOW": (
        "2. Per-Shot Panel Workflow",
        "How to take a shot from C4 Board through C7 Takes and Conform",
        (
            "Step 1 — Shot Panel: Pick a Filter (e.g. Outstanding only) and select your Shot.",
            "Step 2 — Board (C4): Click Look to view the camera, Render board if needed, then write a Note in the Shot panel and Approve C4 Board.",
            "Step 3 — Stills (C5): Click Generate in the Stills panel. Open Contact sheet, click a seed number (e.g. 1 or s2) to select it, write a Note, and click Approve selected.",
            "Step 4 — Prompt (C6): Edit prompt if needed, click Write Prompt Book, then write a Note in the Shot panel and Approve C6 Go.",
            "Step 5 — Takes (C7): Click Run takes. Click Review in Sequencer or play individual takes, select the winner, write a Note, click Approve selected, then click Conform.",
            "Music video — Beat effects in Takes: choose the glow region, or a reference video and its start second, then click Glow or Warp on a unit. Glow makes a new _glow take; approve it at C7 to use it.",
            "Dataset (D1): pick the dataset and batch, open the Sheet, click images to select them, write a Note, then Approve or Reject (rejects move to rejected/). Check gives caption advice and coverage gaps; Export copies the approved set.",
        ),
    ),
    "CHAT": (
        "3. Driving via Studio Chat",
        "Plain-English commands understood by the Chat panel",
        (
            "'render the next shot' / 'next shot': Finds status.next, writes the prompt book or records C4 if the board preview is on disk, unloads Ollama from VRAM, and queues the job.",
            "'s3 approved. proceed with next shot' / 'approve s2': Records your verbatim C5 or C7 approval in decisions.log, runs conform (at C7) or sets take.start (at C5), and advances to the next shot.",
            "Scene edits: Ask chat to inspect objects/materials (scene), move/rotate/scale objects (move_object), hide/show objects (hide_object), or tweak materials (set_material).",
        ),
    ),
    "CLI": (
        "4. CLI Quick Reference",
        "Common pipeline/bin/cooker commands",
        (
            "cooker status — Show all 45 shots, C1–C7 states, and status.next.",
            "cooker block <shot> — Render C4 Blender grey/preview blocking passes.",
            "cooker stills <shot> --seeds 1,2,3,4 — Generate C5 AI start/end stills.",
            "cooker book <shot> — Write C6 prompt_book.md with GPU time estimate.",
            "cooker takes <shot> — Run C7 video takes from the approved prompt book.",
            "cooker conform <shot> — Copy the C7-approved take to shots/<id>/edit/<id>.mp4.",
        ),
    ),
}
TAKE_KEYS = ("take.seeds", "take.strength", "take.frames", "take.end", "take.end_at", "take.end_strength",
             "take.negative", "take.preserve", "take.hold_strength")
REVIEW_CHANNEL = 10

selected = set()
_previews = None
_shot_items = []


# helpers

def root():
    return client.project_root()


def abs_path(rel):
    """A project file, or a file under ComfyUI's output folder (output/cooker/...)."""
    base = root()
    if base is None:
        return rel
    f = (base / rel).resolve()
    if f.is_file() and (base.resolve() == f or base.resolve() in f.parents):
        return str(f)
    comfy_root = ""
    try:
        section = None
        for line in (base / "project.yaml").read_text(encoding="utf-8").splitlines():
            if line.startswith("comfy:"):
                section = "comfy"
                continue
            if section and line and not line[:1].isspace():
                break
            if section and "root:" in line:
                comfy_root = line.split("root:", 1)[1].split("#", 1)[0].strip().strip("\"'")
                break
    except OSError:
        comfy_root = ""
    if comfy_root:
        comfy = Path(comfy_root).expanduser().resolve()
        c = (comfy / str(rel).lstrip("/")).resolve()
        out = (comfy / "output").resolve()
        if c.is_file() and (out == c or out in c.parents):
            return str(c)
    return str(base / rel)


def wrap(layout, text, width=48, icon="NONE"):
    words, line, first = [], "", True
    width = max(8, int(width))
    for w in str(text).split():
        while len(w) > width:
            words.append(w[:width])
            w = w[width:]
        if w:
            words.append(w)
    for w in words:
        if len(line) + len(w) + 1 > width:
            layout.label(text=line, icon=icon if first else "BLANK1")
            line, first = w, False
        else:
            line = f"{line} {w}".strip()
    if line:
        layout.label(text=line, icon=icon if first else "BLANK1")


def thumb(rel):
    path = Path(abs_path(rel))
    if not path.is_file():
        return 0
    key = f"{rel}:{path.stat().st_mtime_ns}"
    if key not in _previews:
        _previews.load(key, str(path), "IMAGE")
    return _previews[key].icon_id


def unit_data(shot, unit):
    card = state["shot_cards"].get(shot)
    if not card:
        return None
    data = card["data"]
    if unit == shot:
        return data
    return next((s for s in data.get("coverage", []) if str(s["id"]) == unit), None)


def get_key(data, key):
    for k in key.split("."):
        if not isinstance(data, dict) or k not in data:
            return None
        data = data[k]
    return data


def show_in(area_type, setter, context):
    """Show something in an editor of this type: an open one if there is one, else a new window."""
    for area in context.screen.areas:
        if area.type == area_type:
            setter(area.spaces.active)
            return
    bpy.ops.wm.window_new()
    win = context.window_manager.windows[-1]
    area = max(win.screen.areas, key=lambda a: a.width * a.height)
    area.type = area_type
    setter(area.spaces.active)


def text_block(name, body):
    t = bpy.data.texts.get(name) or bpy.data.texts.new(name)
    t.clear()
    t.write(body)
    return t


def load_hook():
    s = state["status"]
    if not s or not s.get("hook"):
        raise RuntimeError("the project has no blender.hook")
    spec = importlib.util.spec_from_file_location("cooker_hook", s["hook"])
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _shot_summary():
    """Per-shot completion and badge from state['status']."""
    s = state.get("status")
    if not s:
        return []
    by_shot = {}
    for u in s.get("units", []):
        by_shot.setdefault(u["shot"], []).append(u)
    out = []
    for sid, units in by_shot.items():
        scene = str(units[0].get("scene") or sid.split(".")[0])
        done_all = all(all(st["status"] == "approved" for st in u["states"]) for u in units)
        if done_all:
            badge = "C7 ok"
        else:
            done = [st["checkpoint"] for st in units[0]["states"] if st["status"] == "approved"]
            nxt = next((st["checkpoint"] for u in units for st in u["states"] if st["status"] != "approved"), "C4")
            badge = f"{done[-1]} ok -> {nxt}" if done else f"needs {nxt}"
        out.append((sid, scene, done_all, badge))
    return out


def _filtered_shots(flt):
    rows = _shot_summary()
    if flt == "OUTSTANDING":
        rows = [r for r in rows if not r[2]]
    elif flt and flt.startswith("SCENE_"):
        sc = flt.split("_", 1)[1]
        rows = [r for r in rows if r[1] == sc]
    return rows


def shot_items(self, context):
    # Blender keeps pointers to these strings: rebuild the list only when the shots change
    flt = getattr(self, "cooker_shot_filter", "ALL") if self else "ALL"
    rows = _filtered_shots(flt)
    items = [
        (sid, f"{sid}  [{badge}]",
         f"Shot {sid} (Scene {scene}) — {badge}. Select to inspect or approve its C4 Board, C5 Stills, C6 Prompt Book, and C7 Takes.")
        for sid, scene, _, badge in rows
    ] or [("", "(no matching shots)", "")]
    if items != _shot_items:
        _shot_items[:] = items
    return _shot_items


def on_shot_filter(self, context):
    rows = _filtered_shots(self.cooker_shot_filter)
    valid = [sid for sid, _, _, _ in rows]
    if valid and self.cooker_shot not in valid:
        self.cooker_shot = valid[0]


def on_shot(self, context):
    selected.clear()
    if self.cooker_shot:
        client.refresh(self.cooker_shot)


# operators

class COOKER_OT_refresh(bpy.types.Operator):
    bl_idname = "cooker.refresh"
    bl_label = "Refresh"
    bl_description = "Read the project's state again"

    def execute(self, context):
        state["error"] = ""
        client.refresh()
        return {"FINISHED"}


class COOKER_OT_clear_error(bpy.types.Operator):
    bl_idname = "cooker.clear_error"
    bl_label = "Dismiss"

    def execute(self, context):
        state["error"] = ""
        return {"FINISHED"}


class COOKER_OT_autopilot(bpy.types.Operator):
    bl_idname = "cooker.autopilot"
    bl_label = "Autopilot"
    bl_description = "Whether agents may run jobs and edit shots"
    on: BoolProperty()

    def execute(self, context):
        client.run(["autopilot", "on" if self.on else "off"])
        return {"FINISHED"}


class COOKER_OT_auto_reroll(bpy.types.Operator):
    bl_idname = "cooker.auto_reroll"
    bl_label = "Auto-reroll"
    bl_description = "Allow steering agents up to 2 autonomous re-rolls on review holds before presenting failure to the director"
    on: BoolProperty()

    def execute(self, context):
        client.run(["auto-reroll", "on" if self.on else "off"])
        return {"FINISHED"}


class COOKER_OT_claim(bpy.types.Operator):
    bl_idname = "cooker.claim"
    bl_label = "Claim"
    bl_description = "Drive this shot yourself: agents cannot change it until you release it"
    release: BoolProperty()

    def execute(self, context):
        client.run(["release" if self.release else "claim", context.window_manager.cooker_shot])
        return {"FINISHED"}


class COOKER_OT_decide(bpy.types.Operator):
    bl_idname = "cooker.decide"
    bl_label = "Decide"
    bl_description = "Record your decision with your note, verbatim"
    checkpoint: StringProperty()
    verdict: StringProperty(default="approved")
    kind: StringProperty(description="stills or takes: use the selected candidates")

    @classmethod
    def description(cls, context, properties):
        cp = getattr(properties, "checkpoint", "") or "C4"
        verdict = getattr(properties, "verdict", "approved")
        info = CHECKPOINT_HELP.get(cp, cp)
        act = "Approve" if verdict == "approved" else "Reject"
        return f"{act} {info} Requires your verbatim director note in the Shot panel."

    def execute(self, context):
        wm = context.window_manager
        note = wm.cooker_note.strip()
        if not note:
            self.report({"ERROR"}, "Write your note first: it is recorded verbatim")
            return {"CANCELLED"}
        shot = wm.cooker_shot
        files = []
        if self.kind:
            media = state["media"].get(shot, {})
            files = [m["path"] for m in media.get(self.kind, []) if m["path"] in selected]
            if self.verdict == "approved" and not files:
                self.report({"ERROR"}, f"Select the {self.kind} to approve")
                return {"CANCELLED"}
        scope = "project" if self.checkpoint == "C8" else f"shot:{shot}"
        args = ["approve", self.checkpoint, scope, "--note", note, "--verdict", self.verdict]
        for f in files:
            args += ["--file", f]

        def done(r):
            wm.cooker_note = ""
            selected.clear()
        client.run(args, done)
        return {"FINISHED"}


class COOKER_OT_submit(bpy.types.Operator):
    bl_idname = "cooker.submit"
    bl_label = "Run"
    bl_description = "Queue this job; it runs when the GPU is free"
    kind: StringProperty()

    @classmethod
    def description(cls, context, properties):
        k = getattr(properties, "kind", "")
        if k == "block":
            return ("Render 3D grey blocking and lit preview frames from the Blender camera for C4 Board. "
                    + CHECKPOINT_HELP["C4"])
        if k == "stills":
            return ("Queue AI start/end still generation in ComfyUI (requires C4 Board approved). "
                    + CHECKPOINT_HELP["C5"])
        if k == "takes":
            return ("Queue AI video take generation in ComfyUI from the prompt book (requires C6 Go approved). "
                    + CHECKPOINT_HELP["C7"])
        return "Queue this job; it runs when the GPU is free"

    def execute(self, context):
        wm = context.window_manager
        args = [self.kind, wm.cooker_shot, "--detach"]
        if self.kind == "stills":
            args += ["--seeds", wm.cooker_seeds]
        elif self.kind == "takes" and wm.cooker_take_seeds.strip():
            args += ["--seeds", wm.cooker_take_seeds.strip()]
        client.run(args)
        return {"FINISHED"}


class COOKER_OT_checkpoint_info(bpy.types.Operator):
    bl_idname = "cooker.checkpoint_info"
    bl_label = "Checkpoint"
    checkpoint: StringProperty()
    status: StringProperty()
    detail: StringProperty()

    @classmethod
    def description(cls, context, properties):
        cp = getattr(properties, "checkpoint", "")
        st = getattr(properties, "status", "")
        dt = getattr(properties, "detail", "")
        base = CHECKPOINT_HELP.get(cp, cp)
        extra = f" Current status: {st}" + (f" ({dt})." if dt else ".") if st else ""
        return base + extra

    def execute(self, context):
        cp = self.checkpoint
        if cp in ("C4", "C6", "C8"):
            context.window_manager.cooker_checkpoint = cp
        self.report({"INFO"}, CHECKPOINT_HELP.get(cp, cp))
        return {"FINISHED"}


class COOKER_OT_select(bpy.types.Operator):
    bl_idname = "cooker.select"
    bl_label = "Select"
    bl_description = "Select or deselect this candidate for C5 (stills) or C7 (takes) approval or rejection"
    path: StringProperty()

    def execute(self, context):
        selected.symmetric_difference_update({self.path})
        return {"FINISHED"}


class COOKER_OT_view(bpy.types.Operator):
    bl_idname = "cooker.view"
    bl_label = "View"
    bl_description = "Open this still/sheet in Blender's Image Editor, or play this video take (.mp4)"
    path: StringProperty()

    def execute(self, context):
        p = abs_path(self.path)
        if p.endswith(".mp4"):
            bpy.ops.wm.path_open(filepath=p)
            return {"FINISHED"}
        img = bpy.data.images.load(p, check_existing=True)
        img.reload()
        show_in("IMAGE_EDITOR", lambda sp: setattr(sp, "image", img), context)
        return {"FINISHED"}


class COOKER_OT_review(bpy.types.Operator):
    bl_idname = "cooker.review"
    bl_label = "Review in Sequencer"
    bl_description = "Add this unit's takes as muted strips on the review channels at the playhead"
    unit: StringProperty()

    def execute(self, context):
        scene = context.scene
        se = scene.sequence_editor or scene.sequence_editor_create()
        takes = [t for t in state["media"].get(context.window_manager.cooker_shot, {}).get("takes", [])
                 if t["unit"] == self.unit]
        for i, t in enumerate(takes):
            name = Path(t["path"]).stem
            for n in (name, f"{name}_snd"):
                old = se.strips.get(n)
                if old:
                    se.strips.remove(old)
            s = se.strips.new_movie(name=name, filepath=abs_path(t["path"]), channel=REVIEW_CHANNEL + 2 * i,
                                    frame_start=scene.frame_current)
            s.mute = not t["approved"]
            s["cooker_take"] = t["path"]
            snd = se.strips.new_sound(name=f"{name}_snd", filepath=abs_path(t["path"]),
                                      channel=REVIEW_CHANNEL + 2 * i + 1, frame_start=scene.frame_current)
            snd.mute = not t["approved"]
            snd["cooker_take"] = t["path"]
        self.report({"INFO"}, f"{len(takes)} takes on channels {REVIEW_CHANNEL}-{REVIEW_CHANNEL + len(takes) - 1}")
        return {"FINISHED"}


class COOKER_OT_select_strip(bpy.types.Operator):
    bl_idname = "cooker.select_strip"
    bl_label = "Select Active Strip's Take"
    bl_description = "Select the take of the active strip in the Sequencer for approval"

    def execute(self, context):
        se = context.scene.sequence_editor
        s = se and se.active_strip
        if not s or "cooker_take" not in s:
            self.report({"ERROR"}, "The active strip is not a take added by Review in Sequencer")
            return {"CANCELLED"}
        selected.add(s["cooker_take"])
        return {"FINISHED"}


class COOKER_OT_cancel(bpy.types.Operator):
    bl_idname = "cooker.cancel"
    bl_label = "Cancel Job"
    job: StringProperty()

    def execute(self, context):
        client.run(["cancel", self.job])
        return {"FINISHED"}


class COOKER_OT_stop(bpy.types.Operator):
    bl_idname = "cooker.stop"
    bl_label = "Stop Everything"
    bl_description = "Cancel every job, ComfyUI's queue and background Blender renders"

    def invoke(self, context, event):
        return context.window_manager.invoke_confirm(self, event)

    def execute(self, context):
        client.run(["stop"])
        return {"FINISHED"}


class COOKER_OT_job_log(bpy.types.Operator):
    bl_idname = "cooker.job_log"
    bl_label = "Job Log"
    job: StringProperty()

    def execute(self, context):
        job = next((j for j in state["jobs"] if j["id"] == self.job), None)
        if job is None:
            return {"CANCELLED"}
        p = Path(abs_path(job["log"]))
        t = text_block(f"job {self.job[-24:]}", p.read_text(encoding="utf-8") if p.is_file() else "(no log yet)")
        show_in("TEXT_EDITOR", lambda sp: setattr(sp, "text", t), context)
        return {"FINISHED"}


class COOKER_OT_edit_text(bpy.types.Operator):
    bl_idname = "cooker.edit_text"
    bl_label = "Edit"
    bl_description = "Edit this text in the Text Editor, then Save to Shot"
    unit: StringProperty()
    key: StringProperty()

    def execute(self, context):
        shot = context.window_manager.cooker_shot
        data = unit_data(shot, self.unit)
        value = get_key(data, self.key) if data else None
        t = text_block(f"{self.unit} {self.key}", " ".join(str(value or "").split()) if self.key.endswith("prompt")
                       else str(value or ""))
        t["cooker_unit"], t["cooker_key"], t["cooker_hash"] = self.unit, self.key, state["shot_cards"][shot]["hash"]
        show_in("TEXT_EDITOR", lambda sp: (setattr(sp, "text", t), setattr(sp, "show_word_wrap", True)), context)
        return {"FINISHED"}


class COOKER_OT_save_text(bpy.types.Operator):
    bl_idname = "cooker.save_text"
    bl_label = "Save to Shot"
    bl_description = "Write this text back into the shot card (refused if the card changed since you opened it)"

    @classmethod
    def poll(cls, context):
        t = getattr(context.space_data, "text", None)
        return t is not None and "cooker_key" in t

    def execute(self, context):
        t = context.space_data.text
        value = json.dumps(t.as_string().strip())

        def done(r):
            t["cooker_hash"] = r["hash"]
        client.run(["shot", "set", t["cooker_unit"], t["cooker_key"], value, "--expect", t["cooker_hash"]], done)
        return {"FINISHED"}


class COOKER_OT_set_value(bpy.types.Operator):
    bl_idname = "cooker.set_value"
    bl_label = "Set Value"
    bl_description = "Change one value in the shot card"
    unit: StringProperty()
    key: StringProperty(name="Key")
    value: StringProperty(name="Value", description="YAML: 0.7, [1, 2], text")

    def invoke(self, context, event):
        data = unit_data(context.window_manager.cooker_shot, self.unit)
        v = get_key(data, self.key) if data else None
        self.value = "" if v is None else json.dumps(v)
        return context.window_manager.invoke_props_dialog(self, width=500)

    def execute(self, context):
        h = state["shot_cards"][context.window_manager.cooker_shot]["hash"]
        client.run(["shot", "set", self.unit, self.key, self.value, "--expect", h])
        return {"FINISHED"}


class COOKER_OT_book(bpy.types.Operator):
    bl_idname = "cooker.book"
    bl_label = "Write Prompt Book"
    bl_description = "Write the prompt book (what Go approves) with the GPU time it will cost"

    def execute(self, context):
        shot = context.window_manager.cooker_shot
        screen = context.screen

        def done(r):
            t = text_block(f"prompt book {shot}", r["text"])
            for area in screen.areas:
                if area.type == "TEXT_EDITOR":
                    area.spaces.active.text = t
                    return
            state["error"] = f"prompt book written: open a Text Editor and pick 'prompt book {shot}'"
        client.run(["book", shot], done)
        return {"FINISHED"}


class COOKER_OT_conform(bpy.types.Operator):
    bl_idname = "cooker.conform"
    bl_label = "Conform"
    bl_description = "Copy each unit's approved take to its fixed edit path"

    def execute(self, context):
        client.run(["conform", context.window_manager.cooker_shot])
        return {"FINISHED"}


class COOKER_OT_fx(bpy.types.Operator):
    bl_idname = "cooker.fx"
    bl_label = "Beat Effect"
    effect: StringProperty()
    unit: StringProperty()

    @classmethod
    def description(cls, context, properties):
        if getattr(properties, "effect", "") == "warp":
            return ("Retime the reference footage above so its movement accents land on the song's beats; "
                    "writes ref/<unit>_warp.mp4 to drive a pose take")
        return ("Pulse the bright line work of this unit's approved take on the beats; "
                "the result is a new take you approve at C7 to use it")

    def execute(self, context):
        wm = context.window_manager
        shot = wm.cooker_shot
        args = ["fx", self.effect, self.unit]
        if self.effect == "glow":
            args += ["--region", wm.cooker_fx_region]
        else:
            if not wm.cooker_fx_ref.strip():
                self.report({"ERROR"}, "Choose the reference video first")
                return {"CANCELLED"}
            args += ["--ref", bpy.path.abspath(wm.cooker_fx_ref.strip()), "--start", f"{wm.cooker_fx_start:g}"]
        client.run(args, lambda r: client.refresh_shot(shot))
        return {"FINISHED"}


class COOKER_OT_show_camera(bpy.types.Operator):
    bl_idname = "cooker.show_camera"
    bl_label = "Look Through Shot Camera"
    bl_description = "Stage this unit's blocking pose, lighting, and camera in the viewport and look through it"
    unit: StringProperty()
    state_name: StringProperty(default="start")

    def execute(self, context):
        shot = context.window_manager.cooker_shot
        data = unit_data(shot, self.unit)
        if not data or "camera" not in data:
            self.report({"ERROR"}, f"{self.unit} has no camera in its shot card")
            return {"CANCELLED"}
        hook = load_hook()
        st_name = self.state_name or "start"
        if hasattr(hook, "setup") and data.get("blocking"):
            payload = dict(data)
            payload.setdefault("shot", shot)
            try:
                cam = hook.setup(payload, st_name)
            except KeyError as e:
                cur = Path(bpy.data.filepath).name if bpy.data.filepath else "unsaved scene"
                self.report({"WARNING"}, f"Open Set (.blend) first (current file is {cur}; missing {e})")
                return {"CANCELLED"}
        else:
            name = f"CK_{self.unit}"
            cam = bpy.data.objects.get(name)
            if cam is None:
                cam = bpy.data.objects.new(name, bpy.data.cameras.new(name))
                context.scene.collection.objects.link(cam)
            st = (data.get("blocking") or {}).get("states", {}).get(st_name, {})
            hook.place_camera({**data["camera"], **(st.get("camera") or {})}, cam)
        cam["cooker_unit"] = self.unit
        cam["cooker_state"] = st_name
        context.scene.camera = cam
        for area in context.screen.areas:
            if area.type == "VIEW_3D":
                area.spaces.active.region_3d.view_perspective = "CAMERA"
        self.report({"INFO"}, f"Staged {self.unit} ({st_name})")
        return {"FINISHED"}


class COOKER_OT_open_howto(bpy.types.Operator):
    bl_idname = "cooker.open_howto"
    bl_label = "Open Full How-To Guide"
    bl_description = "Open pipeline/HOWTO.md in Blender's Text Editor with word wrap enabled"

    def execute(self, context):
        howto_path = Path(__file__).resolve().parents[3] / "HOWTO.md"
        body = howto_path.read_text(encoding="utf-8") if howto_path.is_file() else GATE_EXPLANATION
        t = text_block("Cooker HOWTO.md", body)
        show_in("TEXT_EDITOR", lambda sp: (setattr(sp, "text", t), setattr(sp, "show_word_wrap", True)), context)
        return {"FINISHED"}


class COOKER_OT_save_camera(bpy.types.Operator):
    bl_idname = "cooker.save_camera"
    bl_label = "Save Camera to Shot"
    bl_description = "Write the scene camera's position, aim, lens and shift into this unit's shot card"
    unit: StringProperty()

    def execute(self, context):
        cam = context.scene.camera
        if cam is None:
            self.report({"ERROR"}, "The scene has no camera")
            return {"CANCELLED"}
        shot = context.window_manager.cooker_shot
        st_name = cam.get("cooker_state") or "start"
        udata = unit_data(shot, self.unit) or {}
        key = f"blocking.states.{st_name}.camera" if st_name != "start" else "camera"
        old = ((udata.get("blocking") or {}).get("states") or {}).get(st_name, {}).get("camera") if st_name != "start" else udata.get("camera")
        context.view_layer.update()
        spec = load_hook().camera_spec(cam, old)
        client.run(["shot", "set", self.unit, key, json.dumps(spec), "--expect", state["shot_cards"][shot]["hash"]],
                   lambda r: client.refresh_shot(shot), label=f"save camera ({st_name})")
        self.report({"INFO"}, f"Saved {self.unit} {st_name} camera to shot card")
        return {"FINISHED"}


class COOKER_OT_save_pose(bpy.types.Operator):
    bl_idname = "cooker.save_pose"
    bl_label = "Save Pose to Shot"
    bl_description = "Save the current viewport character pose directly into this unit's shot card via Cooker"
    unit: StringProperty()

    def execute(self, context):
        shot = context.window_manager.cooker_shot
        cam = context.scene.camera
        st_name = (cam.get("cooker_state") if cam else None) or "start"
        hook = load_hook()
        if not hasattr(hook, "pose_spec"):
            self.report({"WARNING"}, "Project blender hook does not define pose_spec()")
            return {"CANCELLED"}
        context.view_layer.update()
        try:
            spec = hook.pose_spec()
        except KeyError as e:
            cur = Path(bpy.data.filepath).name if bpy.data.filepath else "unsaved scene"
            self.report({"WARNING"}, f"Open Set (.blend) first (current file is {cur}; missing {e})")
            return {"CANCELLED"}
        key = f"blocking.states.{st_name}.pose_raw"
        client.run(["shot", "set", self.unit, key, json.dumps(spec), "--expect", state["shot_cards"][shot]["hash"]],
                   lambda r: client.refresh_shot(shot), label=f"save pose ({st_name})")
        self.report({"INFO"}, f"Saved {self.unit} {st_name} pose to shot card")
        return {"FINISHED"}


def _open_external(path: Path):
    if sys.platform == "darwin":
        subprocess.Popen(["open", str(path)])
    elif os.name == "nt":
        os.startfile(str(path))  # type: ignore[attr-defined]
    else:
        subprocess.Popen(["xdg-open", str(path)])


class COOKER_OT_open_file(bpy.types.Operator):
    bl_idname = "cooker.open_file"
    bl_label = "Open Stage File"
    bl_description = "Open this stage's underlying file for manual editing (claims the shot so autopilot pauses)"
    path: StringProperty()
    mode: EnumProperty(items=[
        ("AUTO", "Auto", "Open .blend in a new Blender window, text/YAML in Text Editor, media in viewer"),
        ("EXTERNAL", "External", "Open with the operating system's default application"),
    ], default="AUTO")
    claim: BoolProperty(default=True)

    def execute(self, context):
        base = root()
        if not self.path or base is None:
            self.report({"WARNING"}, "No file selected" if not self.path else "No project root loaded")
            return {"CANCELLED"}
        p = Path(self.path)
        if not p.is_absolute():
            p = Path(base) / p
        if not p.exists():
            self.report({"WARNING"}, f"File does not exist yet: {self.path}")
            return {"CANCELLED"}
        shot = getattr(context.window_manager, "cooker_shot", "")
        s = state.get("status") or {}
        if self.claim and shot and not (s.get("claims") or {}).get(shot):
            client.run(["claim", shot], label=f"claim {shot}")
        ext = p.suffix.lower()
        if self.mode == "EXTERNAL":
            _open_external(p)
            self.report({"INFO"}, f"Opened externally: {p.name} (save & click Resume)")
            return {"FINISHED"}
        if ext == ".blend":
            subprocess.Popen([bpy.app.binary_path, str(p)])
            self.report({"INFO"}, f"Opened {p.name} in a new Blender window (save & click Resume)")
            return {"FINISHED"}
        if ext in (".yaml", ".yml", ".py", ".md", ".json", ".txt"):
            txt = bpy.data.texts.load(str(p), check_existing=True)
            shown = False
            for win in context.window_manager.windows:
                for area in win.screen.areas:
                    if area.type == "TEXT_EDITOR":
                        area.spaces.active.text = txt
                        shown = True
                        break
                if shown:
                    break
            if not shown:
                _open_external(p)
                self.report({"INFO"}, f"Opened {p.name} externally (also loaded in Text Editor)")
            else:
                self.report({"INFO"}, f"Loaded {p.name} in Text Editor (save & click Resume)")
            return {"FINISHED"}
        _open_external(p)
        self.report({"INFO"}, f"Opened {p.name}")
        return {"FINISHED"}


class COOKER_OT_workflow(bpy.types.Operator):
    bl_idname = "cooker.workflow"
    bl_label = "ComfyUI Workflow"
    bl_description = "Export, open in ComfyUI, or toggle a custom ComfyUI workflow JSON override for this shot"
    kind: EnumProperty(items=[("still", "Still (C5)", ""), ("take", "Take (C7)", "")], default="still")
    action: EnumProperty(items=[
        ("OPEN", "Edit in ComfyUI", "Export workflow JSON to ComfyUI workflows folder and open ComfyUI"),
        ("USE", "Use Custom", "Run generation using the saved custom workflow JSON"),
        ("RESET", "Use Default", "Revert to Cooker's built-in workflow adapter"),
        ("OVERWRITE", "Reset JSON", "Overwrite the exported workflow JSON with Cooker's default"),
    ], default="OPEN")

    def execute(self, context):
        shot = context.window_manager.cooker_shot
        if not shot:
            return {"CANCELLED"}
        args = ["workflow", shot, self.kind]
        if self.action == "USE":
            args.append("--use")
        elif self.action == "RESET":
            args.append("--reset")
        elif self.action == "OVERWRITE":
            args.append("--overwrite")
        action, kind = self.action, self.kind
        media = state["media"].get(shot, {})
        url = media.get("comfy_url") or "http://127.0.0.1:8188"
        if action == "OPEN":
            s = state.get("status") or {}
            if not (s.get("claims") or {}).get(shot):
                client.run(["claim", shot], label=f"claim {shot}")

        def _done(_res):
            if action == "OPEN":
                webbrowser.open(url)
            client.refresh(shot)

        client.run(args, on_done=_done, label=f"workflow {shot} {kind}")
        if action == "OPEN":
            self.report({"INFO"}, f"Exporting {kind} workflow & opening {url} — save API JSON, enable Custom, then Resume")
        elif action == "USE":
            self.report({"INFO"}, f"Enabling custom {kind} workflow override for {shot}")
        elif action == "RESET":
            self.report({"INFO"}, f"Reverting {shot} {kind} to default adapter")
        else:
            self.report({"INFO"}, f"Resetting {shot} {kind} workflow JSON")
        return {"FINISHED"}


class COOKER_OT_resume(bpy.types.Operator):
    bl_idname = "cooker.resume"
    bl_label = "Resume Pipeline"
    bl_description = "Re-scan saved files, release director claim, and resume the pipeline after manual edits"
    dirty_board: BoolProperty(default=False)
    keep_claim: BoolProperty(default=False)

    def execute(self, context):
        shot = context.window_manager.cooker_shot
        if not shot:
            return {"CANCELLED"}
        args = ["resume", shot]
        if self.dirty_board:
            args.append("--dirty-board")
        if self.keep_claim:
            args.append("--keep-claim")
        client.run(args, on_done=lambda _r: client.refresh(shot), label=f"resume {shot}")
        self.report({"INFO"}, f"Resuming {shot} — refreshing pipeline state")
        return {"FINISHED"}


def stage_file_items(self, context):
    shot = getattr(context.window_manager, "cooker_shot", "")
    files = (state["media"].get(shot) or {}).get("files") or []
    items = []
    for f in files:
        tag = f"[{f['stage']}] {f['label']}"
        if f.get("custom"):
            tag += " (CUSTOM)"
        elif not f.get("exists"):
            tag += " (missing)"
        items.append((f["path"], tag, f["path"]))
    return items or [("", "No files loaded (refresh)", "")]


def _draw_stage_files(layout, shot, stage):
    files = [f for f in ((state["media"].get(shot) or {}).get("files") or [])
             if f.get("stage") == stage and f.get("exists")]
    if not files:
        return
    box = layout.box()
    box.label(text=f"Open & Edit ({stage})", icon="FILE_FOLDER")
    row = box.row(align=True)
    for f in files[:3]:
        icon = "BLENDER" if f.get("kind") == "blend" else ("FILE_SCRIPT" if f.get("kind") == "python" else "TEXT")
        op = row.operator("cooker.open_file", text=f["label"], icon=icon)
        op.path, op.mode = f["path"], "AUTO"


def _draw_workflow_box(layout, shot, kind):
    media = state["media"].get(shot, {})
    wfs = media.get("workflows") or {}
    any_custom = any((u.get(kind) or {}).get("custom") for u in wfs.values())
    wf_path = next(((u.get(kind) or {}).get("path") for u in wfs.values() if (u.get(kind) or {}).get("exists")), None)
    box = layout.box()
    row = box.row(align=True)
    row.label(text=f"ComfyUI ({kind}): " + ("CUSTOM ON" if any_custom else "Default"),
              icon="NODETREE" if any_custom else "SETTINGS")
    op = row.operator("cooker.workflow", text="Edit in ComfyUI", icon="URL")
    op.kind, op.action = kind, "OPEN"
    row = box.row(align=True)
    op = row.operator("cooker.workflow", text="Use Default" if any_custom else "Use Custom",
                      icon="LOOP_BACK" if any_custom else "CHECKMARK", depress=any_custom)
    op.kind, op.action = kind, ("RESET" if any_custom else "USE")
    if wf_path:
        op = row.operator("cooker.open_file", text="JSON", icon="TEXT")
        op.path, op.mode = wf_path, "AUTO"
    row.operator("cooker.resume", text="Resume", icon="PLAY").dirty_board = False


# panels

class Base:
    bl_region_type = "UI"
    bl_category = "Cooker"
    needs_shot = False

    @classmethod
    def poll(cls, context):
        return has_shot(context) if cls.needs_shot else True


def has_shot(context):
    return bool(context.window_manager.cooker_shot) and state["status"] is not None


def draw_shot(self, context):
    layout, wm, s = self.layout, context.window_manager, state["status"]
    row = layout.row(align=True)
    row.label(text=s["project"] if s else "no project")
    if hasattr(wm, "cooker_show_howto"):
        row.prop(wm, "cooker_show_howto", text="How-To", icon="HELP", toggle=True)
    row.operator("cooker.refresh", text="", icon="FILE_REFRESH")
    if getattr(wm, "cooker_show_howto", False):
        draw_howto_box(layout, wm)
    box = layout.box()
    for line in client.activity_lines():
        box.label(text=line)
    if state["error"]:
        box = layout.box()
        wrap(box, state["error"], icon="ERROR")
        box.operator("cooker.clear_error", icon="X")
    if not s:
        return
    row = layout.row()
    row.label(text="Autopilot " + ("on: agents may act" if s["autopilot"] else "off: agents only propose"),
              icon="AUTO" if s["autopilot"] else "PAUSE")
    row.operator("cooker.autopilot", text="Turn off" if s["autopilot"] else "Turn on").on = not s["autopilot"]
    ar = bool(s.get("auto_reroll", True))
    ar_max = int(s.get("auto_reroll_max", 2))
    row = layout.row()
    row.label(text="Auto-reroll " + (f"on: up to {ar_max} agent retries" if ar else "off: escalate holds"),
              icon="FILE_REFRESH" if ar else "CANCEL")
    row.operator("cooker.auto_reroll", text="Turn off" if ar else "Turn on").on = not ar
    if s.get("kind") == "song":
        layout.label(text="A song project: work in the Song panel", icon="SOUND")
        return
    summary = _shot_summary()
    if summary:
        done_n = sum(1 for _, _, ok, _ in summary if ok)
        rem_n = len(summary) - done_n
        layout.label(text=f"Checklist: {done_n}/{len(summary)} approved, {rem_n} outstanding", icon="CHECKMARK")
    if hasattr(wm, "cooker_shot_filter"):
        layout.prop(wm, "cooker_shot_filter", text="Filter")
    layout.prop(wm, "cooker_shot", text="Shot")
    shot = wm.cooker_shot
    if not shot:
        return
    held = s["claims"].get(shot)
    row = layout.row()
    if held:
        row.label(text=f"Claimed by {held['by']}", icon="LOCKED")
        row.operator("cooker.claim", text="Release").release = True
    else:
        row.label(text="Not claimed", icon="UNLOCKED")
        row.operator("cooker.claim", text="Claim").release = False
    col = layout.column(align=True)
    if s.get("gates"):
        grow = col.row(align=True)
        grow.label(text="Film gates:")
        for g in s["gates"]:
            cp = g["checkpoint"]
            lbl = f"{cp} ({g['cast']})" if g.get("cast") else cp
            op = grow.operator("cooker.checkpoint_info", text=lbl, icon=ICON.get(g["status"], "DOT"), emboss=False)
            op.checkpoint, op.status, op.detail = cp, g["status"], g.get("name", "")
    for u in s["units"]:
        if u["shot"] != shot:
            continue
        row = col.row(align=True)
        row.label(text=f"{u['id']}  {u['route']}")
        for st in u["states"]:
            op = row.operator("cooker.checkpoint_info", text=st["checkpoint"], icon=ICON[st["status"]], emboss=False)
            op.checkpoint, op.status, op.detail = st["checkpoint"], st["status"], st.get("detail", "")
        for st in u["states"]:
            if st["detail"]:
                wrap(col, f"{st['checkpoint']}: {st['detail']}", icon="INFO")
    gbox = layout.box()
    wrap(gbox, GATE_EXPLANATION, icon="INFO")
    box = layout.box()
    wrap(box, s["next"]["action"], icon="FORWARD")
    wrap(box, "why: " + s["next"]["why"])
    box = layout.box()
    box.label(text="Your decision")
    box.prop(wm, "cooker_note", text="Note")
    row = box.row(align=True)
    row.prop(wm, "cooker_checkpoint", text="")
    op = row.operator("cooker.decide", text="Approve", icon="CHECKMARK")
    op.checkpoint, op.verdict, op.kind = wm.cooker_checkpoint, "approved", ""
    op = row.operator("cooker.decide", text="Reject", icon="X")
    op.checkpoint, op.verdict, op.kind = wm.cooker_checkpoint, "rejected", ""
    fbox = layout.box()
    fbox.label(text="Open Stage File & Resume", icon="FILE_FOLDER")
    if hasattr(wm, "cooker_stage_file"):
        fbox.prop(wm, "cooker_stage_file", text="")
        row = fbox.row(align=True)
        op = row.operator("cooker.open_file", text="Open", icon="FILE_TICK")
        op.path, op.mode = wm.cooker_stage_file, "AUTO"
        op = row.operator("cooker.open_file", text="External", icon="URL")
        op.path, op.mode = wm.cooker_stage_file, "EXTERNAL"
    row = fbox.row(align=True)
    row.operator("cooker.resume", text="Resume Pipeline", icon="PLAY").dirty_board = False
    row.operator("cooker.resume", text="Dirty Board & Resume", icon="FILE_REFRESH").dirty_board = True


def units_of(shot):
    return [u["id"] for u in (state["status"] or {}).get("units", []) if u["shot"] == shot]


def draw_board(self, context):
    layout, shot = self.layout, context.window_manager.cooker_shot
    media = state["media"].get(shot, {})
    for unit in units_of(shot):
        box = layout.box()
        row = box.row(align=True)
        row.label(text=unit)
        udata = unit_data(shot, unit) or {}
        states = list(((udata.get("blocking") or {}).get("states") or {}).keys()) or ["start"]
        for st_name in states:
            lbl = "Look" if len(states) == 1 else f"Look {st_name}"
            op = row.operator("cooker.show_camera", text=lbl, icon="VIEW_CAMERA")
            op.unit = unit
            op.state_name = st_name
        row.operator("cooker.save_camera", text="Save camera", icon="FILE_TICK").unit = unit
        row.operator("cooker.save_pose", text="Save pose", icon="ARMATURE_DATA").unit = unit
        grid = box.grid_flow(columns=2, even_columns=True)
        for b in media.get("board", []):
            if b["unit"] == unit:
                cell = grid.column(align=True)
                cell.template_icon(icon_value=thumb(b["path"]), scale=5)
                cell.operator("cooker.view", text=b["state"], icon="ZOOM_IN").path = b["path"]
    row = layout.row(align=True)
    row.operator("cooker.submit", text="Render board", icon="RENDER_STILL").kind = "block"
    if "board" in media.get("sheets", {}):
        row.operator("cooker.view", text="Sheet", icon="IMAGE_DATA").path = media["sheets"]["board"]
    _draw_stage_files(layout, shot, "C4")
    layout.operator("cooker.resume", text="Saved edits? Dirty Board & Resume", icon="PLAY").dirty_board = True


def draw_stills(self, context):
    layout, wm, shot = self.layout, context.window_manager, context.window_manager.cooker_shot
    media = state["media"].get(shot, {})
    row = layout.row(align=True)
    row.prop(wm, "cooker_seeds", text="Seeds")
    row.operator("cooker.submit", text="Generate", icon="IMAGE").kind = "stills"
    groups = {}
    for m in media.get("stills", []):
        groups.setdefault((m["unit"], m["state"]), []).append(m)
    for (unit, st), items in groups.items():
        box = layout.box()
        box.label(text=f"{unit} {st}")
        grid = box.grid_flow(columns=3, even_columns=True)
        for m in sorted(items, key=lambda m: (m["n"] is None, m["n"] or 0, m["seed"])):
            cell = grid.column(align=True)
            cell.template_icon(icon_value=thumb(m["path"]), scale=4)
            row = cell.row(align=True)
            label = f"{m['n']}" if m["n"] else f"s{m['seed']}"
            row.operator("cooker.select", text=label, depress=m["path"] in selected,
                         icon="CHECKMARK" if m["approved"] else "NONE").path = m["path"]
            row.operator("cooker.view", text="", icon="ZOOM_IN").path = m["path"]
    if "stills" in media.get("sheets", {}):
        layout.operator("cooker.view", text="Contact sheet", icon="IMAGE_DATA").path = media["sheets"]["stills"]
    n = sum(1 for m in media.get("stills", []) if m["path"] in selected)
    layout.label(text=f"{n} selected; note goes in the Shot panel")
    row = layout.row(align=True)
    op = row.operator("cooker.decide", text="Approve selected", icon="CHECKMARK")
    op.checkpoint, op.verdict, op.kind = "C5", "approved", "stills"
    op = row.operator("cooker.decide", text="Reject", icon="X")
    op.checkpoint, op.verdict, op.kind = "C5", "rejected", "stills"
    _draw_workflow_box(layout, shot, "still")


def draw_prompt(self, context):
    layout, shot = self.layout, context.window_manager.cooker_shot
    for unit in units_of(shot):
        data = unit_data(shot, unit) or {}
        box = layout.box()
        row = box.row(align=True)
        row.label(text=unit)
        op = row.operator("cooker.edit_text", text="Edit prompt", icon="TEXT")
        op.unit, op.key = unit, "take.prompt"
        prompt = " ".join(str(get_key(data, "take.prompt") or "").split())
        wrap(box, prompt[:240] + ("..." if len(prompt) > 240 else ""))
        col = box.column(align=True)
        for key in TAKE_KEYS:
            v = get_key(data, key)
            if v is None and key not in ("take.seeds", "take.strength"):
                continue
            row = col.row(align=True)
            row.label(text=f"{key[5:]}: {json.dumps(v) if v is not None else '-'}"[:60])
            op = row.operator("cooker.set_value", text="", icon="GREASEPENCIL")
            op.unit, op.key = unit, key
        op = box.operator("cooker.set_value", text="Other value...", icon="ADD")
        op.unit, op.key = unit, "take."
    layout.operator("cooker.save_text", icon="FILE_TICK")
    layout.operator("cooker.book", icon="TEXT")
    _draw_stage_files(layout, shot, "C6")


def draw_takes(self, context):
    layout, wm, shot = self.layout, context.window_manager, context.window_manager.cooker_shot
    media = state["media"].get(shot, {})
    row = layout.row(align=True)
    row.prop(wm, "cooker_take_seeds", text="Seeds")
    row.operator("cooker.submit", text="Run takes", icon="SEQUENCE").kind = "takes"
    beats = "songs" in (state["status"] or {})
    if beats:
        box = layout.box()
        box.label(text="Beat effects (from the song's bar map)")
        box.prop(wm, "cooker_fx_region", text="Glow")
        row = box.row(align=True)
        row.prop(wm, "cooker_fx_ref", text="Warp ref")
        row.prop(wm, "cooker_fx_start", text="Start")
    for unit in units_of(shot):
        box = layout.box()
        row = box.row()
        row.label(text=unit)
        row.operator("cooker.review", text="Review in Sequencer", icon="SEQ_SEQUENCER").unit = unit
        if beats:
            row = box.row(align=True)
            op = row.operator("cooker.fx", text="Glow", icon="LIGHT_SUN")
            op.effect, op.unit = "glow", unit
            op = row.operator("cooker.fx", text="Warp", icon="MOD_TIME")
            op.effect, op.unit = "warp", unit
        col = box.column(align=True)
        for t in media.get("takes", []):
            if t["unit"] != unit:
                continue
            row = col.row(align=True)
            row.operator("cooker.select", text=t["name"], depress=t["path"] in selected,
                         icon="CHECKMARK" if t["approved"] else "NONE").path = t["path"]
            row.operator("cooker.view", text="", icon="PLAY").path = t["path"]
    if context.area.type == "SEQUENCE_EDITOR":
        layout.operator("cooker.select_strip", icon="RESTRICT_SELECT_OFF")
    n = sum(1 for t in media.get("takes", []) if t["path"] in selected)
    layout.label(text=f"{n} selected; note goes in the Shot panel")
    row = layout.row(align=True)
    op = row.operator("cooker.decide", text="Approve selected", icon="CHECKMARK")
    op.checkpoint, op.verdict, op.kind = "C7", "approved", "takes"
    op = row.operator("cooker.decide", text="Reject", icon="X")
    op.checkpoint, op.verdict, op.kind = "C7", "rejected", "takes"
    layout.operator("cooker.conform", icon="FILE_MOVIE")
    _draw_workflow_box(layout, shot, "take")
    _draw_stage_files(layout, shot, "C7")


def draw_howto_box(layout, wm):
    box = layout.box()
    row = box.row(align=True)
    row.prop(wm, "cooker_howto_section", text="")
    row.operator("cooker.open_howto", text="Full Guide", icon="TEXT")
    sec = getattr(wm, "cooker_howto_section", "CHECKPOINTS")
    _, _, paragraphs = HOWTO_SECTIONS.get(sec, HOWTO_SECTIONS["CHECKPOINTS"])
    for para in paragraphs:
        b = box.box()
        wrap(b, para, width=46, icon="DOT")


def draw_howto(self, context):
    draw_howto_box(self.layout, context.window_manager)


def draw_jobs(self, context):
    layout = self.layout
    if not state["jobs"]:
        layout.label(text="No jobs")
    for j in reversed(state["jobs"]):
        row = layout.row(align=True)
        active = j["status"] in ("queued", "running", "cancelling")
        icon = {"running": "PLAY", "queued": "TIME", "done": "CHECKMARK", "failed": "ERROR",
                "cancelled": "X", "cancelling": "X"}[j["status"]]
        row.label(text=f"{j['kind']} {j['target']}  {j['status']}  {j['by']}", icon=icon)
        row.operator("cooker.job_log", text="", icon="TEXT").job = j["id"]
        if active:
            row.operator("cooker.cancel", text="", icon="CANCEL").job = j["id"]
    layout.operator("cooker.stop", icon="CANCEL")


PANELS = (("SHOT", "Shot", draw_shot, False), ("HOWTO", "How-To Guide", draw_howto, False),
          ("BOARD", "Board", draw_board, True), ("STILLS", "Stills", draw_stills, True),
          ("PROMPT", "Prompt", draw_prompt, True), ("TAKES", "Takes", draw_takes, True),
          ("JOBS", "Jobs", draw_jobs, False))


def make_panels():
    out = []
    for space in ("VIEW_3D", "SEQUENCE_EDITOR"):
        for key, label, draw, needs_shot in PANELS:
            out.append(type(f"COOKER_PT_{space.lower()}_{key.lower()}", (Base, bpy.types.Panel), {
                "bl_idname": f"COOKER_PT_{space.lower()}_{key.lower()}", "bl_label": label, "bl_space_type": space,
                "draw": draw, "needs_shot": needs_shot,
                "bl_options": set() if key in ("SHOT", "JOBS") else {"DEFAULT_CLOSED"}}))
    return out


class CookerPreferences(bpy.types.AddonPreferences):
    bl_idname = __package__
    cooker_bin: StringProperty(name="cooker command", subtype="FILE_PATH",
                               description="Empty: the cooker in the repository this add-on was loaded from")
    project: StringProperty(name="Project folder", subtype="DIR_PATH",
                            description="Empty: the folder with project.yaml above the open .blend")
    ollama_model: StringProperty(name="Ollama model",
                                 description="Empty: ollama.model in project.yaml. A vision model, so the chat can see stills")

    def draw(self, context):
        self.layout.prop(self, "cooker_bin")
        self.layout.prop(self, "project")
        self.layout.prop(self, "ollama_model")


OPERATORS = (COOKER_OT_refresh, COOKER_OT_clear_error, COOKER_OT_autopilot, COOKER_OT_auto_reroll, COOKER_OT_claim, COOKER_OT_decide,
             COOKER_OT_submit, COOKER_OT_checkpoint_info, COOKER_OT_select, COOKER_OT_view, COOKER_OT_review,
             COOKER_OT_select_strip, COOKER_OT_cancel, COOKER_OT_stop, COOKER_OT_job_log, COOKER_OT_edit_text,
             COOKER_OT_save_text, COOKER_OT_set_value, COOKER_OT_book, COOKER_OT_conform, COOKER_OT_show_camera,
             COOKER_OT_save_camera, COOKER_OT_save_pose, COOKER_OT_open_howto, COOKER_OT_fx,
             COOKER_OT_open_file, COOKER_OT_workflow, COOKER_OT_resume)
_panels = []
_chat_panels = []
_song_panels = []
_dataset_panels = []


class COOKER_PT_text(bpy.types.Panel):
    bl_space_type = "TEXT_EDITOR"
    bl_region_type = "UI"
    bl_category = "Cooker"
    bl_label = "Cooker"

    @classmethod
    def poll(cls, context):
        t = getattr(context.space_data, "text", None)
        return t is not None and "cooker_key" in t

    def draw(self, context):
        t = context.space_data.text
        self.layout.label(text=f"{t['cooker_unit']}  {t['cooker_key']}")
        self.layout.operator("cooker.save_text", icon="FILE_TICK")


@bpy.app.handlers.persistent
def on_load(_):
    state["events_size"] = -1


def register():
    global _previews
    _previews = bpy.utils.previews.new()
    bpy.utils.register_class(CookerPreferences)
    for c in OPERATORS:
        bpy.utils.register_class(c)
    _panels[:] = make_panels() + [COOKER_PT_text]
    for c in _panels:
        bpy.utils.register_class(c)
    from . import chat_ui, dataset_ui, song_ui
    _song_panels[:] = song_ui.register()
    _dataset_panels[:] = dataset_ui.register()
    _chat_panels[:] = chat_ui.register()
    wm = bpy.types.WindowManager
    wm.cooker_show_howto = BoolProperty(
        name="How-To Guide", default=False,
        description="Show or hide the interactive How-To pull-down right inside the Shot panel")
    wm.cooker_howto_section = EnumProperty(
        name="How-To Topic",
        description="Choose a How-To topic to display in the panel",
        items=[(k, v[0], v[1]) for k, v in HOWTO_SECTIONS.items()],
        default="CHECKPOINTS")
    wm.cooker_shot_filter = EnumProperty(name="Filter", items=[
        ("ALL", "All shots", "Every shot in the project"),
        ("OUTSTANDING", "Outstanding only", "Shots that still have unapproved checkpoints"),
        ("SCENE_1", "Scene 1 — The Group Chat", "Scene 1 shots"),
        ("SCENE_2", "Scene 2 — The Fitting", "Scene 2 shots"),
        ("SCENE_3", "Scene 3 — Private Frequency", "Scene 3 shots"),
        ("SCENE_4", "Scene 4 — The Walk", "Scene 4 shots"),
    ], default="ALL", update=on_shot_filter)
    wm.cooker_shot = EnumProperty(name="Shot", items=shot_items, update=on_shot)
    wm.cooker_note = StringProperty(
        name="Note",
        description="Your verbatim director note recorded in decisions.log when approving or rejecting a checkpoint")
    wm.cooker_seeds = StringProperty(
        name="Seeds", default="1,2,3,4",
        description="Comma-separated random seeds for C5 Stills generation (e.g. 1,2,3,4)")
    wm.cooker_take_seeds = StringProperty(
        name="Seeds",
        description="Comma-separated random seeds for C7 Takes generation (empty uses the seeds in the C6 prompt book)")
    wm.cooker_fx_region = EnumProperty(name="Glow region", items=[
        ("frame", "Whole frame", "Pulse all bright line work in the frame"),
        ("chest", "Chest", "Pulse only around the chest, found by DWPose on the take")])
    wm.cooker_fx_ref = StringProperty(name="Warp reference", subtype="FILE_PATH",
                                      description="Reference video whose movement is retimed to the beat")
    wm.cooker_fx_start = FloatProperty(name="Start", min=0.0, unit="TIME_ABSOLUTE",
                                       description="Second of the reference where the phrase starts")
    wm.cooker_checkpoint = EnumProperty(name="Checkpoint", description=GATE_EXPLANATION, items=[
        ("C4", "C4 Board", CHECKPOINT_HELP["C4"]),
        ("C6", "C6 Go (Prompt Book)", CHECKPOINT_HELP["C6"]),
        ("C8", "C8 Cut", CHECKPOINT_HELP["C8"])])
    wm.cooker_stage_file = EnumProperty(
        name="Stage File",
        description="Choose any underlying file for this shot (C4 .blend/hook, C5/C7 ComfyUI workflow, C6 prompt book, shot.yaml)",
        items=stage_file_items)
    bpy.app.handlers.load_post.append(on_load)
    bpy.app.timers.register(client.pump, first_interval=0.5, persistent=True)


def unregister():
    if bpy.app.timers.is_registered(client.pump):
        bpy.app.timers.unregister(client.pump)
    if on_load in bpy.app.handlers.load_post:
        bpy.app.handlers.load_post.remove(on_load)
    wm = bpy.types.WindowManager
    for p in ("cooker_show_howto", "cooker_howto_section", "cooker_shot_filter", "cooker_shot",
              "cooker_note", "cooker_seeds", "cooker_take_seeds", "cooker_checkpoint", "cooker_stage_file",
              "cooker_fx_region", "cooker_fx_ref", "cooker_fx_start"):
        if hasattr(wm, p):
            delattr(wm, p)
    from . import chat_ui, dataset_ui, song_ui
    chat_ui.unregister(_chat_panels)
    dataset_ui.unregister(_dataset_panels)
    song_ui.unregister(_song_panels)
    for c in reversed(_panels):
        bpy.utils.unregister_class(c)
    for c in reversed(OPERATORS):
        bpy.utils.unregister_class(c)
    bpy.utils.unregister_class(CookerPreferences)
    bpy.utils.previews.remove(_previews)
