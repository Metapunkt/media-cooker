"""Checkpoints and the gates built on them. State is computed from the decisions log, never stored by hand.

The latest approved or rejected record whose scope covers a unit decides its state. For checkpoints that approve
files (stills, takes), the record must list at least one of the unit's files, and every one of them must still match
its recorded hash; a changed file needs a new approval.
"""
import re
from dataclasses import dataclass

from . import decisions

CHECKPOINTS = {
    "C1": ("brief", "project"),
    "C2": ("script and voice", "project"),
    "C3": ("cast", "cast"),
    "C4": ("board", "scene"),
    "C5": ("stills", "scene"),
    "C6": ("go", "scene"),
    "C7": ("takes", "scene"),
    "C8": ("cut", "project"),
    "M1": ("song brief", "song"),
    "M2": ("song go", "round"),
    "M3": ("take verdict", "round"),
    "M4": ("song final", "song"),
    "D1": ("dataset screen", "dataset"),
}
FILE_CHECKPOINTS = {"C5", "C7", "M1", "M2", "M3", "M4", "D1"}
UNIT_ORDER = ("C4", "C5", "C6", "C7")

NEXT = {
    "C1": "write the brief (ask, look, taboos, length, budget) and ask the director to approve it",
    "C2": "lock the script and voice timing and ask the director to approve them",
    "C3": "prepare the character canon and four test stills for {cast} and ask the director: is this them?",
    "C4": "draft the board cards and Blender animatic for scene {scene} and ask the director for notes by shot",
    "C5": "generate start-frame candidates for scene {scene}, make numbered contact sheets, ask the director to pick",
    "C6": "write the prompt book for scene {scene} with estimated GPU time, and ask: go?",
    "C7": "run pilots then takes for scene {scene}; show contact sheets and clips in the cut; ask the director to pick",
    "C8": "run `cooker cut --render --excerpt 30` (then full `cooker cut --render`), and ask: accept, or what is wrong?",
}


class GateError(Exception):
    pass


@dataclass
class State:
    checkpoint: str
    status: str          # approved | rejected | pending | changed
    record: dict = None
    detail: str = ""


def scopes_for(unit=None, cast=None):
    if cast is not None:
        return [f"cast:{cast}", "project"]
    if unit is None:
        return ["project"]
    return [f"shot:{unit.id}", f"shot:{unit.shot}", f"scene:{unit.scene}", "project"]


def state(project, checkpoint, unit=None, cast=None, records=None):
    records = decisions.read(project) if records is None else records
    covering = set(scopes_for(unit, cast))
    for rec in reversed(records):
        if rec["checkpoint"] != checkpoint or rec["scope"] not in covering or rec["verdict"] == "note":
            continue
        if checkpoint in FILE_CHECKPOINTS and unit is not None:
            own = {f: h for f, h in rec.get("files", {}).items() if unit.owns(f)}
            if not own:
                continue
            if rec["verdict"] == "approved":
                changed = decisions.changed_files(project, {"files": own})
                if changed:
                    return State(checkpoint, "changed", rec, "changed since approval: " + ", ".join(changed))
        if checkpoint == "C1" and unit is None and cast is None and rec.get("baseline") and rec["verdict"] == "approved" \
                and decisions.baseline(project) != rec["baseline"]:
            return State(
                checkpoint, "changed", rec,
                f"project baseline (project.yaml / metaprompts / recipes) changed since C1 approval (version {rec['baseline']})",
            )
        if cast is not None and rec.get("canon") and rec["verdict"] == "approved" \
                and decisions.canon(project, cast) != rec["canon"]:
            return State(checkpoint, "changed", rec, f"{cast}'s canon changed since approval (version {rec['canon']})")
        return State(checkpoint, rec["verdict"], rec)
    return State(checkpoint, "pending")


def _c4_changed_files(project, unit, rec):
    """Blocking files (and locked Ring-2 pipeline keys on shot.yaml) recorded at C4 that changed since approval."""
    if not rec or rec.get("verdict") != "approved":
        return []
    from pathlib import Path
    changed = []
    if rec.get("files"):
        own = {f: h for f, h in rec["files"].items() if unit.owns(f) and "blocking" in Path(f).parts}
        if own:
            changed.extend(decisions.changed_files(project, {"files": own}))
    locked_map = rec.get("shot_locked") or {}
    if unit.id in locked_map and decisions.shot_locked(unit) != locked_map[unit.id]:
        changed.append(f"{project.rel(unit.folder / 'shot.yaml')} (locked pipeline keys)")
    return changed


def _c6_changed_files(project, unit, rec):
    """Files inside unit.rel_folder recorded at C6 that changed since approval."""
    if not rec or rec.get("verdict") != "approved" or not rec.get("files"):
        return []
    from pathlib import Path
    own = {f: h for f, h in rec["files"].items() if unit.rel_folder in Path(f).parents}
    return decisions.changed_files(project, {"files": own}) if own else []


