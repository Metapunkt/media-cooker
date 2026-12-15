"""Songs: made with YuE2 in rounds of at most four takes, each round stopped for the director's verdict.

    songs/<id>/song.yaml                 brief, style tags, lyrics file, seed, references, YuE2 options
    songs/<id>/lyrics.txt
    songs/<id>/rounds/r01/round.yaml     the one change this round makes, in words
    songs/<id>/rounds/r01/scores/        the planned ABC scores (render always reads one of these)
    songs/<id>/rounds/r01/take_A.flac    a take, with take_A.json (how it was made) and take_A.song (YuE2's song)
    songs/<id>/final/                    the picked take, its stems, score, lineage and verdicts
    songs/<id>/session/                  the picked take's stems laid out for a DAW
    songs/<id>/barmap.json               bar and section times, for cutting picture to the song

Checkpoints, recorded in decisions.log like the film's:
    M1 brief    song:<id>        song.yaml and the lyrics; a change to either needs approval again
    M2 go       song:<id>/rNN    round.yaml and every score or source take the round will use
    M3 verdict  song:<id>/rNN    one per take, the director's words; approved = close, rejected = not close
    M4 final    song:<id>        the take (or its same-take polish) the director picks

One generation is one song: nothing here mixes audio from two takes. A fix is an Edit Track retake of named bars
of one take; polish (lift) uses stems separated from that same take.
"""
import datetime
import json
import re
import shutil
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path

import yaml

from . import decisions, score as scores
from .gates import GateError, State

MAX_TAKES = 4
TAKE = re.compile(r"^[A-Za-z0-9]{1,12}$")
TAGS = ("Verse", "Chorus", "Bridge", "Intro", "Outro")
MAKES = ("render", "retake", "words")

# action -> (runs as a job, {option: type}); the CLI, the job queue and the MCP tool are built from this
ACTIONS = {
    "new": (False, {"title": str}),
    "check": (False, {}),
    "doctor": (False, {}),
    "transcribe": (True, {}),
    "plan": (True, {"count": int}),
    "round": (False, {"change": str}),
    "tempo": (False, {"score": str, "bpm": float}),
    "render": (True, {"take": str, "score": str}),
    "retake": (True, {"take": str, "source": str, "bars": list, "seed": int}),
    "words": (True, {"take": str, "source": str, "line": list, "seed": int}),
    "stems": (True, {"file": str}),
    "lift": (False, {"file": str, "db": float, "presence": float}),
    "archive": (True, {}),
    "barmap": (False, {"offset": float}),
    "session": (True, {"daw": str, "render": bool}),
}
READ_ONLY = ("check", "doctor")


def now():
    return datetime.datetime.now().astimezone().isoformat(timespec="seconds")


@dataclass
class Song:
    id: str
    folder: Path
    data: dict

    @property
    def scope(self):
        return f"song:{self.id}"

    @property
    def lyrics_path(self):
        return self.folder / (self.data.get("lyrics") or "lyrics.txt")

    def lyrics(self):
        return self.lyrics_path.read_text(encoding="utf-8").strip() if self.lyrics_path.is_file() else ""

    def rounds(self):
        d = self.folder / "rounds"
        return sorted(int(r.name[1:]) for r in d.glob("r[0-9][0-9]") if (r / "round.yaml").is_file()) \
            if d.is_dir() else []

    def round_dir(self, n):
        return self.folder / "rounds" / f"r{n:02d}"

    def round_scope(self, n):
        return f"song:{self.id}/r{n:02d}"


def songs_dir(p):
    return p.root / "songs"


def load(p):
    d = songs_dir(p)
    if not d.is_dir():
        return []
    return [Song(f.parent.name, f.parent, yaml.safe_load(f.read_text(encoding="utf-8")) or {}) for f in sorted(d.glob("*/song.yaml"))]


def get(p, sid):
    song = next((s for s in load(p) if s.id == sid), None)
    if song is None:
        raise LookupError(f"no song {sid} (songs/{sid}/song.yaml)")
    return song


# takes

def takes(p, song, n):
    out = []
    for side in sorted(song.round_dir(n).glob("take_*.json")):
        info = json.loads(side.read_text(encoding="utf-8"))
        if info.get("op") in MAKES:
            out.append(info | {"file": p.rel(side.with_suffix(".flac"))})
    return out


def sidecar(p, rel):
    side = (p.root / rel).with_suffix(".json")
    return json.loads(side.read_text(encoding="utf-8")) if side.is_file() else None


def lineage(p, rel):
    """[(file, how it was made)], newest first, back to the render it all came from."""
    chain = []
    while rel:
        info = sidecar(p, rel)
        if info is None:
            break
        chain.append((rel, info))
        rel = info.get("source")
    return chain


def _own(p, song, rel):
    """A project-relative path to an existing take file inside this song."""
    rel = p.rel(rel)
    path = p.root / rel
    if not path.is_file() or song.folder.resolve() not in path.resolve().parents:
        raise LookupError(f"{rel} is not a file of song {song.id}")
    return rel


