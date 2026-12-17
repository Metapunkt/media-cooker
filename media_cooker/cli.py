"""cooker: the command line of Media Cooker — The Generative Media Kit.

Every command builds its result as data (api.py) and prints it for people, or with --json as one JSON document:
{"ok": true, "result": ...} or {"ok": false, "error": "...", "code": n}.
Exit codes: 0 done, 1 error, 2 blocked by a gate, 3 blocked by a claim or autopilot off, 4 a shot card changed under you,
5 held by the present gate (may_present=false).

block, stills and takes use the GPU or a headless Blender, so they go through the job queue: the command queues a job,
follows its log and ends with it (--detach returns at once). The worker runs the same command with COOKER_IN_WORKER set.
"""
import argparse
import json
import os
import sys
from pathlib import Path

from . import api, gates, jobs, stop
from .project import ProjectError, find
from .runtime import ClaimError

MARK = {"approved": "ok", "rejected": "REJECTED", "pending": "--", "changed": "CHANGED", "blocked": "blocked",
        "stale": "STALE"}
CODES = ((gates.GateError, 2), (ClaimError, 3), (api.ConflictError, 4))


def in_worker():
    return bool(os.environ.get("COOKER_IN_WORKER"))


# printing for people

def show_songs(r):
    for s in r.get("songs", []):
        print(f"\n  song {s['id']}  ({s['title']})   M1 brief {MARK[s['brief']]}   M4 final {MARK[s['final']]}"
              + (f"  {s['final_file']}" if s["final_file"] else ""))
        for rd in s["rounds"]:
            print(f"    r{rd['round']:02d}  M2 go {MARK[rd['go']]:<8} {rd['change']}")
            for t in rd["takes"]:
                words = f"  \"{t['words']}\"" if t["words"] else ""
                print(f"         {t['take']:<6} {t['op']:<7} M3 {MARK[t['verdict']]:<8} {t['file']}{words}")


def show_status(r):
    rev = r.get("reviewer")
    rev_s = f"   reviewer {'on' if rev else 'off'}" if rev is not None else ""
    ar_s = f"   auto-reroll {'on' if r.get('auto_reroll', True) else 'off'}"
    print(f"{r['project']}  ({r['root']})   autopilot {'on' if r['autopilot'] else 'off'}{ar_s}{rev_s}")
    if r.get("edit_sessions"):
        print(f"  edit sessions open: {', '.join(r['edit_sessions'])}  (do not headless-save edit.blend)")
    if r.get("kind") == "song":
        show_songs(r)
        for j in r["jobs"]:
            print(f"  job {j['id']}  {j['status']}  ({j['by']})")
        print(f"\nnext: {r['next']['action']}\n  why: {r['next']['why']}")
        return
    show_songs(r)
    for g in r["gates"]:
        label = f"cast {g['cast']}" if g["cast"] else g["name"]
        print(f"  {g['checkpoint']} {label:<17} {MARK[g['status']]}")
    scene = None
    for u in r["units"]:
        if u["scene"] != scene:
            scene = u["scene"]
            print(f"\n  scene {scene}" + "".join(f"  {c:<8}" for c in gates.UNIT_ORDER))
        held = r["claims"].get(u["shot"])
        print(f"    {u['id']:<8} {u['route']:<8}" + "".join(f"  {MARK[s['status']]:<8}" for s in u["states"])
              + (f"  claimed by {held['by']}" if held else ""))
        for s in u["states"]:
            if s["detail"]:
                print(f"             {s['checkpoint']}: {s['detail']}")
    if not r["units"]:
        print("  no shots yet (shots/<id>/shot.yaml)")
    for j in r["jobs"]:
        print(f"  job {j['id']}  {j['status']}  ({j['by']})")
    print(f"\nnext: {r['next']['action']}\n  why: {r['next']['why']}")


def show_job(j):
    print(f"{j['id']:<44} {j['status']:<10} {j['by']:<18} {j['queued'][11:16]}"
          + (f"  exit {j['exit']}" if j["exit"] not in (None, 0) else ""))


def show(cmd, r):
    if cmd == "status":
        show_status(r)
    elif cmd in ("jobs",):
        for j in r:
            show_job(j)
        if not r:
            print("no jobs")
    elif cmd in ("job", "cancel"):
        show_job(r)
    elif cmd == "log":
        for x in r:
            files = f"  [{len(x['files'])} files]" if x.get("files") else ""
            print(f"{x['time'][:16]}  {x['checkpoint']:<3} {x['scope']:<14} {x['verdict']:<8} {x['by']:<12} \"{x['note']}\"{files}")
    elif cmd == "approve":
        print(f"logged {r['checkpoint']} {r['scope']} {r['verdict']} by {r['by']} ({len(r['files'])} files)")
    elif cmd == "where":
        show_where(r)
    elif cmd == "review":
        show_review(r)
    elif cmd == "reviewer":
        routing = r.get("routing") or {}
        summary = routing.get("summary")
        if summary:
            vtxt = f"  vision={summary}"
        else:
            act = r.get("active")
            vtxt = f"  vision={act['provider']}/{act['model']}" if isinstance(act, dict) else "  vision=none (gate will hold)"
        print(f"reviewer {'on' if r['reviewer'] else 'off'}{vtxt}")
    elif cmd == "check":
        show_preflight(r)
    elif cmd == "voice":
        print(f"voice pack {r['cast']} -> {r['out']}  ({len(r['files'])} files)")
        for f in r["files"]:
            print(f"  {f}")
    elif cmd == "conform":
        for x in r:
            print(f"{x['unit']}: {x['take']} -> {x['edit']}" if x["edit"] else f"{x['unit']}: no approved take ({x['status']})")
    elif cmd == "book":
        print(r["text"])
        print("book", r["book"])
    elif cmd == "events":
        for e in r:
            extra = " ".join(f"{k}={v}" for k, v in e.items() if k not in ("seq", "time", "kind", "by"))
            print(f"{e['seq']:5d} {e['time'][11:19]} {e['kind']:<14} {e['by']:<18} {extra}")
    elif cmd == "chat":
        if isinstance(r, dict) and "reply" in r:
            print(r["reply"])
            if r.get("actions"):
                print("scene:", ", ".join(a["op"] for a in r["actions"]))
            print("session", r["path"])
        elif isinstance(r, dict) and isinstance(r.get("messages"), list):
            for m in r["messages"]:
                who = m.get("tool") or m["role"]
                print(f"{who}: {m.get('content') or ''}")
        elif isinstance(r, list):
            if r and "name" in r[0] and "id" not in r[0]:
                for m in r:
                    print(m["name"])
            else:
                for s in r:
                    print(f"{s['id']}  {s['messages']} messages  {s['title']}")
                if not r:
                    print("no chat sessions")
        elif isinstance(r, dict) and "id" in r:
            print(f"session {r['id']}  {r['path']}")
    elif cmd == "stop":
        for line in r["stopped"]:
            print(line)
        if r["cancelled"]:
            print("cancelled jobs:", ", ".join(r["cancelled"]))
    elif cmd in ("block", "stills", "takes", "song") and isinstance(r, dict) and "status" in r and "kind" in r:
        show_job(r)
    elif cmd == "song" and isinstance(r, dict):
        for c in r.get("checks", []):
            print(f"  {'ok ' if c['ok'] else 'NO '} {c['check']:<16} {c['detail']}")
        for w in r.get("warnings", []):
            print(f"  warning: {w}")
        for ln in r.get("lines", []):
            print(f"  {ln['syllables']:3d}  [{ln['section']}] {ln['line']}")
        for f in r.get("made", []):
            print(f"made {f}")
        if r.get("note"):
            print(r["note"])
    elif r is not None:
        print(json.dumps(r, indent=1, ensure_ascii=False))


