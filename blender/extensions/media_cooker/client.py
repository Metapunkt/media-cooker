"""The add-on's only link to the kit: `cooker --json --as "director (studio)" ...`, run off Blender's main thread.

Results come back through a queue drained by a timer on the main thread, so the UI never waits on the kit. The add-on
also watches .media-cooker/events.jsonl and refreshes when anything happens, whoever did it.
"""
import json
import os
import queue
import shutil
import subprocess
import threading
import time
from pathlib import Path
from urllib import request

import bpy

ACTOR = "director (studio)"
PACKAGE = __package__

_done = queue.Queue()
# Reload keeps this dict. Replacing it would split the add-on from the timer.
if "state" not in globals() or not isinstance(globals().get("state"), dict):
    state = {"status": None, "media": {}, "jobs": [], "error": "", "busy": 0, "events_size": -1, "shot_cards": {}}
else:
    state.setdefault("status", None)
    state.setdefault("media", {})
    state.setdefault("jobs", [])
    state.setdefault("error", "")
    state.setdefault("busy", 0)
    state.setdefault("events_size", -1)
    state.setdefault("shot_cards", {})


def prefs():
    return bpy.context.preferences.addons[PACKAGE].preferences


def cooker_bin():
    p = prefs().cooker_bin.strip()
    if p:
        return bpy.path.abspath(p)
    kit = Path(__file__).resolve().parents[3]
    if os.name == "nt":  # bin/cooker is a POSIX shell script; use the kit's console script instead
        exe = kit / ".venv" / "Scripts" / "cooker.exe"
        return str(exe) if exe.is_file() else (shutil.which("cooker") or str(exe))
    return str(kit / "bin" / "cooker")


def project_root():
    p = prefs().project.strip()
    if p:
        return Path(bpy.path.abspath(p))
    if bpy.data.filepath:
        for d in Path(bpy.data.filepath).resolve().parents:
            if (d / "project.yaml").is_file():
                return d
            if (d / "production" / "project.yaml").is_file():
                return d / "production"
    return None


def run(args, on_done=None, label=None, on_fail=None):
    """Run a cooker command in a thread; on_done(result) is called on the main thread if it succeeds."""
    root = project_root()
    if root is None:
        state["error"] = "no project: save the .blend inside the project or set the project folder in preferences"
        return
    cmd = [cooker_bin(), "--project", str(root), "--json", "--as", ACTOR, *args]

    def work():
        try:
            out = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", cwd=root)
            lines = out.stdout.strip().splitlines()
            doc = json.loads(lines[-1]) if lines else {"ok": False, "error": out.stderr.strip()[-400:] or "no output"}
        except Exception as e:  # the kit missing or broken must not take Blender down
            doc = {"ok": False, "error": str(e)}
        _done.put((on_done, doc, label or args[0], on_fail))

    state["busy"] += 1
    threading.Thread(target=work, daemon=True).start()


def refresh_shot(shot):
    run(["media", shot], lambda r: state["media"].__setitem__(shot, r))
    run(["shot", "get", shot], lambda r: state["shot_cards"].__setitem__(shot, r))


def refresh(shot=None):
    def got_status(r):
        state["status"] = r
        s = current_shot()
        if s and s not in state["media"]:
            refresh_shot(s)
    run(["status"], got_status)
    run(["jobs", "--all"], lambda r: state.__setitem__("jobs", r[-8:]))
    shot = shot or current_shot()
    if shot:
        refresh_shot(shot)


def current_shot():
    wm = bpy.context.window_manager
    return getattr(wm, "cooker_shot", "") or None


def shots():
    s = state["status"]
    if not s:
        return []
    seen = []
    for u in s["units"]:
        if u["shot"] not in seen:
            seen.append(u["shot"])
    return seen


def redraw():
    for win in bpy.context.window_manager.windows:
        for area in win.screen.areas:
            if area.type in ("VIEW_3D", "SEQUENCE_EDITOR", "TEXT_EDITOR"):
                area.tag_redraw()


def _service_urls():
    comfy, ollama = "http://127.0.0.1:8188", "http://127.0.0.1:11434"
    root = project_root()
    if root is None:
        return comfy, ollama
    try:
        text = (root / "project.yaml").read_text(encoding="utf-8").splitlines()
    except OSError:
        return comfy, ollama
    section = None
    for line in text:
        if line.startswith("comfy:"):
            section = "comfy"
            continue
        if line.startswith("ollama:"):
            section = "ollama"
            continue
        if line and not line[:1].isspace():
            section = None
            continue
        if section and "url:" in line:
            url = line.split("url:", 1)[1].split("#", 1)[0].strip().strip("\"'")
            if section == "comfy":
                comfy = url.rstrip("/")
            else:
                ollama = url.rstrip("/")
    return comfy, ollama


def _remember_session(sid):
    if not sid or sid == "-":
        return
    rows = list(state.get("chat_sessions") or [])
    if any(s.get("id") == sid for s in rows):
        return
    rows.append({"id": sid, "title": sid, "messages": 0, "started": ""})
    state["chat_sessions"] = rows


