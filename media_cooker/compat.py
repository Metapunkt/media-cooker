"""Small platform shims so Media Cooker runs on Windows as well as Linux.

On Linux and macOS every function here does exactly what the code did before it moved here (fcntl.flock,
start_new_session, os.killpg, ps). The Windows branches use only the standard library.
"""
import glob
import os
import re
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path

WINDOWS = os.name == "nt"

if WINDOWS:
    import msvcrt
else:
    import fcntl


# file locks (exclusive, advisory on POSIX; on Windows a 1-byte lock at offset 0, held until unlock or close)

def lock(f, blocking=True):
    """Take an exclusive lock on the open file f. With blocking=False, raise BlockingIOError if someone holds it."""
    if not WINDOWS:
        fcntl.flock(f, fcntl.LOCK_EX if blocking else fcntl.LOCK_EX | fcntl.LOCK_NB)
        return
    f.seek(0)
    while True:
        try:
            msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
            return
        except OSError:
            if not blocking:
                raise BlockingIOError("file is locked by another process") from None
            time.sleep(0.05)


def unlock(f):
    if not WINDOWS:
        fcntl.flock(f, fcntl.LOCK_UN)
        return
    f.seek(0)
    try:
        msvcrt.locking(f.fileno(), msvcrt.LK_UNLCK, 1)
    except OSError:
        pass


def replace(src, dst, tries=40):
    """os.replace. On Windows a reader that has dst open makes it fail for a moment, so retry briefly there."""
    if not WINDOWS:
        return os.replace(src, dst)
    for _ in range(tries - 1):
        try:
            return os.replace(src, dst)
        except PermissionError:
            time.sleep(0.05)
    return os.replace(src, dst)


# background processes in their own group, and stopping a whole group

def new_group():
    """Popen keyword arguments that put a child in its own session/process group, detached from our terminal."""
    if not WINDOWS:
        return {"start_new_session": True}
    return {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW}


def terminate_group(proc):
    """Stop a child started with new_group() and everything it started (POSIX: SIGTERM to its process group)."""
    if not WINDOWS:
        os.killpg(proc.pid, signal.SIGTERM)
        return
    try:
        r = subprocess.run(["taskkill", "/PID", str(proc.pid), "/T", "/F"], capture_output=True,
                           stdin=subprocess.DEVNULL, creationflags=subprocess.CREATE_NO_WINDOW)
        if r.returncode == 0:
            return
    except OSError:
        pass
    try:
        proc.kill()
    except OSError:
        pass


def processes():
    """[(pid, argv)] for running processes, argv[0] being the program. POSIX: ps; Windows: PowerShell (CIM)."""
    if not WINDOWS:
        out = subprocess.run(["ps", "-eo", "pid=,args="], capture_output=True, text=True).stdout
        rows = []
        for line in out.splitlines():
            pid, _, args = line.strip().partition(" ")
            rows.append((pid, args.split()))
        return rows
    import json
    script = ("Get-CimInstance Win32_Process | Select-Object ProcessId,ExecutablePath,CommandLine | "
              "ConvertTo-Json -Compress")
    try:
        out = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", script], capture_output=True,
                             text=True, encoding="utf-8", errors="replace", stdin=subprocess.DEVNULL,
                             creationflags=subprocess.CREATE_NO_WINDOW, timeout=30).stdout
        data = json.loads(out or "[]")
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return []
    rows = []
    for p in data if isinstance(data, list) else [data]:
        cmd = p.get("CommandLine") or ""
        exe = p.get("ExecutablePath") or ""
        try:
            argv = _split_windows(cmd)
        except ValueError:
            argv = cmd.split()
        if exe:
            argv = [exe, *argv[1:]] if argv else [exe]
        rows.append((str(p.get("ProcessId")), argv))
    return rows


def _split_windows(cmd):
    """Split a Windows command line the way the C runtime does (enough for flags like -b)."""
    import shlex
    return [a[1:-1] if len(a) > 1 and a[0] == a[-1] == '"' else a for a in shlex.split(cmd, posix=False)]


def program_name(path):
    """basename without a Windows .exe, so 'blender.exe' and 'blender' compare the same."""
    name = os.path.basename(str(path).replace("\\", "/") if WINDOWS else str(path))
    return name[:-4] if WINDOWS and name.lower().endswith(".exe") else name


