"""Chat panel. The thread lives in the project (.media-cooker/chat/); this panel sends a line and applies scene actions."""
import json
import math
import sys

import bpy
from bpy.props import CollectionProperty, EnumProperty, IntProperty, StringProperty

from . import client


def scene_snapshot(context):
    """Names, places, and materials in the open file, so a chat line can only edit what is there."""
    objects = []
    for ob in context.scene.objects:
        mats = []
        if ob.type in {"MESH", "CURVE", "FONT"} and ob.data:
            mats = [s.material.name for s in ob.material_slots if s.material]
        objects.append({
            "name": ob.name,
            "type": ob.type,
            "collection": ob.users_collection[0].name if ob.users_collection else "",
            "location": [round(v, 3) for v in ob.location],
            "hide": bool(ob.hide_render or ob.hide_get()),
            "materials": mats[:6],
            "prop": ob["prop"] if "prop" in ob.keys() else None,
        })
    return {"objects": objects, "materials": sorted(m.name for m in bpy.data.materials if not m.name.startswith("_"))}


def write_snapshot(context):
    root = client.project_root()
    if root is None:
        raise RuntimeError("no project")
    d = root / ".media-cooker" / "tmp"
    d.mkdir(parents=True, exist_ok=True)
    path = d / "scene.json"
    path.write_text(json.dumps(scene_snapshot(context)), encoding="utf-8", newline="\n")
    return str(path)


def _set_socket(mat, node, key, value):
    sock = node.inputs[key]
    if sock.is_linked:
        for link in list(sock.links):
            mat.node_tree.links.remove(link)
    sock.default_value = value


def apply_scene_edit(a):
    op = a.get("op")
    if op == "move_object":
        ob = bpy.data.objects[a["name"]]
        ob.location = a["location"]
        if "rotation" in a:
            ob.rotation_mode = "XYZ"
            ob.rotation_euler = [math.radians(v) for v in a["rotation"]]
        if "scale" in a:
            ob.scale = a["scale"]
        return
    if op == "hide_object":
        ob = bpy.data.objects[a["name"]]
        hide = bool(a["hide"])
        ob.hide_viewport = hide
        ob.hide_render = hide
        ob.hide_set(hide)
        return
    if op == "set_material":
        mat = bpy.data.materials[a["material"]]
        mat.use_nodes = True
        node = next((n for n in mat.node_tree.nodes if n.type == "BSDF_PRINCIPLED"), None)
        if node is None:
            node = mat.node_tree.nodes.new("ShaderNodeBsdfPrincipled")
        if "color" in a:
            color = (*a["color"], 1.0)
            _set_socket(mat, node, "Base Color", color)
            mat.diffuse_color = color
        if "roughness" in a:
            _set_socket(mat, node, "Roughness", a["roughness"])
        if "metallic" in a:
            _set_socket(mat, node, "Metallic", a["metallic"])
        return
    if op == "assign_material":
        ob = bpy.data.objects[a["object"]]
        mat = bpy.data.materials[a["material"]]
        slot = int(a.get("slot") or 0)
        while len(ob.material_slots) <= slot:
            ob.data.materials.append(None)
        ob.material_slots[slot].material = mat


def apply_actions(actions):
    """Run the scene changes on the open file. Tool calls only named them."""
    mod = sys.modules[__package__]
    ctx = bpy.context
    touched = False
    for a in actions:
        op = a.get("op")
        holder = type("Call", (), {"unit": a.get("unit", ""), "path": a.get("path", ""),
                                    "report": lambda self, level, msg: client.state.__setitem__("error", msg)})()
        try:
            if op == "show_camera":
                mod.COOKER_OT_show_camera.execute(holder, ctx)
            elif op == "view":
                mod.COOKER_OT_view.execute(holder, ctx)
            elif op == "review":
                mod.COOKER_OT_review.execute(holder, ctx)
            elif op in ("move_object", "hide_object", "set_material", "assign_material"):
                apply_scene_edit(a)
                touched = True
        except Exception as e:
            client.state["error"] = f"{op}: {e}"
    if touched:
        ctx.view_layer.update()
        try:
            write_snapshot(ctx)
        except Exception:
            pass