# commands

def cmd_status(p, a):
    return api.status(p, a.shot)


def cmd_approve(p, a):
    return api.approve(p, a.checkpoint, a.scope, a.note, a.file, a.verdict, a.by)


def cmd_log(p, a):
    return api.log(p, a.n)


def cmd_gate(p, a):
    unit = next((u for u in api.units_for(p, a.unit) if u.id == a.unit), None)
    if unit is None:
        raise LookupError(f"no unit {a.unit}")
    gates.require(p, unit, *a.checkpoints)
    return {"unit": unit.id, "open": True, "checkpoints": a.checkpoints}


def cmd_shot(p, a):
    if a.action == "get":
        return api.shot_get(p, a.target)
    if a.key is None or a.value is None:
        raise ValueError("shot set needs <unit> <key> <value>")
    return api.shot_set(p, a.target, a.key, a.value, a.by, a.expect)


def cmd_media(p, a):
    return api.media(p, a.shot)


def cmd_where(p, a):
    return api.where(p, a.target)


def show_where(r):
    print(f"shot {r['shot']}  units {', '.join(r['units'])}  fps {r['fps']}")
    if r.get("claim"):
        note = r["claim"].get("note")
        print(f"  claimed by {r['claim']['by']}" + (f"  — {note}" if note else ""))
    print(f"  {r['fps_note']}")
    print("\nopen these:")
    for e in r["look"]:
        mark = "ok" if e["exists"] else "MISSING"
        print(f"  [{mark}] {e['role']:<16} {e['path']}")
        if e.get("note"):
            print(f"           {e['note']}")
    print("\nhandoff:")
    for k, v in r["handoff"].items():
        print(f"  {k}: {v}")


def cmd_reviewer(p, a):
    if a.state is not None:
        api.reviewer(p, a.state == "on", a.by)
    think = None if getattr(a, "think", None) is None else (a.think == "on")
    av = None if getattr(a, "agent_vision", None) is None else (a.agent_vision == "on")
    api_cfg = {
        k: v for k, v in (
            ("provider", getattr(a, "api_provider", None)),
            ("model", getattr(a, "api_model", None)),
            ("url", getattr(a, "api_url", None)),
            ("api_key_env", getattr(a, "api_key_env_tier", None)),
        ) if v is not None
    } or None
    local_cfg = {
        k: v for k, v in (
            ("model", getattr(a, "local_model", None)),
            ("url", getattr(a, "local_url", None)),
        ) if v is not None
    } or None
    return api.reviewer_config(
        p,
        provider=getattr(a, "provider", None),
        model=getattr(a, "model", None),
        url=getattr(a, "url", None),
        api_key_env=getattr(a, "api_key_env", None),
        think=think,
        agent_vision=av,
        agent_model=getattr(a, "agent_model", None),
        api=api_cfg,
        local=local_cfg,
        reset=bool(getattr(a, "reset", False)),
        by=a.by,
    )


def _load_verdict_arg(raw: str):
    text = raw.strip()
    if text.startswith("@"):
        text = Path(text[1:]).read_text(encoding="utf-8")
    elif not text.startswith(("{", "[")) and Path(text).is_file():
        text = Path(text).read_text(encoding="utf-8")
    return json.loads(text)


def cmd_review(p, a):
    if getattr(a, "hold", None):
        defects = list(getattr(a, "defect", None) or [])
        if not defects:
            raise ValueError("--hold requires at least one --defect '<reason>' (>=10 chars)")
        payload = [{"file": a.hold, "hold": True, "defects": defects}]
        return api.review_verdict(p, a.shot, payload, by=a.by, model=getattr(a, "model", None))
    if getattr(a, "verdict", None):
        payload = _load_verdict_arg(a.verdict)
        return api.review_verdict(p, a.shot, payload, by=a.by, model=getattr(a, "model", None))
    vision = None if getattr(a, "vision", "auto") == "auto" else (a.vision == "on")
    av = True if getattr(a, "agent_vision", False) else None
    return api.review(
        p,
        a.shot,
        present=bool(getattr(a, "present", False)),
        vision=vision,
        provider=getattr(a, "provider", None),
        model=getattr(a, "model", None),
        quarantine=bool(getattr(a, "quarantine", False)),
        caller=a.by,
        agent_vision=av,
    )


def cmd_check(p, a):
    return api.preflight(p, a.shot)


