"""The Dataset panel: a character LoRA dataset's batches, screened by the director at D1, then exported.
Every button is a `cooker dataset ...` or `cooker approve D1 ...` command, like the other panels.
"""
from pathlib import Path

import bpy
from bpy.props import EnumProperty, StringProperty

from . import client
from .client import state

ICON = {"approved": "CHECKMARK", "rejected": "X", "pending": "DOT", "changed": "ERROR", "old canon": "TIME"}

selected = set()
_names, _batches = [], []


def datasets():
    return (state["status"] or {}).get("datasets") or []


def current():
    name = getattr(bpy.context.window_manager, "cooker_dataset", "")
    return next((d for d in datasets() if d["name"] == name), None)


def current_batch(ds):
    b = getattr(bpy.context.window_manager, "cooker_dataset_batch", "")
    return next((x for x in ds["batches"] if x["batch"] == b), None) if ds else None


def name_items(self, context):
    _names[:] = [(d["name"], d["name"], f"cast {d['cast']}") for d in datasets()] or [("", "no datasets", "")]
    return _names


def batch_items(self, context):
    ds = current()
    _batches[:] = [(b["batch"], b["batch"], f"{len(b['images'])} images") for b in (ds or {}).get("batches", [])] \
        or [("", "no batches", "")]
    return _batches


def clear(self, context):
    selected.clear()


class COOKER_OT_dataset_select(bpy.types.Operator):
    bl_idname = "cooker.dataset_select"
    bl_label = "Select"
    bl_description = "Select or deselect this image for your decision"
    path: StringProperty()

    def execute(self, context):
        selected.symmetric_difference_update({self.path})
        return {"FINISHED"}


class COOKER_OT_dataset_action(bpy.types.Operator):
    bl_idname = "cooker.dataset_action"
    bl_label = "Dataset"
    action: StringProperty()

    @classmethod
    def description(cls, context, properties):
        return {"new": "Make the dataset folder and dataset.yaml for the cast member named above",
                "batch": "Make the next empty batch folder; put NN_slug.png and NN_slug.txt captions in it",
                "sheet": "Make this batch's numbered contact sheet and open it",
                "check": "Caption and coverage advice (never screens an image)",
                "export": "Copy the approved images, captions and control pairs to the folder above"
                }.get(getattr(properties, "action", ""), "Dataset")

    def execute(self, context):
        wm, ds = context.window_manager, current()
        a = self.action
        if a == "new":
            if not (wm.cooker_dataset_new.strip() and wm.cooker_dataset_cast.strip() and wm.cooker_dataset_trigger.strip()):
                self.report({"ERROR"}, "Write the dataset name, the cast member and the trigger first")
                return {"CANCELLED"}
            client.run(["dataset", "new", wm.cooker_dataset_new.strip(), "--cast", wm.cooker_dataset_cast.strip(),
                        "--trigger", wm.cooker_dataset_trigger.strip()])
            return {"FINISHED"}
        if ds is None:
            self.report({"ERROR"}, "No dataset selected")
            return {"CANCELLED"}
        args = ["dataset", a, ds["name"]]
        on_done = None
        if a == "sheet":
            if not wm.cooker_dataset_batch:
                self.report({"ERROR"}, "No batch selected")
                return {"CANCELLED"}
            args += ["--batch", wm.cooker_dataset_batch]

            def on_done(r):
                bpy.ops.media-cooker.view(path=r["made"][0])
        elif a == "check":
            def on_done(r):
                state["dataset_check"] = r
        elif a == "export":
            if not wm.cooker_dataset_out.strip():
                self.report({"ERROR"}, "Choose an empty folder to export into")
                return {"CANCELLED"}
            args += ["--out", bpy.path.abspath(wm.cooker_dataset_out.strip())]

            def on_done(r):
                state["dataset_note"] = f"exported {r['images']} images" + (
                    f"; held back: {'; '.join(r['held_back'])}" if r["held_back"] else "")
        client.run(args, on_done)
        return {"FINISHED"}


class COOKER_OT_dataset_decide(bpy.types.Operator):
    bl_idname = "cooker.dataset_decide"
    bl_label = "Screen"
    bl_description = "Record your verdict on the selected images, with your note verbatim; rejected ones go to rejected/"
    verdict: StringProperty(default="approved")

    def execute(self, context):
        wm, ds = context.window_manager, current()
        b = current_batch(ds)
        note = wm.cooker_dataset_note.strip()
        files = sorted(f for f in selected if b and any(i["file"] == f for i in b["images"]))
        if not note:
            self.report({"ERROR"}, "Write your note first: it is recorded verbatim")
            return {"CANCELLED"}
        if not files:
            self.report({"ERROR"}, "Select the images in this batch the verdict is about")
            return {"CANCELLED"}
        args = ["approve", "D1", f"dataset:{ds['name']}/{b['batch']}", "--note", note, "--verdict", self.verdict]
        for f in files:
            args += ["--file", f]

        def done(r):
            wm.cooker_dataset_note = ""
            selected.clear()
        client.run(args, done)
        return {"FINISHED"}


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