# gates

def state(p, checkpoint, scope, records, file=None):
    for rec in reversed(records):
        if rec["checkpoint"] != checkpoint or rec["scope"] != scope or rec["verdict"] == "note":
            continue
        if file is not None and file not in rec.get("files", {}):
            continue
        if rec["verdict"] == "approved":
            changed = decisions.changed_files(p, rec)
            if changed:
                return State(checkpoint, "changed", rec, "changed since approval: " + ", ".join(changed))
        return State(checkpoint, rec["verdict"], rec)
    return State(checkpoint, "pending")


def brief(p, song, records):
    return state(p, "M1", song.scope, records)


def go(p, song, n, records):
    s = state(p, "M2", song.round_scope(n), records)
    m1 = brief(p, song, records)
    if s.status == "approved" and m1.status != "approved":
        return State("M2", "blocked", s.record, "waits for M1")
    if s.status == "approved" and s.record["_line"] < m1.record["_line"]:
        return State("M2", "stale", s.record, "approved before the current brief (M1); needs go again")
    return s


def final(p, song, records):
    return state(p, "M4", song.scope, records)


def final_file(p, song, records):
    s = final(p, song, records)
    if s.status != "approved":
        raise GateError(f"M4 final for {song.id}: {s.status}{' (' + s.detail + ')' if s.detail else ''}; "
                        "the director picks the take first")
    return next(f for f in s.record["files"] if f.endswith(".flac"))


def need_brief(p, song, records):
    s = brief(p, song, records)
    if s.status != "approved":
        raise GateError(f"blocked:\n  M1 brief for {song.id}: {s.status}{' (' + s.detail + ')' if s.detail else ''}")


def need_go(p, song, n, records, inputs=()):
    need_brief(p, song, records)
    s = go(p, song, n, records)
    if s.status != "approved":
        raise GateError(f"blocked:\n  M2 go for {song.round_scope(n)}: {s.status}"
                        f"{' (' + s.detail + ')' if s.detail else ''}")
    missing = [f for f in inputs if f not in s.record.get("files", {})]
    if missing:
        raise GateError(f"blocked:\n  M2 go for {song.round_scope(n)} does not list " + ", ".join(missing)
                        + "; the director approves every score and source a round uses")


def need_room(p, song, n, name):
    made = takes(p, song, n)
    if any(t["take"] == name for t in made):
        raise ValueError(f"take {name} already exists in round {n}; takes are never overwritten, pick a new name")
    if len(made) >= MAX_TAKES:
        raise GateError(f"blocked:\n  round {n} has {MAX_TAKES} takes. Stop and hand them to the director for M3 "
                        "verdicts.")
    if not TAKE.match(name):
        raise ValueError("a take name is letters and digits, up to 12 (A, B, C4c)")


def verdicts(p, song, n, records):
    return {t["file"]: state(p, "M3", song.round_scope(n), records, t["file"]) for t in takes(p, song, n)}


def close(p, song, rel, records):
    """Was this take called close by the director (M3 approved)?"""
    info = sidecar(p, rel)
    if info is None:
        return False
    return state(p, "M3", song.round_scope(info["round"]), records, rel).status == "approved"


# checks on the brief (advice for the director; they never decide)

def syllables(word):
    w = re.sub(r"[^a-z]", "", word.lower())
    if not w:
        return 0
    n = len(re.findall(r"[aeiouy]+", w))
    if w.endswith("e") and not w.endswith(("le", "ee")) and n > 1:
        n -= 1
    if w.endswith("ed") and not w.endswith(("ted", "ded")) and n > 1:
        n -= 1
    return max(1, n)


def check(p, song):
    warn, lines = [], []
    style = " ".join(str(song.data.get("style") or "").split())
    words = len(style.split())
    if not style:
        warn.append("style is empty: short tags in the order genre, instruments, vocal, language, BPM")
    else:
        if words > 35:
            warn.append(f"style is {words} words; about 25 short tags works, an essay gets averaged")
        if re.search(r"[.;!?]\s", style + " "):
            warn.append("style has sentences; use comma-separated tags")
        if re.search(r"\b(key of|[A-G][#b]?\s*(major|minor|maj|min)\b)", style, re.I):
            warn.append("style names a key; YuE2 ignores it, use options.transpose")
        if not re.search(r"\b\d{2,3}\s*BPM\b", style, re.I):
            warn.append("style has no tempo; end it with the BPM, e.g. 96 BPM")
        if re.search(r"afro-?pop", style, re.I):
            warn.append("'Afropop' pulls everything toward Afrobeats; name the genres you want instead")
    text = song.lyrics()
    if not text:
        warn.append(f"no lyrics in {p.rel(song.lyrics_path) if song.lyrics_path.exists() else song.lyrics_path.name}")
    prev, section = None, None
    for raw in text.splitlines():
        line = raw.strip()
        tag = re.fullmatch(r"\[([^\]]+)\]", line)
        if tag:
            name = tag.group(1).strip()
            if name not in TAGS:
                warn.append(f"[{name}] is not a structure tag YuE2 reads ({', '.join(TAGS)}); delivery goes "
                            "in the score, not the tag")
            if name == prev and name == "Verse":
                warn.append("two [Verse] sections in a row are merged into one score section")
            prev, section = name, name
            continue
        if not line:
            continue
        if re.fullmatch(r"\(.*\)", line):
            warn.append(f"'{line}' is a delivery note; YuE2 sings it or ignores it")
        lines.append({"section": section, "line": line,
                      "syllables": sum(syllables(w) for w in re.findall(r"[A-Za-z']+", line))})
    for ref in song.data.get("references") or []:
        if not (song.folder / ref.get("file", "")).is_file():
            warn.append(f"reference {ref.get('file')} is not in songs/{song.id}/")
    return {"song": song.id, "style_words": words, "warnings": warn, "lines": lines}


