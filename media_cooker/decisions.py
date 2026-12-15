"""The decisions log: every director decision, verbatim and dated, one JSON object per line, append-only."""
import datetime
import hashlib
import json
from pathlib import Path

VERDICTS = ("approved", "rejected", "note")


def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def read(project):
    if not project.log.is_file():
        return []
    records = []
    for n, line in enumerate(project.log.read_text(encoding="utf-8").splitlines(), 1):
        if line.strip():
            try:
                records.append(json.loads(line) | {"_line": n})
            except json.JSONDecodeError as e:
                raise ValueError(f"{project.log}:{n}: not a JSON record ({e})") from None
    return records


def canon(project, who):
    """A version of one cast member's canon: their project.yaml block and the reference pictures it names."""
    block = (project.config.get("cast") or {}).get(who)
    if block is None:
        return None
    refs = block.get("references", [])
    refs = [r for v in (refs.values() if isinstance(refs, dict) else [refs]) for r in ([v] if isinstance(v, str) else v)]
    h = hashlib.sha256(json.dumps(block, sort_keys=True, ensure_ascii=False).encode())
    for r in sorted(set(refs)):
        path = Path(project.root) / r
        h.update((r + (sha256(path) if path.is_file() else "missing")).encode())
    return h.hexdigest()[:16]


def append(project, checkpoint, scope, verdict, note, files=(), by="director", extra=None):
    if verdict not in VERDICTS:
        raise ValueError(f"verdict must be one of {VERDICTS}")
    if not note.strip():
        raise ValueError("a decision needs the director's words, verbatim")
    hashed = {}
    for f in files:
        rel = project.rel(f)
        path = project.root / rel
        if not path.is_file():
            raise FileNotFoundError(path)
        hashed[rel] = sha256(path)
    record = {
        "time": datetime.datetime.now().astimezone().isoformat(timespec="seconds"),
        "checkpoint": checkpoint,
        "scope": scope,
        "verdict": verdict,
        "note": note,
        "by": by,
        "files": hashed,
    } | (extra or {})
    with open(project.log, "a", encoding="utf-8", newline="\n") as f:
        f.write(json.dumps(record, ensure_ascii=False) + "\n")
    return record


def changed_files(project, record):
    """Files in an approval whose content no longer matches the recorded hash (or that are gone)."""
    out = []
    for rel, digest in record.get("files", {}).items():
        path = Path(project.root) / rel
        if not path.is_file() or sha256(path) != digest:
            out.append(rel)
    return out
