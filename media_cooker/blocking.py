"""cooker block: board and blocking frames for units, rendered headlessly in Blender through the project's hook."""
import datetime
import json
import shutil
import subprocess

_ORIG_SUBPROCESS_RUN = subprocess.run
import tempfile
from pathlib import Path

from . import gates, guards

RUNNER = Path(__file__).resolve().parents[1] / "blender" / "board.py"
DEFAULT_HOOK = Path(__file__).resolve().parents[1] / "blender" / "default_hook.py"
BOARD_PASSES = {"preview", "grey"}


def manifest(project, units, passes):
    """One Blender run per shot: every unit of the shot with its camera, blocking and states."""
    out_units = []
    for u in units:
        states = list((u.data.get("blocking") or {}).get("states") or {"frame": {}})
        out_units.append({"id": u.id, "shot": u.shot, "costume": u.data.get("costume", u.parent.get("costume")),
                          "camera": u.data["camera"], "blocking": u.data.get("blocking", {}), "states": states})
    hook_cfg = (project.config.get("blender") or {}).get("hook")
    hook_path = str(project.root / hook_cfg) if hook_cfg else str(DEFAULT_HOOK)
    return {"hook": hook_path, "out": str(units[0].folder / "blocking"),
            "size": project.config.get("working_size", [1280, 720]), "passes": passes, "units": out_units}


def _target_files(unit, passes):
    states = list((unit.data.get("blocking") or {}).get("states") or {"frame": {}})
    blk = unit.folder / "blocking"
    out = [blk / f"{unit.id}_{st}_{p}.png" for st in states for p in passes]
    if blk.is_dir():
        seen = set(out)
        for p in passes:
            for existing in sorted(blk.glob(f"{unit.id}_*_{p}.png")):
                if existing not in seen:
                    out.append(existing)
                    seen.add(existing)
    return out


def _archive_existing(units, passes):
    """Snapshot any existing blocking passes into blocking/_history/ before overwriting them."""
    stamp = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
    archived = []
    for u in units:
        for path in _target_files(u, passes):
            if not path.is_file():
                continue
            hist = path.parent / "_history"
            hist.mkdir(parents=True, exist_ok=True)
            dst = hist / f"{stamp}_{path.name}"
            idx = 1
            while dst.exists():
                dst = hist / f"{stamp}_{idx}_{path.name}"
                idx += 1
            shutil.copy2(path, dst)
            archived.append(dst)
    return archived


def _guard_approved(project, units, passes, force=False):
    """Refuse overwriting C4-approved board previews unless --force or the board was explicitly dirtied."""
    if force or not (BOARD_PASSES & set(passes)):
        return
    for u in units:
        dirty = project.root / ".media-cooker" / "tmp" / f"block_dirty_{u.shot}"
        if dirty.is_file():
            continue
        c4 = gates.unit_states(project, u)[0]
        if c4.status != "approved":
            continue
        existing = [p.name for p in _target_files(u, BOARD_PASSES & set(passes)) if p.is_file()]
        if existing:
            raise gates.GateError(
                f"{u.id}: C4 board is already approved ({', '.join(existing)}). "
                "Refusing to overwrite an approved board: pass --force (or reject C4 / edit camera or blocking) "
                "to re-render; previous boards are archived under blocking/_history/."
            )



def _linux_pdeathsig():
    """Ensure the Linux kernel sends SIGTERM to headless Blender if the parent job runner dies (even SIGKILL)."""
    import ctypes
    import signal
    try:
        ctypes.CDLL("libc.so.6").prctl(1, signal.SIGTERM)  # PR_SET_PDEATHSIG = 1
    except Exception:
        pass