def verify_take_stills(project, unit, records=None):
    """Raise GateError unless take.start (and take.end if set) are the exact, unchanged stills approved at C5."""
    records = decisions.read(project) if records is None else records
    t = unit.data.get("take") or {}
    s = state(project, "C5", unit, records=records)
    if s.status != "approved" or not s.record:
        raise GateError(f"{unit.id}: C5 still is {s.status}{' (' + s.detail + ')' if s.detail else ''}")
    approved = s.record.get("files") or {}
    for key in ("start", "end"):
        f = t.get(key)
        if f and (f not in approved or decisions.changed_files(project, {"files": {f: approved[f]}})):
            raise GateError(f"{unit.id}: take.{key} ({f}) is not the unchanged still approved at C5")


def verify_take_inputs(project, unit, records=None):
    """Enforce before running takes: C5 stills (start/end) unchanged AND C6 listed files unchanged."""
    records = decisions.read(project) if records is None else records
    verify_take_stills(project, unit, records)
    s6 = state(project, "C6", unit, records=records)
    changed = _c6_changed_files(project, unit, s6.record)
    if changed:
        raise GateError(f"{unit.id}: C6 changed since approval ({', '.join(changed)}); rewrite book and re-approve C6")


def unit_states(project, unit, records=None):
    """C4..C7 in order. An approval only counts after every earlier checkpoint is approved, and only if it was given
    after them: a re-approved board or new stills make the later approvals stale."""
    records = decisions.read(project) if records is None else records
    raw = [state(project, c, unit, records=records) for c in UNIT_ORDER]
    c7_approved = raw[3].status == "approved"
    out, prev = [], None
    for s in raw:
        if s.checkpoint == "C4" and s.status == "approved" and not c7_approved:
            changed = _c4_changed_files(project, unit, s.record)
            if changed:
                s = State("C4", "changed", s.record, "changed since approval: " + ", ".join(changed))
        if s.checkpoint == "C6" and s.status == "approved" and not c7_approved:
            changed = _c6_changed_files(project, unit, s.record)
            if changed:
                s = State("C6", "changed", s.record, "changed since approval: " + ", ".join(changed))
        if prev is not None and s.status == "approved":
            if prev.status != "approved":
                s = State(s.checkpoint, "blocked", s.record, f"waits for {prev.checkpoint}")
            elif s.record["_line"] < prev.record["_line"]:
                s = State(s.checkpoint, "stale", s.record, f"approved before the current {prev.checkpoint}; needs approval again")
        out.append(s)
        prev = s
    return out


def require(project, unit, *checkpoints):
    """Raise GateError unless every named checkpoint (and the project and cast gates before them) is approved."""
    records = decisions.read(project)
    missing = []
    for c in ("C1", "C2"):
        s = state(project, c, records=records)
        if s.status != "approved":
            missing.append(f"{c} {CHECKPOINTS[c][0]}: {s.status}")
    for who in unit.cast:
        s = state(project, "C3", cast=who, records=records)
        if s.status != "approved":
            missing.append(f"C3 cast {who}: {s.status}")
    last = max(UNIT_ORDER.index(c) for c in checkpoints if c in UNIT_ORDER) if any(c in UNIT_ORDER for c in checkpoints) else -1
    for s in unit_states(project, unit, records)[:last + 1]:
        if s.status != "approved":
            missing.append(f"{s.checkpoint} {CHECKPOINTS[s.checkpoint][0]} for {unit.id}: {s.status}{' (' + s.detail + ')' if s.detail else ''}")
    if missing:
        raise GateError("blocked:\n  " + "\n  ".join(missing))


def check_scope(checkpoint, scope):
    if checkpoint not in CHECKPOINTS:
        raise GateError(f"unknown checkpoint {checkpoint}; one of {', '.join(CHECKPOINTS)}")
    kind = CHECKPOINTS[checkpoint][1]
    ok = {"project": scope == "project",
          "cast": scope.startswith("cast:"),
          "scene": scope.startswith(("scene:", "shot:")),
          "song": scope.startswith("song:") and "/" not in scope,
          "round": re.fullmatch(r"song:[^/]+/r\d\d", scope) is not None,
          "dataset": re.fullmatch(r"dataset:[^/]+/b\d\d", scope) is not None}[kind]
    if not ok:
        hint = {"project": "project", "cast": "cast:NAME", "scene": "scene:N or shot:ID", "song": "song:ID",
                "round": "song:ID/rNN", "dataset": "dataset:NAME/bNN"}[kind]
        raise GateError(f"{checkpoint} takes a {hint} scope, not {scope!r}")