class COOKER_OT_chat_send(bpy.types.Operator):
    bl_idname = "cooker.chat_send"
    bl_label = "Send"
    bl_description = "Send this line to the Ollama model. The thread is saved in the project"

    def execute(self, context):
        wm = context.window_manager
        text = wm.cooker_chat_text.strip()
        if not text:
            self.report({"ERROR"}, "Write a message first")
            return {"CANCELLED"}
        try:
            scene = write_snapshot(context)
        except Exception as e:
            self.report({"ERROR"}, str(e))
            return {"CANCELLED"}
        wm.cooker_chat_text = ""
        spoken = list(client.state.get("chat_transcript") or [])
        spoken.append({"role": "user", "content": text})
        client.state["chat_transcript"] = spoken
        client.state["chat_waiting"] = True
        client.state["chat_waiting_sid"] = wm.cooker_chat_session if wm.cooker_chat_session != "-" else ""
        client.state["chat_line_sig"] = None
        args = ["chat", "send", "--text", text, "--scene", scene]
        if wm.cooker_chat_session and wm.cooker_chat_session != "-":
            args += ["--session", wm.cooker_chat_session]
        if wm.cooker_shot:
            args += ["--shot", wm.cooker_shot]
        model = wm.cooker_chat_model or client.prefs().ollama_model.strip()
        if model:
            args += ["--model", model]

        def done(result):
            client.state["chat_waiting"] = False
            client.state["chat_waiting_sid"] = ""
            client.state["chat_transcript"] = result["transcript"]
            client.state["chat_line_sig"] = None
            sid = result.get("session") or ""
            if sid:
                client._remember_session(sid)
                client.state["chat_session_hold"] = True
                try:
                    wm.cooker_chat_session = sid
                finally:
                    client.state["chat_session_hold"] = False
            apply_actions(result.get("actions") or [])
            client.refresh()

        def failed(doc):
            client.state["chat_waiting"] = False
            client.state["chat_waiting_sid"] = ""
            lines = list(client.state.get("chat_transcript") or [])
            lines.append({"role": "assistant", "content": doc.get("error") or "no reply"})
            client.state["chat_transcript"] = lines
            client.state["chat_line_sig"] = None

        client.run(args, done, label="chat", on_fail=failed)
        return {"FINISHED"}


class COOKER_OT_chat_new(bpy.types.Operator):
    bl_idname = "cooker.chat_new"
    bl_label = "New thread"
    bl_description = "Start a new thread. The previous one stays in .media-cooker/chat/"

    def execute(self, context):
        def done(result):
            sid = result["id"]
            title = result.get("title") or sid
            rows = [s for s in (client.state.get("chat_sessions") or []) if s.get("id") != sid]
            rows.insert(0, {"id": sid, "title": title, "messages": result.get("messages") or 0, "started": ""})
            client.state["chat_sessions"] = rows
            client.state["chat_transcript"] = []
            client.state["chat_waiting"] = False
            client.state["chat_follow_sid"] = sid
            client.state["chat_mtime"] = None
            client.state["chat_line_sig"] = None
            wm = context.window_manager
            client.state["chat_session_hold"] = True
            try:
                wm.cooker_chat_session = sid
                wm.cooker_chat_title = title
            finally:
                client.state["chat_session_hold"] = False

        client.run(["chat", "new"], done, label="chat")
        return {"FINISHED"}


class COOKER_OT_chat_rename(bpy.types.Operator):
    bl_idname = "cooker.chat_rename"
    bl_label = "Rename"
    bl_description = "Save the name in the field as this thread's name. The thread itself stays the same"

    def execute(self, context):
        wm = context.window_manager
        sid = wm.cooker_chat_session
        title = wm.cooker_chat_title.strip()
        if not sid or sid == "-":
            self.report({"ERROR"}, "Choose a thread first")
            return {"CANCELLED"}
        if not title:
            self.report({"ERROR"}, "Write a name first")
            return {"CANCELLED"}

        def done(result):
            for row in client.state.get("chat_sessions") or []:
                if row.get("id") == result["id"]:
                    row["title"] = result["title"]
            wm.cooker_chat_title = result["title"]

        client.run(["chat", "rename", sid, "--title", title], done, label="rename")
        return {"FINISHED"}


def _ui_font():
    import blf
    system = bpy.context.preferences.system
    try:
        points = bpy.context.preferences.ui_styles[0].widget.points or 11
    except Exception:
        points = 11
    dpi = getattr(system, "dpi", 72) or 72
    pixel = getattr(system, "pixel_size", 1.0) or 1.0
    blf.size(0, points * (dpi / 72.0) * pixel)
    return blf


def row_px(context):
    """Pixels of text that fit one chat row, after the sidebar inset, the icon, and the scrollbar."""
    region = getattr(context, "region", None)
    width = getattr(region, "width", 0) or 0
    if width < 40:
        return 200
    system = context.preferences.system
    ui_scale = getattr(system, "ui_scale", 1.0) or 1.0
    pixel = getattr(system, "pixel_size", 1.0) or 1.0
    pad = 52 * ui_scale * pixel
    return max(80, int(width - pad))