# status

def song_status(p, song, records):
    m1 = brief(p, song, records)
    rounds = []
    for n in song.rounds():
        info = yaml.safe_load((song.round_dir(n) / "round.yaml").read_text(encoding="utf-8")) or {}
        vs = verdicts(p, song, n, records)
        rounds.append({"round": n, "change": info.get("change", ""), "go": go(p, song, n, records).status,
                       "file": p.rel(song.round_dir(n) / "round.yaml"), "scope": song.round_scope(n),
                       "scores": [p.rel(f) for f in sorted((song.round_dir(n) / "scores").glob("*.abc"))],
                       "takes": [{"take": t["take"], "file": t["file"], "op": t["op"], "verdict": vs[t["file"]].status,
                                  "words": (vs[t["file"]].record or {}).get("note")} for t in takes(p, song, n)]})
    m4 = final(p, song, records)
    manifest = song.folder / "final" / "manifest.json"
    archived = manifest.is_file() and m4.status == "approved" and \
        json.loads(manifest.read_text(encoding="utf-8")).get("final") in m4.record.get("files", {})
    brief_files = [p.rel(song.folder / "song.yaml")] + ([p.rel(song.lyrics_path)] if song.lyrics_path.is_file() else [])
    out = {"id": song.id, "title": song.data.get("title", song.id), "brief": m1.status, "brief_files": brief_files,
           "rounds": rounds,
           "final": m4.status, "final_file": next(iter(m4.record["files"]), None) if m4.record else None,
           "archived": archived, "barmap": (song.folder / "barmap.json").is_file(),
           "session": any((song.folder / "session").glob("*.blend")) or any((song.folder / "session").glob("*.mmp"))}
    out["next"] = _next(song, out)
    return out


def _act(song, checkpoint, action, why, job=None):
    return {"song": song.id, "checkpoint": checkpoint, "job": job, "action": action, "why": why,
            "shot": None, "unit": None}


def _strikes(rounds):
    done = [r for r in rounds if r["takes"] and all(t["verdict"] != "pending" for t in r["takes"])]
    last = done[-2:]
    return len(last) == 2 and not any(t["verdict"] == "approved" for r in last for t in r["takes"])


def _next(song, s):
    sid = song.id
    if s["brief"] != "approved":
        return _act(song, "M1", f"run `song check {sid}`, show the director the style, lyrics and warnings, and ask "
                    f"them to approve M1 for song:{sid} with songs/{sid}/song.yaml and the lyrics file",
                    f"M1 brief is {s['brief']}")
    if s["final"] == "approved":
        if not s["archived"]:
            return _act(song, "M4", f"submit `song archive {sid}`", "the final take is not archived yet", "song")
        if not s["barmap"]:
            return _act(song, "M4", f"run `song barmap {sid}`", "no bar map yet")
        if not s["session"]:
            return _act(song, "M4", f"submit `song session {sid}` (the stems in the DAW), if the director wants to "
                        "mix or cut picture to it", "no session yet", "song")
        return _act(song, "M4", "delivered: final/, barmap.json and the session are in the song folder", "M4 approved")
    r = s["rounds"][-1] if s["rounds"] else None
    if r is None:
        return _act(song, "M2", f"open the first round with `song round {sid} --change \"first round\"`", "no round")
    tag = f"song:{sid}/r{r['round']:02d}"
    if r["go"] != "approved":
        if r["round"] == 1 and not r["scores"]:
            return _act(song, "M2", f"submit `song plan {sid}` (scores only, no audio)", "round 1 has no scores",
                        "song")
        return _act(song, "M2", f"show the director round {r['round']}'s change and the scores it will render, and "
                    f"ask: go? Approve M2 for {tag} with its round.yaml and every score or source take it uses",
                    f"M2 go is {r['go']}")
    pending = [t for t in r["takes"] if t["verdict"] == "pending"]
    if r["takes"] and not pending and _strikes(s["rounds"]):
        return _act(song, "M3", "stop generating: two rounds in a row had no take the director called close. "
                    "Write a diagnosis (what changed, what the verdicts said) and ask the director",
                    "two strikes")
    if len(r["takes"]) < MAX_TAKES and not pending:
        return _act(song, "M2", f"submit up to {MAX_TAKES - len(r['takes'])} more takes for round {r['round']} "
                    "(render, retake or words), one documented change each", "round approved, room for takes", "song")
    if pending:
        return _act(song, "M3", f"stop. Hand the director {', '.join(t['file'] for t in pending)} and record their "
                    f"words per take as M3 for {tag} (approved = close, rejected = not close)",
                    f"{len(pending)} takes wait for a verdict")
    return _act(song, "M4", "ask the director to pick a final take (M4), or open a new round with one change taken "
                f"from their verdict: `song round {sid} --change \"...\"`", "every take has a verdict")


