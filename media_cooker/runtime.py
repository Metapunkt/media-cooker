"""Coordination between the director and agents, in <project>/.media-cooker/ (not versioned): autopilot, claims and events.

Actors are "director" (or "director (studio)") and agents ("agent", "agent:cursor", ...). The director can always act.
An agent can change a shot only while autopilot is on and the director has not claimed it.
"""
import contextlib
import datetime
import json
import os
import sys

from . import compat


class ClaimError(Exception):
    """Refused because of a claim or because autopilot is off."""


def now():
    return datetime.datetime.now().astimezone().isoformat(timespec="seconds")


def is_director(actor):
    return str(actor or "").startswith("director")


def is_direct_director(actor):
    """True only for the director acting directly (not 'director (via agent:...)')."""
    s = str(actor or "")
    return s.startswith("director") and "(via " not in s


def actor_default():
    """Explicit COOKER_ACTOR wins; interactive terminals default to director; non-interactive shells default to agent:cli."""
    env = os.environ.get("COOKER_ACTOR")
    if env:
        return env
    return "director" if sys.stdin.isatty() else "agent:cli"


def is_agent_shell_env() -> bool:
    """True when CLI runs inside an agent subprocess (COOKER_ACTOR=agent:* or non-TTY IDE agent environment)."""
    if os.environ.get("COOKER_DIRECTOR_OVERRIDE"):
        return False
    actor_env = os.environ.get("COOKER_ACTOR", "").strip().lower()
    if actor_env.startswith("director"):
        return False
    if actor_env.startswith("agent"):
        return True
    if any(os.environ.get(k) for k in ("CURSOR_AGENT", "CLAUDECODE", "CODEX_SANDBOX")):
        return not sys.stdin.isatty()
    return False