def cmd_propose(p, a):
    patch = None
    raw_patch = getattr(a, "patch", None)
    if raw_patch:
        patch = json.loads(Path(raw_patch[1:]).read_text(encoding="utf-8")) if raw_patch.startswith("@") else json.loads(raw_patch)
    return api.propose(
        p, a.kind, a.summary,
        target=getattr(a, "target", "") or "",
        shot=getattr(a, "shot", None),
        evidence=getattr(a, "evidence", None) or None,
        patch=patch,
        by=a.by,
    )


def cmd_proposals(p, a):
    if getattr(a, "apply_id", None):
        return api.proposal_apply(
            p, a.apply_id,
            note=getattr(a, "note", "") or "",
            by=a.by,
        )
    if getattr(a, "resolve_id", None):
        return api.proposal_resolve(
            p, a.resolve_id, a.resolve_status,
            note=getattr(a, "note", "") or "",
            by=a.by,
        )
    return api.proposals(p, status=getattr(a, "status", None))


def cmd_skills(p, a):
    if getattr(a, "name", None):
        res = api.skill_get(a.name)
        if not a.json:
            print(res["content"])
            return None
        return res
    return api.skills_list()


def show_preflight(r):
    retro_flag = "  [RETROSPECTIVE REQUIRED]" if r.get("retrospective_required") else ""
    print(f"preflight {r['shot']}  {'OK' if r['ok'] else 'ERRORS'}{retro_flag}")
    for u in r.get("units") or []:
        retro = u.get("retrospective") or {}
        print(f"  unit {u['unit']}  cast={u['cast']}  face_visible={u['face_visible']}  hold_streak={retro.get('hold_streak', 0)}")
        for sp in u.get("stills") or []:
            pics = ", ".join(f"{pic['slot']}={pic['path']}{'' if pic['exists'] else ' (MISSING)'}" for pic in sp["pictures"])
            print(f"    still.{sp['state']} [{sp['route']}]: {pics}")
            smp = sp.get("sampler") or {}
            if smp:
                print(
                    f"      sampler: workflow={smp.get('workflow')}  steps={smp.get('steps')}  cfg={smp.get('cfg')}  "
                    f"denoise={smp.get('denoise')}  lightning={smp.get('lightning')}  prompt_words={sp.get('prompt_words')}"
                )
                if smp.get("negative_prompt"):
                    print(f"      negative: {smp['negative_prompt'][:120]}")
            exp = sp.get("exposure_check")
            if exp:
                print(
                    f"      exposure: board={exp['board_rgb_mean']} vs ref={exp['still_ref_rgb_mean']} "
                    f"(luma_delta={exp['luma_delta']:+.1f}, warmth_delta={exp['warmth_delta']:+.1f})"
                )
            if sp.get("subject_pass"):
                sub = sp["subject_pass"]
                print(f"      subject_pass: ref={sub['cast_ref']}  box={sub['spec'].get('box', 'matte')}  crop={sub['spec'].get('crop', 'auto')}")
    for e in r.get("errors") or []:
        print(f"  [ERROR] {e}")
    for w in r.get("warnings") or []:
        print(f"  [WARN]  {w}")
    for n in r.get("open_director_notes") or []:
        print(f"  [OPEN {n.get('checkpoint')} {n.get('verdict')}] {n['note']}")


def show_review(r):
    print(f"shot {r['shot']}  review {r['status']}  may_present={r.get('may_present')}  "
          f"action={r.get('action')}  (may_approve={r['may_approve']})")
    print(f"  {r['note']}")
    if r.get("fix_hint"):
        print(f"  fix_hint: {r['fix_hint']}")
    if r.get("action") == "inspect_required":
        print("  COOKER AGENT REVIEW REQUIRED: inspect candidate images below at full resolution, then run "
              f"`cooker review {r['shot']} --verdict <json|@file>`")
        for req in r.get("agent_review_requests") or []:
            print(f"  inspect {req['file']}:")
            for im in req.get("images") or []:
                print(f"           [{im['role']}] {im['abs_path']}")
    elif r.get("may_present") is False:
        print("  COOKER HOLD: do not present; apply fix_hint then cooker stills/takes (no paste-patch)")
    elif r.get("show"):
        print(f"  COOKER SHOW: {', '.join(r['show'])}")
        if r.get("sheet"):
            print(f"  sheet: {r['sheet']}")
    for f in r["findings"]:
        print(f"  [{f['status']}] {f['objective']}")
        for e in f.get("evidence") or []:
            print(f"           {e}")
        if f.get("note"):
            print(f"           {f['note']}")
    for c in r.get("candidates") or []:
        print(f"  candidate [{c.get('status')}] {c.get('file')}  mad={c.get('board_mad')}")
        for i in c.get("issues") or []:
            print(f"           {i}")


def cmd_voice(p, a):
    if a.voice_cmd != "pack":
        raise ValueError("voice actions: pack")
    return api.voice_pack(p, a.cast, a.out)


def cmd_book(p, a):
    from . import book
    from .runtime import Runtime
    units = api.units_for(p, a.shot)
    Runtime(p).check(a.by, "write prompt books", units[0].shot)
    path = book.write(p, units)
    return {"book": p.rel(path), "text": path.read_text(encoding="utf-8")}


def cmd_conform(p, a):
    return api.conform(p, a.shot, a.by)


def cmd_cut(p, a):
    res = api.cut(p, render=bool(a.render), excerpt=a.excerpt, out=a.out, audio=getattr(a, "audio", None), by=a.by)
    if not a.json:
        print(f"cut: {res['edit_blend']} ({len(res['strips'])} strip(s))")
        if res.get("rendered"):
            print(f"rendered: {res['rendered']}")
    return res


def cmd_score(p, a):
    seeds = [int(s) for s in a.seeds.split(",") if s.strip()] if a.seeds else None
    res = api.score(
        p, tags=a.tags, duration=a.duration, seeds=seeds, name=a.name,
        lyrics=a.lyrics, bpm=a.bpm, keyscale=a.keyscale, steps=a.steps, by=a.by,
    )
    if not a.json:
        for f in res["files"]:
            print(f"score: {f}")
    return res