def status(p, records=None):
    records = decisions.read(p) if records is None else records
    return [song_status(p, s, records) for s in load(p)]


def next_action(songs):
    """The first song's next action that is not delivered, or None."""
    for s in songs:
        if not s["next"]["action"].startswith("delivered"):
            return s["next"]
    return None


# actions

def _write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="\n")
    return path


def new(p, sid, by, title=None):
    if not re.fullmatch(r"[a-z0-9][a-z0-9_-]*", sid or ""):
        raise ValueError("a song id is lower-case letters, digits, - and _ (big_mans_trouble)")
    folder = songs_dir(p) / sid
    if (folder / "song.yaml").exists():
        raise ValueError(f"songs/{sid} already exists")
    _write(folder / "song.yaml", f"""title: {json.dumps(title or sid)}
brief: ""            # the ask, in the director's words
style: ""            # short tags: genre, instruments, vocal, language, BPM (about 25 words, no key, no sentences)
lyrics: lyrics.txt   # [Verse] [Chorus] [Bridge] [Intro] [Outro] only
seed: 1
references: []       # [{{file: refs/verse1.ogg, label: verse 1}}] for `song transcribe`
options: {{}}          # YuE2 options for this song (max_seconds, transpose, ...); project.yaml music.options first
""")
    _write(folder / "lyrics.txt", "[Verse]\n\n[Chorus]\n")
    _write(folder / "rounds" / "r01" / "round.yaml", yaml.safe_dump(
        {"change": "first round", "opened": now(), "by": by}, sort_keys=False))
    return {"song": sid, "folder": p.rel(folder), "made": [p.rel(folder / "song.yaml"), p.rel(folder / "lyrics.txt")]}


def open_round(p, song, by, change=None):
    if not (change or "").strip():
        raise ValueError("a round names its one change: --change \"why, and the single lever it moves\"")
    records = decisions.read(p)
    s = song_status(p, song, records)
    if s["rounds"]:
        r = s["rounds"][-1]
        if not r["takes"]:
            raise GateError(f"round {r['round']} has no takes yet; use it before opening another")
        pending = [t["take"] for t in r["takes"] if t["verdict"] == "pending"]
        if pending:
            raise GateError(f"blocked:\n  M3 verdicts missing for {', '.join(pending)} in round {r['round']}")
        if _strikes(s["rounds"]):
            raise GateError("blocked:\n  two rounds in a row had no take the director called close: stop and "
                            "diagnose instead of a third round")
    n = (song.rounds() or [0])[-1] + 1
    path = _write(song.round_dir(n) / "round.yaml", yaml.safe_dump(
        {"change": change.strip(), "opened": now(), "by": by}, sort_keys=False))
    return {"song": song.id, "round": n, "made": [p.rel(path)]}


def current(song):
    rounds = song.rounds()
    if not rounds:
        raise GateError(f"song {song.id} has no round; `song round {song.id} --change \"first round\"`")
    return rounds[-1]


def _engine(p, song):
    from .adapters.yue2 import YuE2
    return YuE2(p, song.data.get("options"))


def transcribe(p, song, by, dry=False):
    records = decisions.read(p)
    need_brief(p, song, records)
    refs = song.data.get("references") or []
    if not refs:
        raise ValueError("song.yaml lists no references to transcribe")
    if dry:
        return None
    made, yue = [], _engine(p, song)
    for ref in refs:
        abc = yue.transcribe(song.folder / ref["file"])
        out = _write(song.folder / "transcripts" / (re.sub(r"\W+", "_", ref.get("label") or Path(ref["file"]).stem)
                                                    + ".abc"), abc)
        if not re.search(r"[A-Ga-g]", abc.split("% ", 1)[-1]):
            print(f"COOKER NOTE {p.rel(out)} holds rests only: YuE2 hears no melody in unaccompanied voice; "
                  "use a reference with the band under it", flush=True)
        print(f"COOKER SONG transcript {p.rel(out)}", flush=True)
        made.append(p.rel(out))
    return {"song": song.id, "made": made}


