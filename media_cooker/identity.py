"""Who is in the shot, said in every video prompt. A video model forgets a face it was only shown in the first frame;
the cast's identity text, appended to the take prompt, keeps naming it.

From far away the face does not survive, so a wide shot gets the short text and the silhouette constants: what must
read at thumbnail size (a colour, a shape, a mark). All three are optional cast fields in project.yaml:

    cast:
      atanda:
        identity: "a tall dark-skinned man in a white beaded Egungun mask with red cowrie fringe ..."
        identity_wide: "the man in the white beaded mask"
        silhouette: ["tall white mask crest", "red fringe at the shoulders"]
"""
WIDE = ("wide", "ws", "ews", "ls", "els", "establishing", "long", "full", "extreme")


def size(unit):
    """wide or near: the card's size: field, else the framing's first word (Wide, WS, Long shot ...)."""
    s = unit.data.get("size")
    if s:
        return "wide" if str(s).lower() in WIDE else "near"
    first = str(unit.data.get("framing") or "").strip().split(" ", 1)[0].strip(",.:;").lower()
    return "wide" if first in WIDE else "near"


def text(project, unit):
    cast = project.config.get("cast") or {}
    wide = size(unit) == "wide"
    parts = []
    for who in unit.cast:
        c = cast.get(who) or {}
        if wide and (c.get("identity_wide") or c.get("silhouette")):
            sil = c.get("silhouette") or []
            parts.append(" ".join(x for x in (c.get("identity_wide") or c.get("identity") or "",
                                              ("Always visible: " + ", ".join(sil) + ".") if sil else "") if x))
        elif c.get("identity"):
            parts.append(c["identity"])
    return " ".join(" ".join(p.split()) for p in parts if p.strip())


def prompt(project, unit, base):
    base = " ".join(str(base).split())
    extra = text(project, unit)
    return f"{base} {extra}" if extra else base