def child_env():
    """Extra environment for Python children whose output goes to log files: UTF-8 on Windows, nothing on POSIX."""
    return {"PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8"} if WINDOWS else {}


def utf8_stdio():
    """On Windows, print UTF-8 when stdout/stderr are pipes or files (the console is already Unicode)."""
    if not WINDOWS:
        return
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="backslashreplace")
        except (AttributeError, ValueError):
            pass


# finding programs

def venv_python(venv):
    """The python inside a virtualenv folder: bin/python on POSIX, Scripts/python.exe on Windows."""
    venv = Path(venv)
    return venv / "Scripts" / "python.exe" if WINDOWS else venv / "bin" / "python"


def _program_files(*parts):
    roots = [os.environ.get(k) for k in ("ProgramFiles", "ProgramW6432", "ProgramFiles(x86)")]
    return [str(Path(r, *parts)) for r in dict.fromkeys(r for r in roots if r)]


def find_blender():
    """COOKER_BLENDER, then blender on PATH; on Windows also the newest Blender under Program Files."""
    found = os.environ.get("COOKER_BLENDER") or shutil.which("blender")
    if found or not WINDOWS:
        return found or ""
    hits = [h for pat in _program_files("Blender Foundation", "Blender*", "blender.exe") for h in glob.glob(pat)]
    hits.sort(key=lambda h: [int(x) if x.isdigit() else x for x in re.split(r"(\d+)", h)])
    return hits[-1] if hits else ""


def find_lmms():
    """On Windows, LMMS's default install folder (POSIX callers keep their own PATH/AppImage search)."""
    if not WINDOWS:
        return None
    hits = [h for h in _program_files("LMMS", "lmms.exe") if Path(h).is_file()]
    return hits[0] if hits else None


def add_tool_dirs():
    """Make ffmpeg/ffprobe findable. COOKER_FFMPEG (the ffmpeg binary or its folder) is put first on PATH on any
    platform when set; on Windows, if ffmpeg is still not on PATH, common install folders are tried."""
    env = os.environ.get("COOKER_FFMPEG")
    dirs = []
    if env:
        p = Path(env).expanduser()
        dirs.append(p if p.is_dir() else p.parent)
    elif WINDOWS and not shutil.which("ffmpeg"):
        home = Path.home()
        local = Path(os.environ.get("LOCALAPPDATA") or home / "AppData" / "Local")
        cands = [local / "Microsoft" / "WinGet" / "Links", home / "scoop" / "shims",
                 Path(os.environ.get("ChocolateyInstall") or r"C:\ProgramData\chocolatey") / "bin",
                 Path(r"C:\ffmpeg\bin"), *map(Path, _program_files("ffmpeg", "bin"))]
        cands += sorted(Path(g) for g in glob.glob(str(local / "Microsoft" / "WinGet" / "Packages" / "*FFmpeg*" / "*" / "bin")))
        dirs += [d for d in cands if (d / "ffmpeg.exe").is_file()][:1]
    for d in dirs:
        path = os.environ.get("PATH", "")
        if str(d) not in path.split(os.pathsep):
            os.environ["PATH"] = str(d) + (os.pathsep + path if path else "")


# fonts for contact sheets

def fonts():
    """TrueType fonts to try, in order. The first is the one Media Cooker has always used on Linux."""
    out = ["/usr/share/fonts/TTF/DejaVuSans.ttf",
           "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
           "/usr/share/fonts/dejavu/DejaVuSans.ttf",
           "/usr/share/fonts/dejavu-sans-fonts/DejaVuSans.ttf",
           "/usr/share/fonts/TTF/LiberationSans-Regular.ttf",
           "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf",
           "/Library/Fonts/Arial.ttf", "/System/Library/Fonts/Supplemental/Arial.ttf"]
    if WINDOWS:
        fdir = Path(os.environ.get("WINDIR") or os.environ.get("SystemRoot") or r"C:\Windows") / "Fonts"
        out[1:1] = [str(fdir / n) for n in ("arial.ttf", "segoeui.ttf", "DejaVuSans.ttf")]
    return out