def plan(p, song, by, count=None, dry=False):
    records = decisions.read(p)
    need_brief(p, song, records)
    n = current(song)
    folder = song.round_dir(n) / "scores"
    if any(folder.glob("*.abc")):
        raise ValueError(f"round {n} already has scores; plans are not reproducible, so a new plan is a new round")
    if go(p, song, n, records).status == "approved":
        raise GateError(f"round {n} already has its go; open a new round to plan again")
    if dry:
        return None
    text = _engine(p, song).plan(song.data.get("style", ""), song.lyrics(), int(song.data.get("seed", 1)),
                                 count or MAX_TAKES)
    _write(folder / "scores_raw.txt", text)
    made = []
    for i, abc in scores.split_plan(text).items():
        made.append(p.rel(_write(folder / f"score_{i}.abc", abc)))
        print(f"COOKER SONG score {made[-1]}", flush=True)
    return {"song": song.id, "round": n, "made": made}


def tempo(p, song, by, score=None, bpm=None):
    if not score or not bpm:
        raise ValueError("tempo needs --score <file> and --bpm <number>")
    rel = _own(p, song, score)
    n = current(song)
    if go(p, song, n, decisions.read(p)).status == "approved":
        raise GateError(f"round {n} already has its go; a tempo change is a new round")
    abc = (p.root / rel).read_text(encoding="utf-8")
    old = scores.meter(abc)[2]
    out = song.round_dir(n) / "scores" / f"{Path(rel).stem}_q{bpm:g}.abc"
    _write(out, scores.set_tempo(abc, bpm))
    change = (bpm - old) / old * 100
    note = (f"tempo {old:g} -> {bpm:g} BPM ({change:+.0f}%)."
            + (" On Big Man's Trouble +8% stayed natural and +15% sounded uncanny." if abs(change) > 10 else ""))
    return {"song": song.id, "round": n, "made": [p.rel(out)], "note": note}


def _store_song(p, take):
    from .adapters.yue2 import keep_song
    try:
        key, kept = keep_song(p, take)
    except (OSError, subprocess.CalledProcessError) as e:
        return None, f"song key not read ({e})"
    return key, None if kept else "YuE2's song store has no entry for this take; Edit Track may not find it"


def _made(p, song, n, name, dest, info):
    key, warn = _store_song(p, dest)
    info = {"take": name, "round": n, **info, "song_key": key, "made": now()}
    dest.with_suffix(".json").write_text(json.dumps(info, indent=1, ensure_ascii=False) + "\n", encoding="utf-8", newline="\n")
    print(f"COOKER SONG take {p.rel(dest)}", flush=True)
    if warn:
        print(f"COOKER NOTE {warn}", flush=True)
    full = len(takes(p, song, n)) >= MAX_TAKES
    if full:
        print("COOKER NOTE the round is full: stop and hand the takes to the director", flush=True)
    return {"song": song.id, "round": n, "take": name, "made": [p.rel(dest)], "round_full": full}


def render(p, song, by, take=None, score=None, dry=False):
    if not take or not score:
        raise ValueError("render needs --take <name> and --score <planned or edited score>; a render always reads "
                         "a saved score, because re-planning gives different scores")
    records = decisions.read(p)
    need_brief(p, song, records)
    rel = _own(p, song, score)
    n = current(song)
    need_go(p, song, n, records, [rel])
    need_room(p, song, n, take)
    if dry:
        return None
    m = re.match(r"score_(\d+)", Path(rel).name)
    index = int(m.group(1)) if m else 0
    dest = song.round_dir(n) / f"take_{take}.flac"
    _engine(p, song).render(song.data.get("style", ""), song.lyrics(), int(song.data.get("seed", 1)), index,
                            (p.root / rel).read_text(encoding="utf-8"), dest, f"cooker/{song.id}/r{n:02d}_take{take}")
    return _made(p, song, n, take, dest, {"op": "render", "score": rel, "index": index,
                                          "seed": int(song.data.get("seed", 1)), "by": by})


def _edit(p, song, by, op, take, source, edits, dry):
    records = decisions.read(p)
    need_brief(p, song, records)
    src = _own(p, song, source)
    if not close(p, song, src, records):
        raise GateError(f"blocked:\n  {src} has no M3 verdict calling it close; fix only takes the director liked")
    n = current(song)
    need_go(p, song, n, records, [src])
    need_room(p, song, n, take)
    if dry:
        return None
    from .adapters.yue2 import restore_song
    print(f"COOKER NOTE source song: {restore_song(p, p.root / src)}", flush=True)
    dest = song.round_dir(n) / f"take_{take}.flac"
    _engine(p, song).edit(p.root / src, edits, dest, f"cooker/{song.id}/r{n:02d}_take{take}")
    return _made(p, song, n, take, dest, {"op": op, "source": src, "edits": edits, "by": by})


def _bars(text):
    m = re.fullmatch(r"(\d+)-(\d+)", text.strip())
    if not m or int(m.group(1)) >= int(m.group(2)):
        raise ValueError(f"bars are lo-hi from 0, end excluded (12-16), not {text!r}")
    return [int(m.group(1)), int(m.group(2))]