def cmd_deliver(p, a):
    res = api.deliver(
        p, input_path=a.input, audio=a.audio, out=a.out,
        grain=a.grain, upscale=a.upscale, target_lufs=a.target_lufs, true_peak=a.true_peak, crf=a.crf, by=a.by,
    )
    if not a.json:
        print(f"delivered: {res['output']}")
        ld = res.get("loudness")
        if ld:
            print(f"loudness: I={ld['integrated_lufs']} LUFS, LRA={ld['lra_lu']} LU, TP={ld['true_peak_dbfs']} dBFS")
    return res


def do_block(p, a):
    from . import blocking, sheets
    units = api.units_for(p, a.shot)
    req_passes = [x.strip() for x in a.passes.split(",") if x.strip()]
    render_passes = list(req_passes)
    if "preview" in render_passes and any(u.cast for u in units) and "matte" not in render_passes:
        render_passes.append("matte")
    made = blocking.render(p, units, render_passes, force=bool(getattr(a, "force", False)))
    for path in made:
        print(path, flush=True)
    rows = []
    for u in units:
        cells = [(m, f"{u.id} {Path(m).name[len(u.id) + 1:-4].replace('_', ' ')}") for m in made
                 if Path(m).name.startswith(u.id + "_")
                 and any(m.endswith(f"_{rp}.png") for rp in req_passes)]
        rows.append((f"{u.id}  {u.data.get('framing', '')}  ({u.data.get('duration', '?')} s)", cells))
    sheet = units[0].folder / "board" / f"{units[0].shot}_board.png"
    sheets.grid(rows, sheet, title=f"{units[0].shot}  {units[0].parent.get('beat', '').strip()[:110]}", cell_w=480)
    print("sheet", sheet, flush=True)
    return {"frames": [p.rel(m) for m in made], "sheet": p.rel(sheet)}


def do_stills(p, a):
    from . import stills
    units = api.units_for(p, a.shot)
    sheet, index, report = stills.run(p, units, api.seed_list(a.seeds), sheet_only=a.sheet_only)
    for n, path in index.items():
        print(f"{n:3d}  {path}", flush=True)
    sheet_rel = p.rel(sheet) if sheet and sheet.is_file() else None
    if sheet_rel:
        print("sheet", sheet, flush=True)
    out = {"candidates": {str(n): path for n, path in index.items()}, "sheet": sheet_rel} | _void()
    if report:
        out["review"] = {
            "may_present": report.get("may_present"),
            "action": report.get("action"),
            "fix_hint": report.get("fix_hint"),
            "show": report.get("show") or [],
            "quarantined": report.get("quarantined") or [],
        }
    return out


def _void():
    from . import guards
    return {"void": guards.void_note()} if guards.voided else {}


def do_takes(p, a):
    from . import takes
    units = api.units_for(p, a.shot)
    seeds = api.seed_list(a.seeds) if a.seeds else None
    made, sheet, report = takes.run(p, units, seeds)
    sheet_rel = p.rel(sheet) if sheet and sheet.is_file() else None
    if sheet_rel:
        print("sheet", sheet, flush=True)
    out = {"takes": [p.rel(v) for v in made], "sheet": sheet_rel} | _void()
    if report:
        out["review"] = {
            "may_present": report.get("may_present"),
            "action": report.get("action"),
            "fix_hint": report.get("fix_hint"),
            "show": report.get("show") or [],
            "quarantined": report.get("quarantined") or [],
        }
    return out


DIRECT = {"block": do_block, "stills": do_stills, "takes": do_takes}


def job_args(a):
    if a.cmd == "block":
        return ["--passes", a.passes] + (["--force"] if getattr(a, "force", False) else [])
    if a.cmd == "stills":
        return ["--seeds", a.seeds] + (["--sheet-only"] if a.sheet_only else [])
    return ["--seeds", a.seeds] if a.seeds else []


def cmd_generate(p, a):
    if in_worker():
        result = DIRECT[a.cmd](p, a)
        if os.environ.get("COOKER_RESULT"):
            with open(os.environ["COOKER_RESULT"], "w", encoding="utf-8", newline="\n") as f:
                json.dump(result, f, ensure_ascii=False)
        return result
    return _follow(p, a, api.submit(p, a.cmd, a.shot, job_args(a), a.by))


def _follow(p, a, job):
    if a.detach:
        return job
    if not a.json:
        print(f"queued {job['id']} (Ctrl-C stops following; the job keeps running; `cooker cancel {job['id']}`)", flush=True)
    from .runtime import Runtime
    job = jobs.wait(Runtime(p), job["id"], follow=None if a.json else lambda t: print(t, end="", flush=True))
    if job["status"] != "done":
        e = RuntimeError(f"job {job['id']} {job['status']} (exit {job['exit']}); log: {job['log']}")
        e.exit_code = job["exit"] if job["exit"] in (2, 3, 4) else 1
        raise e
    # Surface present-gate hold after stills/takes so drivers cannot miss COOKER HOLD in the log.
    result = job.get("result") if isinstance(job.get("result"), dict) else None
    rev = (result or {}).get("review") if result else None
    if not rev and a.cmd in ("stills", "takes"):
        try:
            from . import review as review_mod
            path = p.root / ".media-cooker" / "reviews" / f"{a.shot}.json"
            if path.is_file():
                rev = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            rev = None
    if isinstance(rev, dict) and rev.get("may_present") is False:
        if rev.get("action") == "inspect_required":
            e = RuntimeError(
                f"COOKER AGENT REVIEW REQUIRED {a.shot}: may_present=false — inspect candidate(s) at full resolution "
                f"and submit structured verdict via `cooker review {a.shot} --verdict <json|@file>`"
            )
            e.exit_code = 6
            raise e
        e = RuntimeError(
            f"COOKER HOLD {a.shot}: may_present=false — do not present the sheet; "
            f"fix_hint={rev.get('fix_hint')!r}"
        )
        e.exit_code = 5
        raise e
    return job