def poke_activity():
    """Ask Ollama and ComfyUI what they are holding. Off the main thread, and not on every redraw."""
    if state.get("activity_probing"):
        return
    if time.time() - state.get("activity_at", 0) < 2:
        return
    state["activity_probing"] = True

    def work():
        comfy, ollama = _service_urls()
        info = {}
        try:
            with request.urlopen(comfy + "/queue", timeout=0.8) as resp:
                q = json.loads(resp.read().decode())
            info["comfy"] = "up"
            info["comfy_running"] = len(q.get("queue_running") or [])
            info["comfy_pending"] = len(q.get("queue_pending") or [])
        except Exception:
            info["comfy"] = "down"
        try:
            with request.urlopen(ollama + "/api/ps", timeout=0.8) as resp:
                ps = json.loads(resp.read().decode())
            info["ollama"] = [m.get("name") or m.get("model") or "" for m in ps.get("models") or [] if m]
        except Exception:
            info["ollama"] = None
        state["activity"] = info
        state["activity_at"] = time.time()
        state["activity_probing"] = False
        state["activity_changed"] = True

    threading.Thread(target=work, daemon=True).start()


def activity_lines():
    """What Cooker, the chat model, and ComfyUI are doing. Drawn at the top of the add-on."""
    lines = []
    model = ""
    try:
        model = bpy.context.window_manager.cooker_chat_model or ""
    except Exception:
        model = ""
    if state.get("chat_waiting") or state.get("chat_follow_busy"):
        lines.append("Ollama: replying" + (f" ({model})" if model else ""))
    else:
        loaded = (state.get("activity") or {}).get("ollama")
        if loaded is None and state.get("activity"):
            lines.append("Ollama: not reachable")
        elif loaded:
            lines.append("Ollama: " + ", ".join(n for n in loaded if n) + " in memory")
        elif state.get("activity"):
            lines.append("Ollama: idle")
        else:
            lines.append("Ollama: checking")
    jobs = [j for j in state.get("jobs") or [] if j.get("status") in ("queued", "running", "cancelling")]
    names = {"stills": "ComfyUI stills", "takes": "ComfyUI takes", "block": "Blender board", "song": "Song"}
    words = {"queued": "queued", "running": "running", "cancelling": "stopping"}
    for j in jobs:
        lines.append(f"{names.get(j.get('kind'), j.get('kind') or 'job')}: {j.get('target')} {words.get(j.get('status'), j.get('status'))}")
    gpu = any(j.get("kind") in ("stills", "takes", "song") for j in jobs)
    probe = state.get("activity") or {}
    if not gpu:
        if probe.get("comfy") == "down":
            lines.append("ComfyUI: not reachable")
        elif probe.get("comfy") == "up":
            running = probe.get("comfy_running") or 0
            pending = probe.get("comfy_pending") or 0
            if running or pending:
                lines.append(f"ComfyUI: {running} running, {pending} waiting")
            else:
                lines.append("ComfyUI: idle")
        elif not state.get("activity"):
            lines.append("ComfyUI: checking")
    if state.get("error"):
        lines.append("Cooker: " + state["error"].split("\n", 1)[0][:120])
    return lines or ["Cooker: idle"]


def follow_chat():
    """Keep the open thread on its session file, including lines written when a job finishes.

    The thread menu wins. A job reporting into another thread does not switch the one on screen.
    """
    root = project_root()
    if root is None:
        return False
    wm = bpy.context.window_manager
    live_path = root / ".media-cooker" / "chat" / "live.json"
    try:
        info = json.loads(live_path.read_text(encoding="utf-8")) if live_path.is_file() else {}
    except (OSError, json.JSONDecodeError):
        info = {}
    selected = getattr(wm, "cooker_chat_session", "") or ""
    if selected in ("", "-"):
        sid = info.get("session") or ""
        if sid:
            _remember_session(sid)
            state["chat_session_hold"] = True
            try:
                wm.cooker_chat_session = sid
            except Exception:
                pass
            finally:
                state["chat_session_hold"] = False
    else:
        sid = selected
    if "/" in sid or "\\" in sid or ".." in sid:
        return False
    if not sid or sid == "-":
        if state.get("chat_follow_busy"):
            state["chat_follow_busy"] = False
            return True
        return False
    f = root / ".media-cooker" / "chat" / f"{sid}.jsonl"
    try:
        mtime = f.stat().st_mtime_ns
        lines = f.read_text(encoding="utf-8").splitlines()
    except OSError:
        return False
    busy = info.get("session") == sid
    if (mtime == state.get("chat_mtime") and sid == state.get("chat_follow_sid")
            and busy == state.get("chat_follow_busy")):
        return False
    msgs = []
    for line in lines:
        if not line.strip():
            continue
        try:
            row = json.loads(line)
        except json.JSONDecodeError:
            return False
        if row.get("kind") != "message":
            continue
        msgs.append({"role": row["role"], "content": row.get("content") or "", "tool": row.get("tool"),
                      "source": row.get("source")})
    state["chat_transcript"] = msgs
    state["chat_mtime"] = mtime
    state["chat_follow_sid"] = sid
    state["chat_follow_busy"] = busy
    return True


def pump():
    changed = False
    while not _done.empty():
        on_done, doc, label, on_fail = _done.get()
        state["busy"] -= 1
        changed = True
        try:
            if doc.get("ok"):
                if on_done:
                    on_done(doc["result"])
            else:
                state["error"] = f"{label}: {doc.get('error')}"
                if on_fail:
                    on_fail(doc)
        except Exception as e:
            state["error"] = f"{label}: {e}"
    if follow_chat():
        changed = True
    poke_activity()
    if state.pop("activity_changed", False):
        changed = True
    root = project_root()
    if root is not None:
        ev = root / ".media-cooker" / "events.jsonl"
        size = ev.stat().st_size if ev.is_file() else 0
        if size != state["events_size"]:
            state["events_size"] = size
            refresh()
    if changed:
        redraw()
    return 0.5