def retake(p, song, by, take=None, source=None, bars=None, seed=None, dry=False):
    if not (take and source and bars):
        raise ValueError("retake needs --take, --source <take file> and --bars lo-hi (repeat for more)")
    seed = 7001 if seed is None else seed
    edits = [{"op": "retake", "bars": _bars(b), "seed": seed + i, "takes": 1, "take": 0} for i, b in enumerate(bars)]
    return _edit(p, song, by, "retake", take, source, edits, dry)


def words(p, song, by, take=None, source=None, line=None, seed=None, dry=False):
    if not (take and source and line):
        raise ValueError("words needs --take, --source and --line 'N|lo-hi|new words' (N = lyric line from 0)")
    seed = 9001 if seed is None else seed
    edits = []
    for i, spec in enumerate(line):
        num, bars, text = spec.split("|", 2)
        edits.append({"op": "words", "lines": [int(num), int(num) + 1], "text": text, "bars": _bars(bars),
                      "seed": seed + i, "takes": 1, "take": 0})
    return _edit(p, song, by, "words", take, source, edits, dry)


def _vocals_path(p, rel):
    path = p.root / rel
    return path.with_name(path.stem + "_vocals.flac")


def stems(p, song, by, file=None, dry=False):
    if not file:
        raise ValueError("stems needs --file <take>")
    rel = _own(p, song, file)
    dest = _vocals_path(p, rel)
    if dry or dest.is_file():
        return None if dry else {"song": song.id, "made": [p.rel(dest)], "note": "already separated"}
    _engine(p, song).vocals(p.root / rel, dest, f"cooker/{song.id}/stems")
    print(f"COOKER SONG stem {p.rel(dest)}", flush=True)
    return {"song": song.id, "made": [p.rel(dest)]}


def _peak_db(path):
    err = subprocess.run(["ffmpeg", "-hide_banner", "-i", str(path), "-af", "astats=measure_perchannel=none",
                          "-f", "null", "-"], capture_output=True, text=True).stderr
    return float(re.findall(r"Peak level dB: (-?[\d.]+|-inf)", err)[-1].replace("-inf", "-200"))


def lift(p, song, by, file=None, db=None, presence=None):
    """Raise the voice of the picked take with its own vocal stem; no limiter, the whole file trimmed to -1 dBFS."""
    db = 3.0 if db is None else db
    presence = 2.0 if presence is None else presence
    records = decisions.read(p)
    picked = final_file(p, song, records)
    allowed = {picked} | {info.get("source") for _, info in lineage(p, picked)[:1] if info.get("op") == "lift"}
    rel = _own(p, song, file or picked)
    if rel not in allowed:
        raise GateError(f"blocked:\n  lift works on the picked take ({picked}) only")
    voc = _vocals_path(p, rel)
    if not voc.is_file():
        raise GateError(f"blocked:\n  no {voc.name}: submit `song stems {song.id} --file {rel}` first (same take only)")
    src = p.root / rel
    dest = src.with_name(f"{src.stem}_lift{db:g}dB.flac")
    gain = 10 ** (db / 20) - 1
    graph = (f"[1:a]equalizer=f=3000:t=q:w=1:g={presence},volume={gain:.4f}[v];"
             f"[0:a][v]amix=inputs=2:normalize=0[o]")
    with tempfile.TemporaryDirectory() as td:
        mix = Path(td) / "mix.wav"
        subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", str(src), "-i", str(voc), "-filter_complex",
                        graph, "-map", "[o]", "-c:a", "pcm_f32le", "-ar", "48000", str(mix)], check=True)
        trim = min(0.0, -1.0 - _peak_db(mix))
        subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", str(mix), "-af", f"volume={trim:.2f}dB",
                        "-sample_fmt", "s32", str(dest)], check=True)
    dest.with_suffix(".json").write_text(json.dumps(
        {"op": "lift", "source": rel, "db": db, "presence_db": presence, "trim_db": round(trim, 2), "by": by,
         "made": now(), "round": sidecar(p, rel)["round"]}, indent=1) + "\n", encoding="utf-8", newline="\n")
    return {"song": song.id, "made": [p.rel(dest)],
            "note": f"voice +{db:g} dB from the take's own stem, whole file {trim:+.1f} dB to a -1 dBFS peak. "
                    "The director approves M4 again if this is the one."}


def _base_take(p, rel):
    """The generated take under a polish: a lift's source, else the file itself."""
    info = sidecar(p, rel) or {}
    return info["source"] if info.get("op") == "lift" else rel


def _score_of(p, rel):
    for f, info in lineage(p, rel):
        if info.get("op") == "render":
            return info["score"]
    return None