def cmd_song(p, a):
    from . import songs
    opts = {name: getattr(a, name, None) for name in songs.ACTIONS[a.action][1]}
    is_job = songs.ACTIONS[a.action][0]
    if is_job and in_worker():
        result = songs.run(p, a.action, a.song, a.by, **opts)
        if os.environ.get("COOKER_RESULT"):
            with open(os.environ["COOKER_RESULT"], "w", encoding="utf-8", newline="\n") as f:
                json.dump(result, f, ensure_ascii=False)
        return result
    result = api.song(p, a.action, a.song, a.by, **opts)
    return _follow(p, a, result) if is_job else result


def cmd_dataset(p, a):
    from . import datasets
    return api.dataset(p, a.action, a.name, a.by, **{o: getattr(a, o, None) for o in datasets.ACTIONS[a.action][0]})


def cmd_fx(p, a):
    keys = ("take", "region", "mask", "gain", "threshold") if a.effect == "glow" else ("ref", "start", "frames", "fps",
                                                                                       "mirror")
    return api.fx(p, a.effect, a.unit, a.by, **{k: getattr(a, k) for k in keys})


def cmd_new(p, a):
    from .project import create
    return create(a.folder, a.kind, a.name)


def cmd_claim(p, a):
    return api.claim(p, a.shot, a.by, note=getattr(a, "note", None))


def cmd_release(p, a):
    return api.release(p, a.shot, a.by)


def cmd_autopilot(p, a):
    on = None if a.state is None else a.state == "on"
    return {"autopilot": api.autopilot(p, on, a.by)}


def cmd_auto_reroll(p, a):
    on = None if a.state is None else a.state == "on"
    return {"auto_reroll": api.auto_reroll(p, on, a.by)}


def cmd_jobs(p, a):
    return api.jobs_list(p, active_only=not a.all)


def cmd_job(p, a):
    j = api.job(p, a.id)
    if a.wait:
        from .runtime import Runtime
        j = jobs.wait(Runtime(p), a.id, follow=None if a.json else lambda t: print(t, end="", flush=True))
    return j


def cmd_cancel(p, a):
    return api.cancel(p, a.id, a.by)


def cmd_stop(p, a):
    if p is None:
        return {"cancelled": [], "stopped": stop.everything()}
    return api.stop(p, a.by)


def cmd_events(p, a):
    return api.events(p, a.since)


def cmd_worker(p, a):
    return {"worker": jobs.work(p)}


def cmd_mcp(p, a):
    from . import mcp_server
    if a.as_given:
        os.environ["COOKER_ACTOR"] = a.by
    mcp_server.run(str(p.root) if p is not None else a.project)


def cmd_files(p, a):
    items = api.files(p, a.shot, stage=a.stage)
    if not a.json:
        for it in items:
            mark = " " if it.get("exists") else " (missing)"
            extra = " [CUSTOM]" if it.get("custom") else ""
            print(f"  {it['stage']:7s} {it['label']:26s} {it['path']}{mark}{extra}")
    return items


def cmd_workflow(p, a):
    enable = True if a.use else (False if a.reset else None)
    res = api.workflow(p, a.shot, a.kind, enable=enable, overwrite=a.overwrite)
    if not a.json:
        rows = res if isinstance(res, list) else [res]
        for r in rows:
            mode = "CUSTOM OVERRIDE ON" if r.get("custom") else "default adapter"
            print(f"  {r['unit']} {r['kind']}: {r['path']}  [{mode}]")
            if r.get("comfy_copy"):
                print(f"    ComfyUI copy: {r['comfy_copy']}")
    return res


def cmd_resume(p, a):
    res = api.resume(p, a.shot, by=a.by, release=not a.keep_claim, dirty_board=a.dirty_board)
    if not a.json:
        print(f"resumed {res['shot']}: claim_released={res['claim_released']} dirty_board={res['dirty_board']}")
        if res["changed_checkpoints"]:
            print(f"  changed: {', '.join(res['changed_checkpoints'])}")
        if res["custom_workflows"]:
            labels = [f"{w['unit']}:{w['kind']}" if isinstance(w, dict) else str(w) for w in res["custom_workflows"]]
            print(f"  custom workflows: {', '.join(labels)}")
        nxt = res.get("next") or {}
        if nxt.get("do"):
            print(f"  next: {nxt['do']}")
    return res


def cmd_chat(p, a):
    from . import chat
    if a.chat_cmd == "sessions":
        return chat.sessions(p)
    if a.chat_cmd == "new":
        return chat.new_session(p, a.title, a.from_session)
    if a.chat_cmd == "show":
        return chat.show(p, a.session)
    if a.chat_cmd == "rename":
        return chat.rename(p, a.session, a.title)
    if a.chat_cmd == "models":
        return chat.models(p)
    return chat.send(p, a.text, a.session, a.by, a.model, a.shot, getattr(a, "scene", None))