def split_lines(text, max_px):
    """Break on word boundaries so each row uses the width it is given."""
    blf = _ui_font()
    max_px = max(40, int(max_px))
    words = []
    for word in str(text).split():
        if blf.dimensions(0, word)[0] <= max_px:
            words.append(word)
            continue
        chunk = ""
        for ch in word:
            trial = chunk + ch
            if chunk and blf.dimensions(0, trial)[0] > max_px:
                words.append(chunk)
                chunk = ch
            else:
                chunk = trial
        if chunk:
            words.append(chunk)
    out, line = [], ""
    for word in words:
        trial = word if not line else f"{line} {word}"
        if line and blf.dimensions(0, trial)[0] > max_px:
            out.append(line)
            line = word
        else:
            line = trial
    if line:
        out.append(line)
    return out or [""]


def _stack(messages):
    """Oldest first. The newest row sits just above the input."""
    out = []
    for m in messages or []:
        role = m.get("role")
        text = (m.get("content") or "").strip()
        if role == "tool":
            name = m.get("tool") or "tool"
            out.append((name, text or "done", "TOOL_SETTINGS"))
        elif m.get("source") == "job" or text.startswith("[cooker]"):
            out.append(("Cooker", text, "INFO"))
        elif role == "user":
            out.append(("You", text, "USER"))
        elif text:
            out.append(("Ollama", text, "OUTLINER_OB_LIGHT"))
    return out


def _line_sig(context):
    msgs = client.state.get("chat_transcript") or []
    last = msgs[-1] if msgs else {}
    return (
        row_px(context),
        client.state.get("chat_mtime"),
        client.state.get("chat_follow_sid"),
        len(msgs),
        (last.get("role"), (last.get("content") or "")[-80:]),
        bool(client.state.get("chat_waiting")),
        bool(client.state.get("chat_follow_busy")),
    )


def _fill_lines(width):
    wm = bpy.context.window_manager
    if not hasattr(wm, "cooker_chat_lines"):
        return
    wm.cooker_chat_lines.clear()
    view = wm.cooker_chat_session or ""
    waiting_sid = client.state.get("chat_waiting_sid") or ""
    waiting = bool(client.state.get("chat_follow_busy")) or (
        bool(client.state.get("chat_waiting")) and (not waiting_sid or waiting_sid == view))
    stack = _stack(client.state.get("chat_transcript"))
    if not stack and not waiting:
        row = wm.cooker_chat_lines.add()
        row.text = "The reply will appear here."
        row.icon = "NONE"
    for who, text, icon in stack:
        first = True
        for line in split_lines(f"{who}: {text}", width):
            row = wm.cooker_chat_lines.add()
            row.text = line
            row.icon = icon if first else "BLANK1"
            first = False
    if waiting:
        row = wm.cooker_chat_lines.add()
        row.text = "Ollama is replying…"
        row.icon = "TIME"
    if len(wm.cooker_chat_lines):
        wm.cooker_chat_line_index = len(wm.cooker_chat_lines) - 1


def ensure_lines(context):
    sig = _line_sig(context)
    if sig == client.state.get("chat_line_sig"):
        return
    client.state["chat_lines_pending_sig"] = sig
    client.state["chat_lines_pending_width"] = row_px(context)
    if client.state.get("chat_lines_pending"):
        return
    client.state["chat_lines_pending"] = True

    def build():
        client.state["chat_lines_pending"] = False
        try:
            _fill_lines(client.state.get("chat_lines_pending_width") or 200)
        except Exception as e:
            client.state["error"] = f"chat lines: {e}"
        client.state["chat_line_sig"] = client.state.get("chat_lines_pending_sig")
        client.redraw()
        return None

    bpy.app.timers.register(build, first_interval=0.0)


def _session_file(sid):
    root = client.project_root()
    if root is None or not sid or sid == "-" or "/" in sid or "\\" in sid or ".." in sid:
        return None
    f = (root / ".media-cooker" / "chat" / f"{sid}.jsonl").resolve()
    if (root / ".media-cooker" / "chat").resolve() not in f.parents:
        return None
    return f


def _load_session(sid):
    f = _session_file(sid)
    if f is None or not f.is_file():
        return
    title = sid
    msgs = []
    for line in f.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        row = json.loads(line)
        if row.get("kind") == "session":
            title = row.get("title") or sid
        elif row.get("kind") == "message":
            msgs.append({"role": row["role"], "content": row.get("content") or "", "tool": row.get("tool"),
                          "source": row.get("source")})
    client.state["chat_transcript"] = msgs
    client.state["chat_mtime"] = f.stat().st_mtime_ns
    client.state["chat_follow_sid"] = sid
    client.state["chat_line_sig"] = None
    wm = bpy.context.window_manager
    if getattr(wm, "cooker_chat_title", None) != title:
        wm.cooker_chat_title = title