def archive(p, song, by, dry=False):
    records = decisions.read(p)
    picked = final_file(p, song, records)
    if dry:
        return None
    base = _base_take(p, picked)
    out = song.folder / "final"
    if out.exists():
        old = out.with_name(f"final_{datetime.datetime.now():%Y%m%d-%H%M%S}")
        out.rename(old)
        print(f"COOKER NOTE the earlier final/ is kept as {p.rel(old)}", flush=True)
    stems_dir = out / "stems"
    stems_dir.mkdir(parents=True)
    shutil.copy2(p.root / picked, out / Path(picked).name)
    voc = _vocals_path(p, base)
    if not voc.is_file():
        stems(p, song, by, file=base)
    shutil.copy2(voc, stems_dir / "vocals.flac")
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", str(p.root / base), "-i", str(voc), "-filter_complex",
                    "[1:a]volume=-1[n];[0:a][n]amix=inputs=2:normalize=0", "-sample_fmt", "s32",
                    str(stems_dir / "instrumental.flac")], check=True)
    demucs = (p.config.get("music") or {}).get("demucs_python")
    if demucs:
        with tempfile.TemporaryDirectory() as td:
            subprocess.run([str(Path(demucs).expanduser()), "-m", "demucs", "-n", "htdemucs", "--flac", "-o", td,
                            str(p.root / base)], check=True)
            for f in Path(td).glob(f"htdemucs/{Path(base).stem}/*.flac"):
                shutil.move(str(f), stems_dir / f"{f.stem}_demucs.flac")
    project = out / "project"
    project.mkdir()
    sc = _score_of(p, base)
    if sc:
        shutil.copy2(p.root / sc, project / "score.abc")
    shutil.copy2(song.folder / "song.yaml", project / "song.yaml")
    if song.lyrics_path.is_file():
        shutil.copy2(song.lyrics_path, project / song.lyrics_path.name)
    kept = (p.root / base).with_suffix(".song")
    if kept.is_file():
        shutil.copy2(kept, project / kept.name)
    chain = lineage(p, picked)
    manifest = {
        "song": song.id, "final": picked, "take": base, "score": sc,
        "yue2_song": kept.name if kept.is_file() else None,
        "restore_for_edit_track": "copy project/*.song into YuE2's song store (ComfyUI/user/yue2_comfy/songs), "
                                  "or let Cooker restore it before a retake",
        "lineage_newest_first": [{"file": f, **info} for f, info in chain],
        "verdicts": {f: (state(p, "M3", song.round_scope(info["round"]), records, f).record or {}).get("note")
                     for f, info in chain if info.get("op") in MAKES},
        "stems": sorted(f.name for f in stems_dir.iterdir()),
        "archived": now(), "by": by,
    }
    (out / "manifest.json").write_text(json.dumps(manifest, indent=1, ensure_ascii=False) + "\n", encoding="utf-8", newline="\n")
    print(f"COOKER SONG final {p.rel(out)}", flush=True)
    return {"song": song.id, "made": [p.rel(out / "manifest.json")], "stems": manifest["stems"]}


def _manifest(p, song):
    path = song.folder / "final" / "manifest.json"
    if not path.is_file():
        raise GateError(f"blocked:\n  {song.id} is not archived: submit `song archive {song.id}` first")
    m = json.loads(path.read_text(encoding="utf-8"))
    if m.get("final") != final_file(p, song, decisions.read(p)):
        raise GateError(f"blocked:\n  final/ holds {m.get('final')}, not the current M4 pick: archive again")
    return m


def _duration(path):
    return float(subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0",
                                 str(path)], capture_output=True, text=True, check=True).stdout.strip())


def _first_sound(path):
    err = subprocess.run(["ffmpeg", "-hide_banner", "-i", str(path), "-af", "silencedetect=n=-50dB:d=0.05", "-f",
                          "null", "-"], capture_output=True, text=True).stderr
    m = re.search(r"silence_start: (-?[\d.]+)\s.*?silence_end: ([\d.]+)", err, re.S)
    return float(m.group(2)) if m and float(m.group(1)) <= 0.01 else 0.0


def barmap(p, song, by, offset=None):
    m = _manifest(p, song)
    if not m.get("score"):
        raise ValueError("the final take has no saved score; the bar map needs one")
    audio = p.root / m["final"]
    offset = _first_sound(audio) if offset is None else offset
    data = {"song": m["final"], **scores.barmap((song.folder / "final" / "project" / "score.abc").read_text(encoding="utf-8"),
                                                _duration(audio), offset)}
    out = song.folder / "barmap.json"
    out.write_text(json.dumps(data, indent=1) + "\n", encoding="utf-8", newline="\n")
    return {"song": song.id, "made": [p.rel(out)], "note": f"bar 0 at {offset:.3f} s (first sound; pass --offset "
            f"to move it), {len(data['bars'])} bars, {len(data['sections'])} sections"}


