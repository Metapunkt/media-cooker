"""YuE2 (pytraveler/YuE2-ComfyUI) over ComfyUI's HTTP API: transcribe, plan, render, Edit Track, vocals.

The graphs are the ones Big Man's Trouble was made with. Every graph gets one YuE2Options node built from
project.yaml music.options, then the song's own options; downloads stay off unless the project allows them.
"""
import array
import hashlib
import json
import shutil
import subprocess
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from ..comfy import Comfy

NODES = ("YuE2Options", "YuE2PlanBatch", "YuE2SelectPlan", "YuE2RenderPlan", "YuE2EditTrack", "YuE2VocalsOnly",
         "YuE2Transcribe", "LoadAudio", "SaveAudio", "PreviewAny")
MIN_COMFY = (0, 36)  # YuE2 song_key() relies on ComfyUI 0.36+ AudioSaveHelper 16-bit FLAC round-trip
TIMEOUT = 3600


def options(project, song_options=None):
    music = project.config.get("music") or {}
    o = {"cot": "full", "max_seconds": 210.0, "keep_model_loaded": True}
    o.update(music.get("options") or {})
    o.update(song_options or {})
    if not music.get("allow_downloads"):
        o["download"] = "off"
    return o


def song_store(project):
    music = project.config.get("music") or {}
    if music.get("song_store"):
        return Path(music["song_store"]).expanduser()
    root = (project.config.get("comfy") or {}).get("root")
    return Path(root).expanduser() / "user" / "yue2_comfy" / "songs" if root else None


class YuE2:
    def __init__(self, project, song_options=None):
        self.project = project
        self.comfy = Comfy(project)
        self.opts = options(project, song_options)

    def _opt(self):
        return {"class_type": "YuE2Options", "inputs": dict(self.opts)}

    def _run(self, graph, label):
        print(f"COOKER QUEUED {label}", flush=True)
        try:
            return self.comfy.run(graph, timeout=TIMEOUT)["outputs"]
        except urllib.error.HTTPError as e:
            body = e.read().decode(errors="replace")[:1500]
            raise RuntimeError(f"ComfyUI refused the {label} graph ({e.code}): {body}\n"
                               "Run `cooker song doctor` to see which YuE2 node or model is missing.") from None
        except urllib.error.URLError as e:
            raise RuntimeError(f"ComfyUI is not reachable at {self.comfy.url} ({e.reason}). Start it, or check "
                               "comfy.url in project.yaml.") from None

    def _stage(self, path):
        path = Path(path)
        digest = hashlib.sha256(path.read_bytes()).hexdigest()[:10]
        return self.comfy.stage(path, f"cooker_{digest}_{path.name}")

    def _text(self, outputs, node):
        ui = outputs.get(node, {})
        for key in ("text", "string", "value"):
            if key in ui:
                v = ui[key]
                return v[0] if isinstance(v, list) else v
        raise RuntimeError(f"ComfyUI returned no text on node {node}: {list(ui)}")

    def _audio(self, outputs, node, dest):
        item = outputs[node]["audio"][0]
        q = urllib.parse.urlencode({"filename": item["filename"], "subfolder": item.get("subfolder", ""),
                                    "type": item.get("type", "output")})
        dest = Path(dest)
        dest.parent.mkdir(parents=True, exist_ok=True)
        with urllib.request.urlopen(f"{self.comfy.url}/view?{q}", timeout=300) as r:
            dest.write_bytes(r.read())
        return dest

    def _plan(self, style, lyrics, seed, count):
        return {"opt": self._opt(),
                "plans": {"class_type": "YuE2PlanBatch",
                          "inputs": {"style": style, "lyrics": lyrics, "seed": seed, "count": count,
                                     "options": ["opt", 0]}}}

    def transcribe(self, audio, seed=831001):
        g = {"opt": self._opt(),
             "load": {"class_type": "LoadAudio", "inputs": {"audio": self._stage(audio)}},
             "tr": {"class_type": "YuE2Transcribe",
                    "inputs": {"audio": ["load", 0], "mode": self.opts.get("cot", "full"),
                               "lyrics_auto_recognition": False, "model": "auto", "seed": seed,
                               "options": ["opt", 0], "listen": "a minute at a time"}},
             "show": {"class_type": "PreviewAny", "inputs": {"source": ["tr", 0]}}}
        return self._text(self._run(g, f"transcribe {Path(audio).name}"), "show")

    def plan(self, style, lyrics, seed, count=4):
        g = self._plan(style, lyrics, seed, count)
        g["show"] = {"class_type": "PreviewAny", "inputs": {"source": ["plans", 1]}}
        return self._text(self._run(g, "plan batch"), "show")

    def render(self, style, lyrics, seed, index, score_abc, dest, prefix):
        g = self._plan(style, lyrics, seed, max(4, index + 1))
        g.update({
            "sel": {"class_type": "YuE2SelectPlan", "inputs": {"plans": ["plans", 0], "index": index}},
            "ren": {"class_type": "YuE2RenderPlan",
                    "inputs": {"plan": ["sel", 0], "score_abc": score_abc, "options": ["opt", 0]}},
            "save": {"class_type": "SaveAudio", "inputs": {"audio": ["ren", 0], "filename_prefix": prefix}},
        })
        return self._audio(self._run(g, f"render {Path(dest).name}"), "save", dest)

    def edit(self, source, edits, dest, prefix):
        g = {"opt": self._opt(),
             "load": {"class_type": "LoadAudio", "inputs": {"audio": self._stage(source)}},
             "edit": {"class_type": "YuE2EditTrack",
                      "inputs": {"takes": 1, "audio": ["load", 0], "edits": json.dumps(edits),
                                 "options": ["opt", 0], "use_audio": True}},
             "save": {"class_type": "SaveAudio", "inputs": {"audio": ["edit", 0], "filename_prefix": prefix}}}
        return self._audio(self._run(g, f"edit track {Path(dest).name}"), "save", dest)

    def vocals(self, source, dest, prefix):
        g = {"opt": self._opt(),
             "load": {"class_type": "LoadAudio", "inputs": {"audio": self._stage(source)}},
             "voc": {"class_type": "YuE2VocalsOnly", "inputs": {"audio": ["load", 0], "options": ["opt", 0]}},
             "save": {"class_type": "SaveAudio", "inputs": {"audio": ["voc", 0], "filename_prefix": prefix}}}
        return self._audio(self._run(g, f"vocals of {Path(source).name}"), "save", dest)