def _win32_bind_kill_on_close(proc):
    """Attach a Windows child process to a Job Object with KILL_ON_JOB_CLOSE so killing the runner kills Blender."""
    import ctypes
    from ctypes import wintypes
    try:
        k32 = ctypes.windll.kernel32
        job = k32.CreateJobObjectW(None, None)
        if not job:
            return None
        class _IO_COUNTERS(ctypes.Structure):
            _fields_ = [(n, ctypes.c_uint64) for n in (
                "ReadOperationCount", "WriteOperationCount", "OtherOperationCount",
                "ReadTransferCount", "WriteTransferCount", "OtherTransferCount",
            )]
        class _BASIC(ctypes.Structure):
            _fields_ = [
                ("PerProcessUserTimeLimit", ctypes.c_int64),
                ("PerJobUserTimeLimit", ctypes.c_int64),
                ("LimitFlags", wintypes.DWORD),
                ("MinimumWorkingSetSize", ctypes.c_size_t),
                ("MaximumWorkingSetSize", ctypes.c_size_t),
                ("ActiveProcessLimit", wintypes.DWORD),
                ("Affinity", ctypes.c_size_t),
                ("PriorityClass", wintypes.DWORD),
                ("SchedulingClass", wintypes.DWORD),
            ]
        class _EXT(ctypes.Structure):
            _fields_ = [
                ("BasicLimitInformation", _BASIC),
                ("IoInfo", _IO_COUNTERS),
                ("ProcessMemoryLimit", ctypes.c_size_t),
                ("JobMemoryLimit", ctypes.c_size_t),
                ("PeakProcessMemoryUsed", ctypes.c_size_t),
                ("PeakJobMemoryUsed", ctypes.c_size_t),
            ]
        info = _EXT()
        info.BasicLimitInformation.LimitFlags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        k32.SetInformationJobObject(job, 9, ctypes.byref(info), ctypes.sizeof(info))
        k32.AssignProcessToJobObject(job, int(proc._handle))
        return job
    except Exception:
        return None


def _run_blender(cmd):
    """Run headless Blender so killing or signalling this runner always terminates the Blender child."""
    if subprocess.run is not _ORIG_SUBPROCESS_RUN:
        return subprocess.run(cmd, capture_output=True, text=True)
    import signal
    import sys
    kwargs = {"stdout": subprocess.PIPE, "stderr": subprocess.PIPE, "text": True}
    if sys.platform.startswith("linux"):
        kwargs["preexec_fn"] = _linux_pdeathsig
    proc = subprocess.Popen(cmd, **kwargs)
    win_job = _win32_bind_kill_on_close(proc) if sys.platform == "win32" else None
    prev_handlers = {}

    def _terminate_child(signum, _frame):
        try:
            proc.terminate()
            proc.wait(timeout=5)
        except Exception:
            try:
                proc.kill()
            except Exception:
                pass
        raise SystemExit(128 + signum)

    for sig_name in ("SIGTERM", "SIGINT"):
        sig = getattr(signal, sig_name, None)
        if sig is not None:
            try:
                prev_handlers[sig] = signal.getsignal(sig)
                signal.signal(sig, _terminate_child)
            except (ValueError, OSError):
                pass
    try:
        stdout, stderr = proc.communicate()
    finally:
        for sig, prev in prev_handlers.items():
            try:
                signal.signal(sig, prev)
            except (ValueError, OSError):
                pass
        if proc.poll() is None:
            try:
                proc.terminate()
                proc.wait(timeout=5)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass
        if win_job:
            try:
                import ctypes
                ctypes.windll.kernel32.CloseHandle(win_job)
            except Exception:
                pass
    return subprocess.CompletedProcess(cmd, proc.returncode, stdout, stderr)


def render(project, units, passes=None, force=False):
    cfg = project.config.get("blender", {})
    if not cfg.get("binary"):
        raise ValueError("project.yaml needs blender.binary")
    if passes is None:
        passes = ["grey", "preview", "matte", "plate"] if cfg.get("hook") else ["grey", "preview"]
    else:
        passes = list(passes)
    by_shot = {}
    for u in units:
        if "camera" not in u.data:
            raise ValueError(f"{u.id} has no camera in shot.yaml")
        by_shot.setdefault(u.shot, []).append(u)
    _guard_approved(project, units, passes, force=force)
    guards.rounds(project, units, "block")
    _archive_existing(units, passes)
    outputs = []
    for group in by_shot.values():
        m = manifest(project, group, passes)
        tmp_dir = project.root / ".media-cooker" / "tmp"
        tmp_dir.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile("w", suffix=".json", dir=tmp_dir, delete=False, encoding="utf-8", newline="\n") as f:
            json.dump(m, f)
        cmd = [cfg["binary"], "-b", "--factory-startup", str(project.root / project.config["set"]), "-P", str(RUNNER),
               "--", "--manifest", f.name]
        try:
            proc = _run_blender(cmd)
        finally:
            Path(f.name).unlink(missing_ok=True)
        made = [line.split(" ", 2)[2] for line in proc.stdout.splitlines() if line.startswith("COOKER RENDERED ")]
        skipped = [line for line in proc.stdout.splitlines() if line.startswith("COOKER SKIP PASS ")]
        expected = sum(len(u["states"]) for u in m["units"]) * len(passes)
        if proc.returncode or (len(made) + len(skipped)) != expected:
            tail = "\n".join((proc.stdout + proc.stderr).splitlines()[-30:])
            raise RuntimeError(f"Blender blocking render failed (exit {proc.returncode}):\n{tail}")
        outputs += made
    return outputs