def session(p, song, by, daw=None, render=False, dry=False):
    from . import daws
    m = _manifest(p, song)
    mod = daws.get(daw or daws.default(p))
    if not mod.binary(p):
        raise RuntimeError(f"{mod.NAME} is not installed or not configured; see `song doctor`")
    if dry:
        return None
    stems_dir = song.folder / "final" / "stems"
    lift_db = next((info.get("db", 0.0) for _, info in lineage(p, m["final"])[:1] if info.get("op") == "lift"), 0.0)
    demucs = {f.stem.replace("_demucs", ""): f for f in stems_dir.glob("*_demucs.flac")}
    beds = [(n, demucs[n]) for n in ("drums", "bass", "other") if n in demucs] or [("instrumental",
                                                                                   stems_dir / "instrumental.flac")]
    tracks = [{"name": n, "file": str(f.resolve()), "gain_db": 0.0, "muted": False} for n, f in beds]
    tracks.append({"name": "vocals", "file": str((stems_dir / "vocals.flac").resolve()), "gain_db": lift_db,
                   "muted": False})
    tracks.append({"name": "take (reference)", "file": str((p.root / m["take"]).resolve()), "gain_db": 0.0,
                   "muted": True})
    bm = json.loads((song.folder / "barmap.json").read_text(encoding="utf-8")) if (song.folder / "barmap.json").is_file() else None
    sc = (song.folder / "final" / "project" / "score.abc")
    beats, unit, bpm = scores.meter(sc.read_text(encoding="utf-8")) if sc.is_file() else (4, 4, 120.0)
    data = {"title": song.data.get("title", song.id), "bpm": bpm, "meter": f"{beats}/{unit}", "sample_rate": 48000,
            "duration_s": _duration(p.root / m["take"]), "tracks": tracks,
            "markers": [{"name": s["name"], "time_s": s["start_s"]} for s in (bm or {}).get("sections", [])],
            "from": m["final"], "note": "stems of one take; the lift's presence EQ is not reproduced here"}
    folder = song.folder / "session"
    folder.mkdir(exist_ok=True)
    (folder / "session.json").write_text(json.dumps(data, indent=1, ensure_ascii=False) + "\n", encoding="utf-8", newline="\n")
    path = folder / f"{song.id}{mod.SUFFIX}"
    if path.exists():
        versions = folder / "versions"
        versions.mkdir(exist_ok=True)
        keep = versions / f"{path.stem}_{datetime.datetime.now():%Y%m%d-%H%M%S}{path.suffix}"
        shutil.copy2(path, keep)
        print(f"COOKER NOTE the earlier session is kept as {p.rel(keep)}", flush=True)
    mod.build(p, data, path)
    made = [p.rel(folder / "session.json"), p.rel(path)]
    print(f"COOKER SONG session {p.rel(path)}", flush=True)
    if render:
        renders = folder / "renders"
        renders.mkdir(exist_ok=True)
        n = len(list(renders.glob(f"{song.id}_{mod.NAME}_v*.wav"))) + 1
        out = renders / f"{song.id}_{mod.NAME}_v{n:03d}.wav"
        with tempfile.TemporaryDirectory() as td:
            raw = mod.render(p, path, Path(td) / "mix.wav")
            subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", str(raw), "-t", f"{data['duration_s']:.3f}",
                            "-c:a", "pcm_s24le", str(out)], check=True)
        made.append(p.rel(out))
        print(f"COOKER SONG mix {p.rel(out)}", flush=True)
    return {"song": song.id, "daw": mod.NAME, "made": made}


def doctor(p):
    from . import daws
    from .adapters.yue2 import doctor as yue2_doctor
    rows = yue2_doctor(p)
    for name in daws.DAWS:
        exe = daws.get(name).binary(p)
        rows.append({"check": f"DAW {name}", "ok": bool(exe), "detail": exe or "not found (optional)"})
    return {"checks": rows, "ok": all(r["ok"] for r in rows if not r["check"].startswith("DAW "))}


RUN = {"new": None, "check": None, "doctor": None, "transcribe": transcribe, "plan": plan, "round": open_round,
       "tempo": tempo, "render": render, "retake": retake, "words": words, "stems": stems, "lift": lift,
       "archive": archive, "barmap": barmap, "session": session}


def run(p, action, sid, by, dry=False, **opts):
    """Do one song action (or, with dry, only check that it may run). Returns JSON-ready data."""
    if action not in ACTIONS:
        raise ValueError(f"unknown song action {action}; one of {', '.join(ACTIONS)}")
    opts = {k: v for k, v in opts.items() if v is not None and v is not False}
    if action == "doctor":
        return doctor(p)
    if action == "new":
        return new(p, sid, by, **opts)
    song = get(p, sid)
    if action == "check":
        return check(p, song)
    fn = RUN[action]
    if ACTIONS[action][0]:
        return fn(p, song, by, dry=dry, **opts)
    return fn(p, song, by, **opts)


def to_args(action, opts):
    """Options as command-line flags for the worker: `cooker song <action> <song> --take A --bars 1-3 --bars 5-7`."""
    out = []
    for name, kind in ACTIONS[action][1].items():
        v = opts.get(name)
        if v is None or v is False:
            continue
        flag = "--" + name
        if kind is bool:
            out.append(flag)
        elif kind is list:
            for x in v:
                out += [flag, str(x)]
        else:
            out += [flag, str(v)]
    return out
