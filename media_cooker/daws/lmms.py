"""LMMS (1.2): one sample track per stem on the song's tempo; `lmms render` for the mix. LMMS has no markers."""
import glob
import shutil
import subprocess
from pathlib import Path
from xml.sax.saxutils import quoteattr

from ..compat import find_lmms

NAME = "lmms"
SUFFIX = ".mmp"
TICKS_PER_BAR = 192


def binary(project):
    cfg = ((project.config.get("music") or {}).get("lmms") or {}).get("binary")
    if cfg:
        path = Path(cfg).expanduser()
        return str(path) if path.is_file() else None
    found = shutil.which("lmms") or find_lmms() or sorted(glob.glob(str(Path.home() / "Applications" / "lmms*.[Aa]pp[Ii]mage")))
    return found if isinstance(found, str) else (found[-1] if found else None)


def build(project, session, path):
    beats, unit = (int(x) for x in session["meter"].split("/"))
    bar_s = beats * (4 / unit) * 60.0 / session["bpm"]
    ticks = int(round(session["duration_s"] / bar_s * TICKS_PER_BAR)) + TICKS_PER_BAR
    xml = ['<?xml version="1.0"?>', "<!DOCTYPE lmms-project>",
           '<lmms-project creator="LMMS" type="song" creatorversion="1.2.2" version="1.0">',
           f'  <head mastervol="100" bpm="{session["bpm"]:g}" timesig_numerator="{beats}" masterpitch="0" '
           f'timesig_denominator="{unit}"/>',
           "  <song>",
           '    <trackcontainer height="300" type="song" minimized="0" y="5" x="5" maximized="0" visible="1" '
           'width="900">']
    for t in session["tracks"]:
        vol = round(100 * 10 ** (t.get("gain_db", 0.0) / 20), 1)
        xml += [f'      <track type="2" solo="0" muted="{int(bool(t.get("muted")))}" name={quoteattr(t["name"])}>',
                f'        <sampletrack pan="0" vol="{vol:g}">',
                '          <fxchain enabled="0" numofeffects="0"/>',
                "        </sampletrack>",
                f'        <sampletco pos="0" len="{ticks}" muted="0" src={quoteattr(t["file"])} off="0"/>',
                "      </track>"]
    xml += ["    </trackcontainer>",
            '    <fxmixer height="333" minimized="0" y="310" x="5" maximized="0" visible="1" width="543">',
            '      <fxchannel num="0" volume="1" muted="0" name="Master" soloed="0">',
            '        <fxchain enabled="0" numofeffects="0"/>',
            "      </fxchannel>", "    </fxmixer>",
            '    <timeline lp1pos="192" lp0pos="0" lpstate="0"/>',
            "    <controllers/>", "  </song>", "</lmms-project>"]
    Path(path).write_text("\n".join(xml) + "\n", encoding="utf-8", newline="\n")
    return Path(path)


def render(project, path, out):
    exe = binary(project)
    if not exe:
        raise RuntimeError("LMMS not found: set music.lmms.binary in project.yaml")
    subprocess.run([exe, "render", str(path), "--format", "wav", "--output", str(out)], check=True,
                   stdin=subprocess.DEVNULL)
    return Path(out)