def draw_dataset(self, context):
    layout, wm = self.layout, context.window_manager
    ds = current()
    if ds is None:
        if datasets():
            layout.prop(wm, "cooker_dataset", text="Dataset")
        box = layout.box()
        box.label(text="New dataset")
        box.prop(wm, "cooker_dataset_new", text="Name")
        box.prop(wm, "cooker_dataset_cast", text="Cast")
        box.prop(wm, "cooker_dataset_trigger", text="Trigger")
        box.operator("cooker.dataset_action", text="Make dataset", icon="ADD").action = "new"
        return
    layout.prop(wm, "cooker_dataset", text="Dataset")
    box = layout.box()
    box.label(text=f"Cast {ds['cast']}: canon (C3) {ds['canon']}", icon=ICON.get(ds["canon"], "DOT"))
    if ds["counts"]:
        box.label(text=", ".join(f"{n} {k}" for k, n in sorted(ds["counts"].items())))
    row = box.row(align=True)
    row.operator("cooker.dataset_action", text="New batch", icon="ADD").action = "batch"
    row.operator("cooker.dataset_action", text="Check", icon="VIEWZOOM").action = "check"
    chk = state.get("dataset_check")
    if chk and chk.get("dataset") == ds["name"]:
        for w in chk["warnings"]:
            wrap(box, w, icon="ERROR")
        if chk["gaps"]:
            wrap(box, "Not covered yet: " + ", ".join(chk["gaps"]), icon="INFO")

    row = layout.row(align=True)
    row.prop(wm, "cooker_dataset_batch", text="Batch")
    row.operator("cooker.dataset_action", text="Sheet", icon="IMAGE_DATA").action = "sheet"
    b = current_batch(ds)
    if b:
        col = layout.box().column(align=True)
        for img in b["images"]:
            row = col.row(align=True)
            row.operator("cooker.dataset_select", text=Path(img["file"]).stem, depress=img["file"] in selected,
                         icon=ICON.get(img["status"], "DOT")).path = img["file"]
            row.operator("cooker.view", text="", icon="HIDE_OFF").path = img["file"]
        if not b["images"]:
            col.label(text="empty: put NN_slug.png + NN_slug.txt in this batch folder")

    box = layout.box()
    box.label(text=f"Your screening ({len(selected)} selected)")
    box.prop(wm, "cooker_dataset_note", text="Note")
    row = box.row(align=True)
    op = row.operator("cooker.dataset_decide", text="Approve", icon="CHECKMARK")
    op.verdict = "approved"
    op = row.operator("cooker.dataset_decide", text="Reject", icon="X")
    op.verdict = "rejected"

    box = layout.box()
    box.prop(wm, "cooker_dataset_out", text="Export to")
    box.operator("cooker.dataset_action", text="Export", icon="EXPORT").action = "export"
    if state.get("dataset_note"):
        wrap(box, state["dataset_note"], icon="INFO")


class DatasetBase:
    bl_region_type = "UI"
    bl_category = "Cooker"
    bl_label = "Dataset"
    bl_options = {"DEFAULT_CLOSED"}

    @classmethod
    def poll(cls, context):
        s = state["status"]
        return bool(s) and s.get("kind", "film") != "song"

    def draw(self, context):
        draw_dataset(self, context)


OPERATORS = (COOKER_OT_dataset_select, COOKER_OT_dataset_action, COOKER_OT_dataset_decide)
PROPS = ("cooker_dataset", "cooker_dataset_batch", "cooker_dataset_note", "cooker_dataset_out", "cooker_dataset_new",
         "cooker_dataset_cast", "cooker_dataset_trigger")


def register():
    for c in OPERATORS:
        bpy.utils.register_class(c)
    panels = [type(f"COOKER_PT_{space.lower()}_dataset", (DatasetBase, bpy.types.Panel),
                   {"bl_idname": f"COOKER_PT_{space.lower()}_dataset", "bl_space_type": space})
              for space in ("VIEW_3D", "SEQUENCE_EDITOR")]
    for c in panels:
        bpy.utils.register_class(c)
    wm = bpy.types.WindowManager
    wm.cooker_dataset = EnumProperty(name="Dataset", items=name_items, update=clear)
    wm.cooker_dataset_batch = EnumProperty(name="Batch", items=batch_items, update=clear)
    wm.cooker_dataset_note = StringProperty(name="Note", description="Your words, recorded verbatim in decisions.log")
    wm.cooker_dataset_out = StringProperty(name="Export to", subtype="DIR_PATH",
                                           description="An empty folder for the trainer's images, captions and pairs")
    wm.cooker_dataset_new = StringProperty(name="Name", description="lower case, digits and _")
    wm.cooker_dataset_cast = StringProperty(name="Cast", description="A cast name from project.yaml")
    wm.cooker_dataset_trigger = StringProperty(name="Trigger", description="The LoRA's trigger token, e.g. ATNDA")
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