class Runtime:
    def __init__(self, project):
        self.project = project
        self.dir = project.root / ".media-cooker"
        self.jobs_dir = self.dir / "jobs"
        self.jobs_dir.mkdir(parents=True, exist_ok=True)

    @contextlib.contextmanager
    def lock(self):
        with open(self.dir / "lock", "w", encoding="utf-8", newline="\n") as f:
            compat.lock(f)
            try:
                yield
            finally:
                compat.unlock(f)

    def read(self, name, default):
        try:
            return json.loads((self.dir / name).read_text(encoding="utf-8"))
        except (FileNotFoundError, json.JSONDecodeError):
            return default

    def write(self, name, data):
        path = self.dir / name
        tmp = path.with_name(path.name + f".{os.getpid()}.tmp")
        tmp.write_text(json.dumps(data, indent=1, ensure_ascii=False) + "\n", encoding="utf-8", newline="\n")
        compat.replace(tmp, path)

    # events

    def emit(self, kind, by, /, **data):
        path = self.dir / "events.jsonl"
        with self.lock():
            if path.is_file():
                with open(path, encoding="utf-8") as f:
                    seq = sum(1 for _ in f) + 1
            else:
                seq = 1
            event = {**data, "seq": seq, "time": now(), "kind": kind, "by": by}
            with open(path, "a", encoding="utf-8", newline="\n") as f:
                f.write(json.dumps(event, ensure_ascii=False) + "\n")
        return event

    def events(self, since=0):
        path = self.dir / "events.jsonl"
        if not path.is_file():
            return []
        return [e for e in map(json.loads, path.read_text(encoding="utf-8").splitlines()) if e["seq"] > since]

    # autopilot

    def autopilot(self):
        return self.read("state.json", {}).get("autopilot", True)

    def set_autopilot(self, on, by):
        if not is_director(by):
            raise ClaimError("only the director turns autopilot on or off")
        with self.lock():
            state = self.read("state.json", {})
            state["autopilot"] = bool(on)
            self.write("state.json", state)
        self.emit("autopilot", by, on=bool(on))
        return bool(on)

    # auto-reroll (allow steering agent up to 2 autonomous re-rolls on review holds; director-only toggle)

    def auto_reroll(self):
        return bool(self.read("state.json", {}).get("auto_reroll", True))

    def set_auto_reroll(self, on, by):
        if not is_director(by):
            raise ClaimError("only the director turns auto-reroll on or off")
        with self.lock():
            state = self.read("state.json", {})
            state["auto_reroll"] = bool(on)
            self.write("state.json", state)
        self.emit("auto_reroll", by, on=bool(on))
        return bool(on)

    # reviewer (independent objective checks; default on — director may toggle off)

    def reviewer(self):
        return bool(self.read("state.json", {}).get("reviewer", True))

    def set_reviewer(self, on, by):
        if not is_director(by):
            raise ClaimError("only the director turns the reviewer on or off")
        with self.lock():
            state = self.read("state.json", {})
            state["reviewer"] = bool(on)
            self.write("state.json", state)
        self.emit("reviewer", by, on=bool(on))
        return bool(on)

    def reviewer_config(self):
        cfg = self.read("state.json", {}).get("reviewer_config")
        return dict(cfg) if isinstance(cfg, dict) else {}

    def set_reviewer_config(self, updates, by, *, reset=False):
        """Both the director and agents (while autopilot is on) may select the vision provider/model."""
        self.check(by, "configure reviewer")
        allowed = {"provider", "model", "url", "api_key_env", "think", "timeout",
                   "agent_vision", "agent_model", "api", "local"}
        with self.lock():
            state = self.read("state.json", {})
            cur = {} if reset else dict(state.get("reviewer_config") or {})
            for k, v in (updates or {}).items():
                if k not in allowed:
                    raise ValueError(f"unknown reviewer config key {k!r}")
                if k in ("api", "local") and isinstance(v, dict):
                    merged = dict(cur.get(k) or {})
                    for sk, sv in v.items():
                        if sv is None or sv == "":
                            merged.pop(sk, None)
                        else:
                            merged[sk] = sv
                    if merged:
                        cur[k] = merged
                    else:
                        cur.pop(k, None)
                elif v is None or v == "":
                    cur.pop(k, None)
                else:
                    cur[k] = v
            if cur:
                state["reviewer_config"] = cur
            else:
                state.pop("reviewer_config", None)
            self.write("state.json", state)
        self.emit("reviewer_config", by, reset=bool(reset), config=cur)
        return cur

    def edit_sessions(self):
        """Studio heartbeats under .media-cooker/sessions/ (if any). Non-empty means the director may have edit.blend open."""
        folder = self.dir / "sessions"
        if not folder.is_dir():
            return []
        return sorted(p.name for p in folder.iterdir() if p.is_file())

    # claims

    def claims(self):
        return self.read("claims.json", {})

    def claim(self, shot, by, note=None):
        with self.lock():
            claims = self.claims()
            held = claims.get(shot)
            if held and held["by"] != by and not is_director(by):
                raise ClaimError(f"{shot} is claimed by {held['by']}")
            if not is_director(by) and not self.autopilot():
                raise ClaimError("autopilot is off: agents may read and propose, not claim shots")
            entry = {"by": by, "since": now()}
            if note:
                entry["note"] = str(note)
            elif held and held.get("note") and held["by"] == by:
                entry["note"] = held["note"]
            claims[shot] = entry
            self.write("claims.json", claims)
        self.emit("claim", by, shot=shot, note=note)
        return claims[shot]

    def release(self, shot, by):
        with self.lock():
            claims = self.claims()
            held = claims.get(shot)
            if held is None:
                return None
            if held["by"] != by and not is_director(by):
                raise ClaimError(f"{shot} is claimed by {held['by']}; only they or the director can release it")
            del claims[shot]
            self.write("claims.json", claims)
        self.emit("release", by, shot=shot)
        return held

    def check(self, by, action, shot=None):
        """Raise ClaimError if this actor may not do this action (to this shot) now."""
        if is_director(by):
            return
        if not self.autopilot():
            raise ClaimError(f"autopilot is off: agents may read and propose, not {action}")
        held = self.claims().get(shot) if shot else None
        if held and held["by"] != by:
            raise ClaimError(f"{shot} is claimed by {held['by']}: {action} refused")