def _on_session(self, context):
    if client.state.get("chat_session_hold"):
        return
    sid = self.cooker_chat_session
    if not sid or sid == "-":
        return
    _load_session(sid)


def session_items(self, context):
    rows = sorted(client.state.get("chat_sessions") or [], key=lambda s: s.get("id") or "", reverse=True)
    items = []
    for s in rows:
        sid = s.get("id") or ""
        if not sid:
            continue
        label = s.get("title") or sid
        items.append((sid, label, f"{sid} · {s.get('messages', 0)} messages"))
    if not items:
        items = [("-", "No thread yet", "Send a message or start one")]
    return items


def project_model():
    """ollama.model in project.yaml. The menu starts here until a model is chosen in the panel."""
    root = client.project_root()
    if root is None:
        return ""
    try:
        lines = (root / "project.yaml").read_text(encoding="utf-8").splitlines()
    except OSError:
        return ""
    in_ollama = False
    for line in lines:
        if line.startswith("ollama:"):
            in_ollama = True
            continue
        if in_ollama and line and not line[:1].isspace():
            break
        if in_ollama and line.strip().startswith("model:"):
            return line.split(":", 1)[1].split("#", 1)[0].strip().strip("\"'")
    return ""


def model_items(self, context):
    names, labels = [], {}
    for m in client.state.get("chat_models") or []:
        if isinstance(m, dict):
            name = m.get("name") or ""
            size = m.get("size") or 0
            label = f"{name}  ({size / 1e9:.1f} GB)" if size else name
        else:
            name = label = str(m)
        if name and name not in labels:
            names.append(name)
            labels[name] = label
    preferred = ""
    try:
        preferred = client.prefs().ollama_model.strip()
    except Exception:
        preferred = ""
    preferred = preferred or project_model()
    if preferred:
        if preferred in labels:
            names.remove(preferred)
        else:
            labels[preferred] = preferred
        names.insert(0, preferred)
    if not names:
        names, labels = ["gemma4:26b"], {"gemma4:26b": "gemma4:26b"}
    return [(n, labels[n], "Ollama model for the next message") for n in names]


def _remember_model(self, context):
    if client.state.get("chat_model_hold"):
        return
    name = self.cooker_chat_model
    if not name:
        return
    client.state["chat_model_chosen"] = True
    try:
        prefs = client.prefs()
    except Exception:
        return
    if prefs.ollama_model != name:
        prefs.ollama_model = name


def _got_models(result):
    client.state["chat_models_busy"] = False
    client.state["chat_models_loaded"] = True
    client.state["chat_models"] = result or []
    names = [m["name"] for m in client.state["chat_models"] if m.get("name")]
    if not names or client.state.get("chat_model_chosen"):
        return
    want = ""
    try:
        want = client.prefs().ollama_model.strip()
    except Exception:
        want = ""
    want = want or project_model()
    if want not in names:
        want = names[0]
    wm = bpy.context.window_manager
    if wm.cooker_chat_model == want:
        return
    client.state["chat_model_hold"] = True
    try:
        wm.cooker_chat_model = want
    finally:
        client.state["chat_model_hold"] = False


def _models_failed(_doc):
    client.state["chat_models_busy"] = False
    client.state["chat_models_error"] = True


def ask_models():
    if client.state.get("chat_models_loaded") or client.state.get("chat_models_busy") or client.state.get("chat_models_error"):
        return
    client.state["chat_models_busy"] = True
    client.run(["chat", "models"], _got_models, label="models", on_fail=_models_failed)


def _got_sessions(result):
    client.state["chat_sessions_busy"] = False
    client.state["chat_sessions_loaded"] = True
    client.state["chat_sessions"] = result or []
    wm = bpy.context.window_manager
    ids = [s.get("id") for s in client.state["chat_sessions"]]
    cur = getattr(wm, "cooker_chat_session", "") or ""
    if cur in ids:
        _load_session(cur)
        return
    pick = next((s["id"] for s in reversed(client.state["chat_sessions"]) if s.get("messages")), "")
    if not pick and client.state["chat_sessions"]:
        pick = client.state["chat_sessions"][-1]["id"]
    if not pick:
        return
    client.state["chat_session_hold"] = True
    try:
        wm.cooker_chat_session = pick
    finally:
        client.state["chat_session_hold"] = False
    _load_session(pick)