# the pack's song store: what Edit Track needs to sing part of a take again

def song_key(path):
    """The key YuE2 files a take under: SHA-256 of its samples as 16-bit PCM, channel by channel
    (yue2_comfy/songs.py key()). Exact for the 16-bit FLACs SaveAudio writes."""
    probe = json.loads(subprocess.run(
        ["ffprobe", "-v", "error", "-select_streams", "a:0", "-show_entries", "stream=sample_rate,channels",
         "-of", "json", str(path)], capture_output=True, text=True, check=True).stdout)["streams"][0]
    rate, channels = int(probe["sample_rate"]), int(probe["channels"])
    raw = subprocess.run(["ffmpeg", "-v", "error", "-i", str(path), "-f", "s16le", "-acodec", "pcm_s16le", "-"],
                         capture_output=True, check=True).stdout
    pcm = array.array("h")
    pcm.frombytes(raw)
    length = len(pcm) // channels
    digest = hashlib.sha256(f"yue2 song pcm16 {rate} {channels} {length}\n".encode("ascii"))
    for c in range(channels):
        digest.update(pcm[c::channels].tobytes())
    return digest.hexdigest()


def stored_song(store, key):
    """The .song file for a key in the store, following an .alias; None if the store dropped it."""
    if store is None:
        return None
    song = store / f"{key}.song"
    if song.is_file():
        return song
    alias = store / f"{key}.alias"
    if alias.is_file():
        other = store / f"{alias.read_text(encoding="utf-8").strip()}.song"
        return other if other.is_file() else None
    return None


def keep_song(project, take):
    """Copy the take's .song beside it, so Edit Track can still work on it after the store rotates it out."""
    key = song_key(take)
    found = stored_song(song_store(project), key)
    if found:
        shutil.copy2(found, Path(take).with_suffix(".song"))
    return key, bool(found)


def restore_song(project, take):
    """Put a take's kept .song back into the store if the store no longer has it. Returns what happened."""
    store = song_store(project)
    kept = Path(take).with_suffix(".song")
    key = song_key(take)
    if stored_song(store, key):
        return "in the store"
    if kept.is_file() and store is not None and store.is_dir():
        shutil.copy2(kept, store / f"{key}.song")
        return "restored from the take folder"
    return "missing: Edit Track will not find this take"


# read-only checks

def doctor(project):
    """What a song needs, checked against the running ComfyUI. Installs and downloads nothing."""
    comfy = Comfy(project)
    rows = []

    def row(name, ok, detail):
        rows.append({"check": name, "ok": bool(ok), "detail": detail})

    try:
        stats = comfy.get("/system_stats")
    except OSError as e:
        row("ComfyUI", False, f"not reachable at {comfy.url} ({e}); start it or set comfy.url")
        return rows
    version = (stats.get("system") or {}).get("comfyui_version", "?")
    nums = tuple(int(x) for x in version.split(".")[:2] if x.isdigit())
    row("ComfyUI version", len(nums) == 2 and nums >= MIN_COMFY,
        f"{version} (YuE2 needs {'.'.join(map(str, MIN_COMFY))} or later; update ComfyUI yourself if older)")
    dev = (stats.get("devices") or [{}])[0]
    vram = dev.get("vram_total", 0) / 2 ** 30
    row("GPU", True, f"{dev.get('name', '?')}, {vram:.0f} GB" + (
        "; under 20 GB, set music.options low_vram: true and offload: on" if 0 < vram < 20 else ""))
    try:
        info = comfy.get("/object_info")
    except OSError as e:
        row("nodes", False, f"/object_info failed ({e})")
        return rows
    missing = [n for n in NODES if n not in info]
    row("YuE2 nodes", not missing, "all present" if not missing else
        "missing " + ", ".join(missing) + ": install pytraveler/YuE2-ComfyUI and its requirements "
        "(tiktoken) into ComfyUI yourself, then restart ComfyUI")
    if "YuE2Options" in info:
        req = info["YuE2Options"]["input"]
        choices = (req.get("optional", {}).get("checkpoint") or [[]])[0]
        want = options(project).get("checkpoint", "auto")
        local = [c for c in choices if c != "auto"]
        found = bool(local) if want == "auto" else want in choices
        row("YuE2 checkpoint", found, f"{want}: " + ("" if found else "not found; ")
            + f"on disk: {', '.join(local) or 'none (put the weights in ComfyUI/models yourself)'}")
    o = options(project)
    row("downloads", o.get("download") == "off", f"download: {o.get('download')} (Cooker keeps it off unless "
        "music.allow_downloads is true)")
    store = song_store(project)
    row("song store", store is not None and store.is_dir(), str(store))
    for tool in ("ffmpeg", "ffprobe"):
        row(tool, shutil.which(tool), shutil.which(tool) or "not on PATH")
    return rows