def parser():
    p = argparse.ArgumentParser(prog="cooker", description="Media Cooker — The Generative Media Kit")
    p.add_argument("--project", help="project folder (default: COOKER_PROJECT, or the nearest project.yaml)")
    p.add_argument("--json", action="store_true", help="print one JSON document")
    p.add_argument("--as", dest="by", default=None,
                   help="who is acting: director, director (studio), agent:<name> (default: COOKER_ACTOR, or director on a TTY, else agent:cli)")
    sub = p.add_subparsers(dest="cmd", required=True)

    def cmd(name, fn, help):
        s = sub.add_parser(name, help=help)
        s.set_defaults(fn=fn)
        return s

    s = cmd("status", cmd_status, "checkpoint states, claims, jobs, and the next action with why")
    s.add_argument("shot", nargs="?")

    s = cmd("approve", cmd_approve, "record a director decision, verbatim")
    s.add_argument("checkpoint", help="C1..C8, M1..M4 for songs, D1 for dataset images")
    s.add_argument("scope", help="project | cast:NAME | scene:N | shot:ID | song:ID | song:ID/rNN | dataset:NAME/bNN")
    s.add_argument("--note", required=True, help="the director's words, verbatim")
    s.add_argument("--file", action="append", default=[], help="an approved file (repeat)")
    s.add_argument("--verdict", choices=("approved", "rejected", "note"), default="approved")

    s = cmd("log", cmd_log, "the latest decisions")
    s.add_argument("-n", type=int, default=20)

    s = cmd("gate", cmd_gate, "exit 2 unless the unit has these checkpoints approved")
    s.add_argument("unit")
    s.add_argument("checkpoints", nargs="+")

    s = cmd("shot", cmd_shot, "read a shot card, or set one value in it (comments and layout kept)")
    s.add_argument("action", choices=("get", "set"))
    s.add_argument("target", help="shot or unit")
    s.add_argument("key", nargs="?", help="dotted, relative to the unit: take.prompt, camera.lens")
    s.add_argument("value", nargs="?", help="YAML: 0.7, [1, 2], 'text'")
    s.add_argument("--expect", help="hash from shot get; refuse (exit 4) if the card changed since")

    s = cmd("media", cmd_media, "a shot's board frames, still candidates and takes, with what is approved")
    s.add_argument("shot")
    s = cmd("where", cmd_where, "paths to open for manual work on a shot, unit, still, or take")
    s.add_argument("target", help="shot id, unit id, or media filename")

    s = cmd("block", cmd_generate, "job: grey blocking and lit preview frames from each unit's camera, plus a board sheet")
    s.add_argument("shot")
    s.add_argument("--passes", default="grey,preview")
    s.add_argument("--force", action="store_true", help="allow overwriting an already-approved C4 board (archived in _history/)")
    s = cmd("check", cmd_check, "pre-flight audit of a shot's image stack, assembled prompt, traps, and open director flags")
    s.add_argument("shot")
    s = cmd("stills", cmd_generate, "job: start-frame candidates from each unit's lit blocking frame, plus a numbered sheet")
    s.add_argument("shot")
    s.add_argument("--seeds", default="1,2,3,4")
    s.add_argument("--sheet-only", action="store_true", help="rebuild the sheet from candidates already made")
    s = cmd("takes", cmd_generate, "job: run a shot's prompt book (after C6) and make a contact sheet of the takes")
    s.add_argument("shot")
    s.add_argument("--seeds", help="override the book's seeds, e.g. 5,6")
    for name in DIRECT:
        sub.choices[name].add_argument("--detach", action="store_true", help="queue and return the job at once")

    s = cmd("book", cmd_book, "write the prompt book for a shot (C6) with the GPU time it will cost")
    s.add_argument("shot")
    s = cmd("conform", cmd_conform, "copy each unit's approved take to its fixed edit path")
    s.add_argument("shot")
    s = cmd("cut", cmd_cut, "build edit.blend from conformed strips and optionally render a C8 excerpt or full cut")
    s.add_argument("--render", action="store_true", help="render the cut to MP4 after building edit.blend")
    s.add_argument("--excerpt", type=float, help="render only the first N seconds of the cut (e.g. 30)")
    s.add_argument("--audio", help="optional score WAV path to lay on VSE audio channel 1")
    s.add_argument("--out", help="custom output MP4 path when --render is set")
    s = cmd("score", cmd_score, "generate instrumental film score candidates via ACE-Step 1.5 turbo (ComfyUI)")
    s.add_argument("--tags", "--prompt", dest="tags", help="musical style/instrumentation tags")
    s.add_argument("--duration", type=float, help="score length in seconds (default 30)")
    s.add_argument("--seeds", help="comma-separated seeds, e.g. 1,2,3 (max 4)")
    s.add_argument("--name", default="score", help="output filename stem under music/")
    s.add_argument("--lyrics", help="optional lyrics (default: [instrumental])")
    s.add_argument("--bpm", type=int, help="optional tempo in BPM")
    s.add_argument("--keyscale", help="optional musical key/scale")
    s.add_argument("--steps", type=int, help="sampling steps (default 8 for turbo)")
    s = cmd("deliver", cmd_deliver, "master a rendered cut with optional grain, upscale, and EBU R128 loudness check")
    s.add_argument("--input", help="input cut MP4 (default: edit/<edit>_cut.mp4)")
    s.add_argument("--audio", help="optional WAV score/mix to mux into the master")
    s.add_argument("--out", help="output master MP4 path")
    s.add_argument("--grain", type=int, default=6, help="temporal film grain strength (0 to disable, default 6)")
    s.add_argument("--upscale", type=float, default=1.0, help="Lanczos scale factor before grain (e.g. 2)")
    s.add_argument("--target-lufs", type=float, default=-16.0, help="integrated loudness target in LUFS (default -16)")
    s.add_argument("--true-peak", type=float, default=-1.0, help="true peak ceiling in dBTP (default -1)")
    s.add_argument("--crf", type=int, default=17, help="H.264 CRF quality (default 17)")

    s = cmd("claim", cmd_claim, "drive a shot yourself; agents cannot change a shot the director has claimed")
    s.add_argument("shot")
    s.add_argument("--note", help="what you are doing by hand (shown in status/where)")
    s = cmd("release", cmd_release, "give a claimed shot back")
    s.add_argument("shot")
    s = cmd("autopilot", cmd_autopilot, "show, or turn on or off, whether agents may run jobs and edit shots")
    s.add_argument("state", nargs="?", choices=("on", "off"))
    s = cmd("auto-reroll", cmd_auto_reroll, "show, or turn on or off, autonomous agent re-rolls (max 2) on review holds")
    s.add_argument("state", nargs="?", choices=("on", "off"))
    s = cmd("reviewer", cmd_reviewer, "show, toggle (default on, director-only), or configure the reviewer's vision routing/model")
    s.add_argument("state", nargs="?", choices=("on", "off"))
    s.add_argument("--provider", choices=("auto", "agent", "ollama", "openai", "anthropic", "gemini"),
                   help="vision routing/backend (auto = steering agent -> API -> local Ollama)")
    s.add_argument("--model", help="vision model name for the selected provider")
    s.add_argument("--url", help="custom API base URL (e.g. Ollama or OpenAI-compatible server)")
    s.add_argument("--api-key-env", dest="api_key_env", help="env var holding the API key for remote providers")
    s.add_argument("--think", choices=("on", "off"), help="Ollama reasoning mode for the reviewer")
    s.add_argument("--agent-vision", dest="agent_vision", choices=("on", "off"),
                   help="enable/disable steering vision-capable agent review in auto mode")
    s.add_argument("--agent-model", dest="agent_model", help="label for the steering agent's vision model")
    s.add_argument("--api-provider", dest="api_provider", choices=("openai", "anthropic", "gemini"),
                   help="API fallback tier provider for auto mode")
    s.add_argument("--api-model", dest="api_model", help="API fallback tier model for auto mode")
    s.add_argument("--api-url", dest="api_url", help="API fallback tier base URL")
    s.add_argument("--api-tier-key-env", dest="api_key_env_tier", help="API fallback tier key env var")
    s.add_argument("--local-model", dest="local_model", help="local Ollama fallback model for auto mode")
    s.add_argument("--local-url", dest="local_url", help="local Ollama fallback URL for auto mode")
    s.add_argument("--reset", action="store_true", help="clear runtime reviewer override and fall back to project.yaml")
    s = cmd("review", cmd_review, "check a shot against stated objectives / fail-closed present gate; never approves")
    s.add_argument("shot")
    s.add_argument("--present", action="store_true",
                   help="fail-closed pre-present gate: provenance + heuristics + vision; sets may_present")
    s.add_argument("--vision", choices=("auto", "on", "off"), default="auto",
                   help="with --present: auto/on require vision (fail closed); off skips vision explicitly")
    s.add_argument("--provider", choices=("auto", "agent", "ollama", "openai", "anthropic", "gemini"),
                   help="override vision provider for this check")
    s.add_argument("--model", help="override vision model for this check")
    s.add_argument("--agent-vision", dest="agent_vision", action="store_true",
                   help="declare that the steering agent has vision for this check")
    s.add_argument("--verdict", help="submit steering-agent vision verdict JSON (inline JSON string, file path, or @file)")
    s.add_argument("--hold", help="compact fail-closed hold for one candidate (seed shorthand like s105 or path)")
    s.add_argument("--defect", action="append", default=[], help="concrete defect reason for --hold (repeatable)")
    s.add_argument("--quarantine", action="store_true", help="move failing candidates into _failed_gate/")

    s = cmd("propose", cmd_propose, "record a baseline/harness improvement proposal without mutating locked config mid-shot")
    s.add_argument("kind", choices=("primitive", "harness_primitive", "skill", "metaprompt", "recipe", "canon"))
    s.add_argument("summary", help="what should change and why (>=10 chars)")
    s.add_argument("--target", default="", help="target recipe/skill/module path or name")
    s.add_argument("--shot", help="shot that surfaced the need")
    s.add_argument("--evidence", action="append", default=[], help="evidence artifact or metric (repeatable)")
    s.add_argument("--patch", help="optional structured JSON patch (inline JSON or @file) for one-click director apply")

    s = cmd("proposals", cmd_proposals, "list, apply, or resolve baseline/harness proposals (.media-cooker/proposals.jsonl)")
    s.add_argument("--status", choices=("open", "accepted", "deferred", "dismissed", "rejected"))
    s.add_argument("--apply", dest="apply_id", help="proposal id to approve, apply structured patch, and re-stamp locks (director-only)")
    s.add_argument("--resolve", dest="resolve_id", help="proposal id to resolve (director-only)")
    s.add_argument("--to", dest="resolve_status", default="accepted",
                   choices=("accepted", "deferred", "dismissed", "rejected"))
    s.add_argument("--note", default="", help="director resolution note")

    s = cmd("skills", cmd_skills, "list or print built-in Media Cooker procedural skills")
    s.add_argument("name", nargs="?", help="skill name (e.g. film-pipeline, cooker-diagnose, cooker-retrospective)")
    s = cmd("voice", cmd_voice, "voice reference kits for a cast member")
    voice_sub = s.add_subparsers(dest="voice_cmd", required=True)
    vp = voice_sub.add_parser("pack", help="copy casting/<cast>/voice refs into a reusable kit")
    vp.add_argument("cast", help="cast member name")
    vp.add_argument("--out", help="destination folder (default casting/<cast>/voice_pack)")

    s = cmd("jobs", cmd_jobs, "the job queue (active jobs; --all for history)")
    s.add_argument("--all", action="store_true")
    s = cmd("job", cmd_job, "one job; --wait follows it to the end")
    s.add_argument("id")
    s.add_argument("--wait", action="store_true")
    s = cmd("cancel", cmd_cancel, "cancel a queued or running job")
    s.add_argument("id")
    cmd("stop", cmd_stop, "cancel every job, ComfyUI's queue and running job, and background Blender renders")
    s = cmd("events", cmd_events, "what happened since event number N")
    s.add_argument("--since", type=int, default=0)
    cmd("worker", cmd_worker, "run the job queue (started automatically by the first job)")
    cmd("mcp", cmd_mcp, "serve the kit over MCP (stdio) for agents; actor COOKER_ACTOR or agent:mcp")

    s = cmd("new", cmd_new, "make a project folder with a project.yaml (song, music_video, film, or video)")
    s.add_argument("folder")
    s.add_argument("--kind", choices=("song", "music_video", "film", "video"), default="song")
    s.add_argument("--name")

    from .songs import ACTIONS
    s = cmd("song", cmd_song, "songs with YuE2: brief M1, rounds of up to 4 takes (go M2, verdicts M3), final M4")
    song_sub = s.add_subparsers(dest="action", required=True)
    helps = {"new": "a song folder with song.yaml and lyrics.txt", "check": "advice on the style tags and lyrics",
             "doctor": "what the song tools need, checked read-only (ComfyUI, YuE2 nodes, models, DAWs)",
             "transcribe": "job: the song's references as ABC scores", "plan": "job: plan the round's scores",
             "round": "open the next round, naming its one change", "tempo": "a copy of a score at a new BPM",
             "render": "job: render a take from a saved score", "retake": "job: Edit Track retake of bars of a take",
             "words": "job: Edit Track new words on bars of a take", "stems": "job: the voice of a take, separated",
             "lift": "raise the picked take's voice with its own stem", "archive": "job: keep the picked take, "
             "its stems, score and lineage in final/", "barmap": "bar and section times of the final take",
             "session": "job: the final take's stems as a DAW session (blender or lmms); --render mixes it"}
    for action, (is_job, opts) in ACTIONS.items():
        a = song_sub.add_parser(action, help=helps[action])
        a.add_argument("song", nargs="?" if action == "doctor" else None)
        for name, kind in opts.items():
            if kind is bool:
                a.add_argument("--" + name, action="store_true")
            elif kind is list:
                a.add_argument("--" + name, action="append")
            else:
                a.add_argument("--" + name, type=kind)
        if is_job:
            a.add_argument("--detach", action="store_true", help="queue and return the job at once")

    from . import datasets
    s = cmd("dataset", cmd_dataset, "a LoRA dataset: screened batches (D1), rejected/, contact sheets, export")
    ds_sub = s.add_subparsers(dest="action", required=True)
    for action, (opts, help_) in datasets.ACTIONS.items():
        a = ds_sub.add_parser(action, help=help_)
        a.add_argument("name")
        for name, required in opts.items():
            a.add_argument("--" + name, required=required)

    s = cmd("fx", cmd_fx, "beat effects for a music video, from the song's bar map")
    fx_sub = s.add_subparsers(dest="effect", required=True)
    a = fx_sub.add_parser("glow", help="pulse bright line work on the beats, on a unit's approved take")
    a.add_argument("unit")
    a.add_argument("--take", help="default: the unit's C7-approved take")
    a.add_argument("--region", choices=("frame", "chest"), default="frame")
    a.add_argument("--mask", help="a mask image: glow only inside its white part")
    a.add_argument("--gain", type=float)
    a.add_argument("--threshold", type=int, help="brightness (0-255) that counts as line work; default 120")
    a = fx_sub.add_parser("warp", help="retime reference footage so its movement accents land on the beats")
    a.add_argument("unit")
    a.add_argument("--ref", required=True, help="reference video in the project")
    a.add_argument("--start", type=float, required=True, help="second of the reference where the phrase starts")
    a.add_argument("--frames", type=int)
    a.add_argument("--fps", type=int)
    a.add_argument("--mirror", action="store_true")

    s = cmd("files", cmd_files, "list editable source and artifact files for a shot by stage (C4–C7)")
    s.add_argument("shot")
    s.add_argument("--stage", choices=("C4", "C5", "C6", "C7", "project"))

    s = cmd("workflow", cmd_workflow, "export or toggle a custom ComfyUI workflow JSON for manual editing")
    s.add_argument("shot")
    s.add_argument("kind", choices=("still", "take"))
    s.add_argument("--use", action="store_true", help="enable the exported workflow JSON as the active override")
    s.add_argument("--reset", action="store_true", help="disable custom override and revert to built-in adapter")
    s.add_argument("--overwrite", action="store_true", help="re-export default workflow JSON, overwriting edits")

    s = cmd("resume", cmd_resume, "re-sync pipeline state after manual edits in Blender, ComfyUI, or external tools")
    s.add_argument("shot")
    s.add_argument("--keep-claim", action="store_true", help="do not release the director's claim on this shot")
    s.add_argument("--dirty-board", action="store_true", help="mark C4 blocking passes stale so they re-render")

    s = cmd("chat", cmd_chat, "talk to a local Ollama model; the thread is saved under .media-cooker/chat/")
    chat_sub = s.add_subparsers(dest="chat_cmd", required=True)
    chat_sub.add_parser("sessions", help="list saved threads")
    chat_sub.add_parser("models", help="models installed in the project's Ollama")
    n = chat_sub.add_parser("new", help="start a thread, optionally copying an older one")
    n.add_argument("--title")
    n.add_argument("--from", dest="from_session", help="copy this session's messages into the new one")
    sh = chat_sub.add_parser("show", help="print one thread")
    sh.add_argument("session")
    rn = chat_sub.add_parser("rename", help="name a thread; the id stays the same")
    rn.add_argument("session")
    rn.add_argument("--title", required=True)
    sd = chat_sub.add_parser("send", help="append a message, run tools, and save the thread")
    sd.add_argument("--text", required=True)
    sd.add_argument("--session", help="continue this thread; omitted: start a new one")
    sd.add_argument("--model", help="override ollama.model")
    sd.add_argument("--shot", help="shot selected in the menu; a shot named in the message wins")
    sd.add_argument("--scene", help="JSON snapshot of the open Blender scene, written by the Studio chat")
    return p