def _sessions_failed(_doc):
    client.state["chat_sessions_busy"] = False


def ask_sessions():
    if client.state.get("chat_sessions_loaded") or client.state.get("chat_sessions_busy"):
        return
    client.state["chat_sessions_busy"] = True
    client.run(["chat", "sessions"], _got_sessions, label="threads", on_fail=_sessions_failed)


class COOKER_OT_chat_models(bpy.types.Operator):
    bl_idname = "cooker.chat_models"
    bl_label = "Refresh Models"
    bl_description = "Load the models installed in Ollama"

    def execute(self, context):
        client.state["chat_models"] = []
        client.state["chat_models_busy"] = False
        client.state["chat_models_loaded"] = False
        client.state["chat_models_error"] = False
        ask_models()
        return {"FINISHED"}


class COOKER_PG_chat_line(bpy.types.PropertyGroup):
    text: StringProperty(name="Line")
    icon: StringProperty(name="Icon", default="NONE")


class COOKER_UL_chat(bpy.types.UIList):
    """The thread, one wrapped row per entry, with its own vertical scrollbar."""

    def draw_item(self, context, layout, data, item, icon, active_data, active_propname, index):
        layout.label(text=item.text, icon=item.icon or "NONE")


def draw_chat(self, context):
    ask_models()
    ask_sessions()
    ensure_lines(context)
    layout, wm = self.layout, context.window_manager
    box = layout.box()
    for line in client.activity_lines():
        box.label(text=line)
    row = layout.row(align=True)
    row.prop(wm, "cooker_chat_model", text="")
    row.operator("cooker.chat_models", text="", icon="FILE_REFRESH")
    if client.state.get("chat_models_error"):
        err = client.state.get("error") or "Could not list Ollama models"
        layout.label(text=err.replace("models: ", "", 1), icon="ERROR")
    row = layout.row(align=True)
    row.prop(wm, "cooker_chat_session", text="")
    row.operator("cooker.chat_new", text="", icon="ADD")
    row = layout.row(align=True)
    row.prop(wm, "cooker_chat_title", text="Name")
    row.operator("cooker.chat_rename", text="Rename")
    # Oldest at the top of the list. The active row is the newest, so it sits against the input below.
    layout.template_list("COOKER_UL_chat", "cooker_chat", wm, "cooker_chat_lines", wm, "cooker_chat_line_index", rows=8)
    layout.label(text="Enter chat / prompt for AI model here")
    layout.prop(wm, "cooker_chat_text", text="")
    layout.operator("cooker.chat_send", icon="PLAY")


def panels():
    out = []
    for space in ("VIEW_3D", "SEQUENCE_EDITOR"):
        name = f"COOKER_PT_{space.lower()}_chat"
        out.append(type(name, (bpy.types.Panel,), {
            "bl_idname": name, "bl_label": "Chat", "bl_space_type": space,
            "bl_region_type": "UI", "bl_category": "Cooker", "draw": draw_chat}))
    return out


CLASSES = (COOKER_OT_chat_send, COOKER_OT_chat_new, COOKER_OT_chat_rename, COOKER_OT_chat_models,
           COOKER_PG_chat_line, COOKER_UL_chat)


def register():
    for c in CLASSES:
        bpy.utils.register_class(c)
    made = panels()
    for c in made:
        bpy.utils.register_class(c)
    wm = bpy.types.WindowManager
    wm.cooker_chat_text = StringProperty(name="Message", description="What you want done in this session")
    wm.cooker_chat_session = EnumProperty(
        name="Thread", items=session_items, update=_on_session,
        description="Which saved thread this panel shows")
    wm.cooker_chat_title = StringProperty(name="Name", description="Name for the thread selected above")
    wm.cooker_chat_model = EnumProperty(
        name="Model", items=model_items, update=_remember_model,
        description="Which installed Ollama model answers the next message")
    wm.cooker_chat_lines = CollectionProperty(type=COOKER_PG_chat_line)
    wm.cooker_chat_line_index = IntProperty(name="Line", default=0)
    return made


def _drop(c):
    try:
        bpy.utils.unregister_class(c)
    except RuntimeError:
        pass


def unregister(made):
    wm = bpy.types.WindowManager
    for p in ("cooker_chat_text", "cooker_chat_session", "cooker_chat_title", "cooker_chat_model",
              "cooker_chat_lines", "cooker_chat_line_index"):
        if hasattr(wm, p):
            delattr(wm, p)
    for c in reversed(made or []):
        _drop(c)
    for c in reversed(CLASSES):
        _drop(c)

