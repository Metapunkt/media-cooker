"""Shots and their units. A shot is shots/<id>/shot.yaml; a coverage shot lists sub-shots (units) inside it.

Every file a unit produces lives in its shot's folder and starts with the unit id (e.g. `<unit>_start_s3.png`), so an
approval can be matched to the units it covers.
"""
from dataclasses import dataclass, field
from pathlib import Path

import yaml


@dataclass
class Unit:
    id: str
    shot: str
    scene: str
    route: str
    folder: Path
    data: dict = field(default_factory=dict)
    cast: tuple = ()
    parent: dict = field(default_factory=dict)     # the whole shot.yaml (same as data for a single-unit shot)

    @property
    def rel_folder(self):
        return Path("shots") / self.folder.name

    def owns(self, rel_path):
        p = Path(rel_path)
        return self.rel_folder in p.parents and p.name[len(self.id):len(self.id) + 1] in ("_", ".") \
            and p.name.startswith(self.id)


def scene_of(shot_id):
    return shot_id.split(".")[0]


def load(project):
    """All units of all shots, in shot order."""
    units = []
    if not project.shots_dir.is_dir():
        return units
    for path in sorted(project.shots_dir.glob("*/shot.yaml"), key=lambda p: [int(x) if x.isdigit() else x for x in p.parent.name.split(".")]):
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        sid = str(data.get("id", path.parent.name))
        cast = tuple(data.get("cast", ()))
        subs = data.get("coverage") or []
        if subs:
            for sub in subs:
                units.append(Unit(str(sub["id"]), sid, scene_of(sid), sub.get("route", "?"), path.parent, sub,
                                  tuple(sub.get("cast", cast)), data))
        else:
            units.append(Unit(sid, sid, scene_of(sid), data.get("route", "?"), path.parent, data, cast, data))
    return units
