"""One queue for everything that uses the GPU or a headless Blender, run by one worker, one job at a time.

A job is .media-cooker/jobs/<id>.json (queued, running, cancelling, done, failed, cancelled) with its output in <id>.log.
The worker runs each job as `cooker <kind> <shot> <args>` with COOKER_IN_WORKER set, so the command does the work
instead of queueing itself again; what the command returns is stored as the job's result.
"""
import json
import os
import subprocess
import sys
import time
from pathlib import Path

from . import compat, stop
from .runtime import ClaimError, Runtime, is_director, now

KINDS = ("block", "stills", "takes", "song")
ACTIVE = ("queued", "running", "cancelling")
IDLE_EXIT = 600


def _path(rt, job_id):
    return rt.jobs_dir / f"{job_id}.json"


def get(rt, job_id):
    try:
        return json.loads(_path(rt, job_id).read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise LookupError(f"no job {job_id}") from None


def _put(rt, job):
    rt.write(f"jobs/{job['id']}.json", job)


def _update(rt, job_id, **changes):
    with rt.lock():
        job = get(rt, job_id) | changes
        _put(rt, job)
    return job


def all_jobs(rt, active_only=False):
    jobs = [json.loads(p.read_text(encoding="utf-8")) for p in sorted(rt.jobs_dir.glob("*.json"))]
    return [j for j in jobs if j["status"] in ACTIVE] if active_only else jobs


def submit(rt, kind, target, args, by, shot=None, chat=None):
    """target is what the command runs on (a shot or a unit); shot is the shot it belongs to, for claims."""
    if kind not in KINDS:
        raise ValueError(f"job kind must be one of {', '.join(KINDS)}")
    shot = shot or target
    rt.check(by, f"submit {kind} jobs", shot)
    with rt.lock():
        stamp = time.strftime("%Y%m%d-%H%M%S")
        n = sum(1 for p in rt.jobs_dir.glob(f"{stamp}-*.json")) + 1
        job = {"id": f"{stamp}-{n}-{kind}-{target}", "kind": kind, "target": target, "shot": shot, "args": list(args), "by": by,
               "status": "queued", "queued": now(), "started": None, "finished": None, "exit": None, "pid": None,
               "result": None}
        if chat:
            job["chat"] = chat
        job["log"] = str(Path(".media-cooker/jobs") / f"{job['id']}.log")
        _put(rt, job)
    rt.emit("job_queued", by, job=job["id"], job_kind=kind, target=target)
    ensure_worker(rt)
    return job


def cancel(rt, job_id, by):
    with rt.lock():
        job = get(rt, job_id)
        if job["status"] not in ACTIVE:
            return job
        if not is_director(by) and is_director(job["by"]):
            raise ClaimError(f"job {job_id} was started by the director; only the director can cancel it")
        job["status"] = "cancelled" if job["status"] == "queued" else "cancelling"
        if job["status"] == "cancelled":
            job["finished"] = now()
        _put(rt, job)
    rt.emit("job_cancel", by, job=job_id)
    return job


def stop_all(rt, by):
    """Cancel every queued and running job, then stop ComfyUI and background Blender renders."""
    active = all_jobs(rt, True)
    if not is_director(by) and any(is_director(j["by"]) for j in active):
        raise ClaimError("the director has jobs in the queue; only the director can stop everything")
    killed_blender_jobs = [j["id"] for j in active if j.get("status") == "running" and j.get("kind") in ("block", "cut")]
    cancelled = [cancel(rt, j["id"], by)["id"] for j in active]
    lines = stop.everything()
    if killed_blender_jobs:
        lines = [
            f"Blender: stopped background render(s) via cancelled job(s) {chr(44).join(killed_blender_jobs)}"
            if line == "Blender: no background renders" else line
            for line in lines
        ]
    return cancelled, lines


def wait(rt, job_id, follow=None, poll=0.5, timeout=None):
    """Block until the job ends (or `timeout` seconds elapse if set); follow(text) receives its log as it grows."""
    if not worker_running(rt):
        ensure_worker(rt)
    deadline = (time.monotonic() + float(timeout)) if timeout and float(timeout) > 0 else None
    pos = 0
    while True:
        job = get(rt, job_id)
        if job["status"] == "queued" and not worker_running(rt):
            ensure_worker(rt)
        log = rt.project.root / job["log"]
        if follow and log.is_file():
            with open(log, encoding="utf-8") as f:
                f.seek(pos)
                chunk = f.read()
                pos = f.tell()
            if chunk:
                follow(chunk)
        if job["status"] not in ACTIVE:
            return job
        if deadline is not None and time.monotonic() >= deadline:
            return job
        time.sleep(poll)


# the worker

def _worker_lock(rt):
    f = open(rt.dir / "worker.lock", "w", encoding="utf-8", newline="\n")
    try:
        compat.lock(f, blocking=False)
        return f
    except BlockingIOError:
        f.close()
        return None


def worker_running(rt):
    f = _worker_lock(rt)
    if f is None:
        return True
    compat.unlock(f)
    f.close()
    return False


def ensure_worker(rt):
    if worker_running(rt):
        return False
    env = os.environ | {"PYTHONPATH": str(Path(__file__).resolve().parent.parent)} | compat.child_env()
    env.pop("COOKER_IN_WORKER", None)
    with open(rt.dir / "worker.log", "a", encoding="utf-8", newline="\n") as log:
        subprocess.Popen([sys.executable, "-m", "media_cooker", "--project", str(rt.project.root), "worker"],
                         stdout=log, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, env=env,
                         cwd=rt.project.root, **compat.new_group())
    return True


def _next(rt):
    with rt.lock():
        queued = [j for j in all_jobs(rt) if j["status"] == "queued"]
        if not queued:
            return None
        job = queued[0] | {"status": "running", "started": now()}
        _put(rt, job)
    return job


def _code_mtime():
    pkg = Path(__file__).resolve().parent
    return max((f.stat().st_mtime for f in pkg.rglob("*.py") if f.is_file()), default=0.0)


def _free_gpu(project, kind, keep_comfy=False):
    """Unload any resident Ollama models and free ComfyUI VRAM before a GPU job starts."""
    from urllib import error, request
    cfg = project.config.get("ollama") or {}
    url = str(cfg.get("url") or "http://127.0.0.1:11434").rstrip("/")
    try:
        with request.urlopen(url + "/api/ps", timeout=3) as res:
            loaded = json.loads(res.read().decode()).get("models") or []
    except (error.URLError, OSError, ValueError):
        loaded = []
    for m in loaded:
        name = m.get("name") or m.get("model") or ""
        if not name:
            continue
        body = json.dumps({"model": name, "keep_alive": 0}).encode()
        req = request.Request(url + "/api/generate", data=body, headers={"Content-Type": "application/json"})
        try:
            request.urlopen(req, timeout=15).read()
        except (error.URLError, OSError):
            pass
    if loaded:
        for _ in range(30):
            try:
                with request.urlopen(url + "/api/ps", timeout=3) as res:
                    if not (json.loads(res.read().decode()).get("models") or []):
                        break
            except (error.URLError, OSError, ValueError):
                break
            time.sleep(0.25)
    if kind in ("stills", "takes", "song") and not keep_comfy:
        try:
            from .comfy import Comfy
            Comfy(project).free(unload=True)
        except OSError:
            pass


def songs_use_gpu(project, action):
    """YuE2 steps need the GPU; archive only when Demucs is configured; sessions never."""
    if action == "archive":
        return bool((project.config.get("music") or {}).get("demucs_python"))
    return action != "session"


def _run(rt, job):
    root = rt.project.root
    if job["kind"] in KINDS and (job["kind"] != "song" or songs_use_gpu(rt.project, job["args"][0])):
        ended = [j for j in all_jobs(rt) if j.get("finished") and j["id"] != job["id"]]
        last = max(ended, key=lambda j: j["finished"])["kind"] if ended else None
        _free_gpu(rt.project, job["kind"], keep_comfy=job["kind"] == "song" and last == "song")
    argv = [job["kind"], job["target"], *job["args"]]
    if job["kind"] == "song":
        argv = ["song", job["args"][0], job["target"], *job["args"][1:]]
    result = rt.dir / "jobs" / f"{job['id']}.result.json"
    env = os.environ | {"COOKER_IN_WORKER": "1", "COOKER_ACTOR": job["by"], "COOKER_RESULT": str(result),
                        "PYTHONPATH": str(Path(__file__).resolve().parent.parent), "PYTHONUNBUFFERED": "1"} | compat.child_env()
    rt.emit("job_started", "worker", job=job["id"])
    with open(root / job["log"], "w", encoding="utf-8", newline="\n") as log:
        proc = subprocess.Popen([sys.executable, "-m", "media_cooker", "--project", str(root), *argv],
                                stdout=log, stderr=subprocess.STDOUT,
                                stdin=subprocess.DEVNULL, env=env, cwd=root, **compat.new_group())
        _update(rt, job["id"], pid=proc.pid)
        cancelled = False
        try:
            while proc.poll() is None:
                if not cancelled and get(rt, job["id"])["status"] == "cancelling":
                    cancelled = True
                    compat.terminate_group(proc)
                    stop.everything()
                time.sleep(0.5)
        finally:
            # Reap any lingering child processes (e.g. headless Blender) in the job runner's process group.
            if proc.returncode != 0:
                try:
                    compat.terminate_group(proc)
                except (ProcessLookupError, PermissionError, OSError):
                    pass
    status = "cancelled" if cancelled else ("done" if proc.returncode == 0 else "failed")
    data = json.loads(result.read_text(encoding="utf-8")) if result.is_file() else None
    result.unlink(missing_ok=True)
    _update(rt, job["id"], status=status, exit=proc.returncode, finished=now(), result=data)
    rt.emit(f"job_{status}", "worker", job=job["id"], job_kind=job["kind"], target=job["target"], exit=proc.returncode)
    if job.get("chat"):
        try:
            from . import chat
            chat.report_job(rt.project, job["chat"], job | {"status": status, "exit": proc.returncode, "result": data})
        except Exception as e:
            rt.emit("chat_report_failed", "worker", job=job["id"], error=str(e)[:300])


def work(project):
    """Run queued jobs until none have come for IDLE_EXIT seconds. Only one worker runs per project."""
    rt = Runtime(project)
    lock = _worker_lock(rt)
    if lock is None:
        return "another worker is running"
    (rt.dir / "worker.pid").write_text(str(os.getpid()), encoding="utf-8", newline="\n")
    for j in all_jobs(rt, True):
        if j["status"] in ("running", "cancelling"):
            _update(rt, j["id"], status="failed", finished=now(), result={"error": "worker stopped mid-job"})
    idle = time.time()
    started_mtime = _code_mtime()
    while time.time() - idle < IDLE_EXIT:
        if _code_mtime() > started_mtime:
            lock.close()
            if any(j["status"] == "queued" for j in all_jobs(rt)):
                ensure_worker(rt)
            return "code updated, restarting worker"
        job = _next(rt)
        if job is None:
            time.sleep(1)
            continue
        _run(rt, job)
        idle = time.time()
    return "idle, exiting"