def main(argv=None):
    a = parser().parse_args(argv)
    a.as_given = a.by is not None
    if a.by is None:
        from .runtime import actor_default
        a.by = actor_default()
    if not hasattr(a, "detach"):
        a.detach = False
    try:
        from .runtime import is_agent_shell_env, is_direct_director
        if a.as_given and is_direct_director(a.by) and is_agent_shell_env():
            raise ClaimError(
                "agent shell sessions cannot impersonate --as director; use Media Cooker MCP tools "
                "(propose / shot_set / submit) and ask the human director to approve baseline or checkpoint gates"
            )
        try:
            p = None if a.cmd in ("new", "skills") else find(a.project)
        except ProjectError:
            if a.cmd not in ("stop", "mcp"):
                raise
            p = None
        result = a.fn(p, a)
    except KeyboardInterrupt:
        return 130
    except Exception as e:
        code = getattr(e, "exit_code", None) or next((c for t, c in CODES if isinstance(e, t)), 1)
        if not isinstance(e, (ProjectError, LookupError, ValueError, FileNotFoundError, RuntimeError, gates.GateError,
                              ClaimError, api.ConflictError)):
            raise
        if a.json:
            print(json.dumps({"ok": False, "error": str(e), "code": code}, ensure_ascii=False))
        else:
            print(f"cooker: {e}", file=sys.stderr)
        return code
    if a.json:
        print(json.dumps({"ok": True, "result": result}, ensure_ascii=False, default=str))
    elif not (in_worker() and (a.cmd in DIRECT or a.cmd == "song")):
        show(a.cmd, result)
    return 0
