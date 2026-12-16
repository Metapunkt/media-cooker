"""IDE-agnostic localhost director approval UI for Media Cooker proposals (ADR 0008).

Bound strictly to 127.0.0.1 on an ephemeral port using Python's stdlib `http.server`.
MCP servers and CLI sessions can issue a single-use approval link (`approval_url`) that
works identically in Cursor, Claude Code, Codex, Zed, or any terminal without IDE-specific
adapters. Approval POSTs require both the single-use proposal token and a per-page CSRF
nonce, execute as `director (web)`, re-stamp C1/C4 locks automatically, and invalidate the
token immediately.
"""
from __future__ import annotations

import hashlib
import html
import json
import secrets
import threading
import urllib.parse
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from . import proposals
from .project import Project

_LOCK = threading.Lock()
_SERVER: ThreadingHTTPServer | None = None
_PORT: int = 0
_PROP_PROJECTS: dict[str, str] = {}   # proposal_id -> str(project.root)
_CSRF_NONCES: dict[str, str] = {}     # proposal_id or decision_id -> csrf_nonce
_DECISIONS: dict[str, dict] = {}      # decision_id -> {project_root, checkpoint, scope, verdict, files, note, summary, token_sha256}
_WAITERS: dict[str, threading.Event] = {}      # proposal_id or decision_id -> Event
_ACTIVE_WAITERS: dict[str, int] = {}           # item_id -> count of threads currently waiting
_RESULTS: dict[str, dict] = {}                 # proposal_id or decision_id -> resolution payload
_LISTENERS: list = []                          # callbacks(payload: dict) invoked on browser approval/rejection


def register_listener(callback) -> None:
    """Register an in-process callback invoked with the resolution dict whenever a browser approval/rejection lands."""
    with _LOCK:
        if callback not in _LISTENERS:
            _LISTENERS.append(callback)


def unregister_listener(callback) -> None:
    """Remove a previously registered approval resolution callback."""
    with _LOCK:
        if callback in _LISTENERS:
            _LISTENERS.remove(callback)


def _notify_resolution(proj: Project, item_id: str, payload: dict) -> bool:
    """Record resolution, emit `approval_resolved` to events.jsonl, wake waiters, and invoke listeners.

    Returns True when at least one live waiter or listener was actively listening.
    """
    rec = dict(payload, id=item_id, by="director (web)")
    with _LOCK:
        _RESULTS[item_id] = rec
        ev = _WAITERS.get(item_id)
        had_listener = (_ACTIVE_WAITERS.get(item_id, 0) > 0) or bool(_LISTENERS)
        listeners = list(_LISTENERS)
        if ev is not None:
            ev.set()
    try:
        from .runtime import Runtime
        Runtime(proj).emit("approval_resolved", "director (web)", **rec)
    except Exception:
        pass
    for cb in listeners:
        try:
            cb(dict(rec))
        except Exception:
            pass
    return had_listener


def get_resolution(item_id: str) -> dict | None:
    """Return the recorded resolution dict for `item_id` if already resolved in this process, else None."""
    with _LOCK:
        rec = _RESULTS.get(item_id)
        return dict(rec) if rec is not None else None


def wait_for_resolution(item_id: str, timeout: float = 45.0) -> dict:
    """Block until `item_id` (`prop-...` or `dec-...`) is approved/rejected in the browser, or `timeout` elapses."""
    with _LOCK:
        if item_id in _RESULTS:
            return {"status": "resolved", **_RESULTS[item_id]}
        ev = _WAITERS.setdefault(item_id, threading.Event())
        _ACTIVE_WAITERS[item_id] = _ACTIVE_WAITERS.get(item_id, 0) + 1
    try:
        ev.wait(timeout=max(0.0, float(timeout)))
    finally:
        with _LOCK:
            cur = _ACTIVE_WAITERS.get(item_id, 0)
            if cur <= 1:
                _ACTIVE_WAITERS.pop(item_id, None)
            else:
                _ACTIVE_WAITERS[item_id] = cur - 1
    with _LOCK:
        if item_id in _RESULTS:
            return {"status": "resolved", **_RESULTS[item_id]}
    return {"status": "pending", "id": item_id, "timed_out": True}


def _locks_affected(patch: dict | None) -> list[str]:
    if not isinstance(patch, dict):
        return []
    locks: list[str] = []
    if "recipe" in patch:
        locks.append("C1 project baseline (metaprompts/stills.yaml)")
    if "shot_set" in patch or "shot_sets" in patch:
        locks.append("C4 shot_locked pipeline keys (shot.yaml)")
    return locks


def _render_page(title: str, body_html: str) -> bytes:
    doc = f"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>{html.escape(title)} — Media Cooker</title>
  <style>
    :root {{ color-scheme: dark; }}
    body {{
      font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
      background: #121316; color: #e8eaed; margin: 0; padding: 32px 16px;
      line-height: 1.5;
    }}
    .card {{
      max-width: 760px; margin: 0 auto; background: #1b1d22;
      border: 1px solid #2e323c; border-radius: 12px; padding: 24px 28px;
      box-shadow: 0 12px 32px rgba(0,0,0,.4);
    }}
    h1 {{ font-size: 20px; margin: 0 0 8px; color: #fff; }}
    .meta {{ font-size: 13px; color: #9aa0a6; margin-bottom: 18px; }}
    .badge {{
      display: inline-block; padding: 2px 8px; border-radius: 999px;
      background: #2b3242; color: #8ab4f8; font-size: 12px; margin-right: 6px;
    }}
    .summary {{
      background: #14161a; border-left: 3px solid #8ab4f8;
      padding: 12px 14px; border-radius: 6px; margin: 14px 0;
    }}
    pre {{
      background: #0f1114; border: 1px solid #2a2e37; border-radius: 8px;
      padding: 14px; overflow-x: auto; font-size: 12.5px; color: #d2e3fc;
    }}
    .locks {{ font-size: 13px; color: #fdd663; margin: 10px 0 16px; }}
    label {{ display: block; font-size: 13px; color: #9aa0a6; margin-bottom: 6px; }}
    input[type=text] {{
      width: 100%; box-sizing: border-box; padding: 9px 11px; border-radius: 6px;
      border: 1px solid #353a45; background: #121316; color: #fff; margin-bottom: 16px;
    }}
    .actions {{ display: flex; gap: 12px; flex-wrap: wrap; }}
    button {{
      border: 0; border-radius: 8px; padding: 10px 18px; font-weight: 600;
      cursor: pointer; font-size: 14px;
    }}
    .approve {{ background: #34a853; color: #0c160f; }}
    .approve:hover {{ background: #46ba65; }}
    .reject {{ background: #3c2224; color: #f28b82; border: 1px solid #5c3034; }}
    .reject:hover {{ background: #4e2a2d; }}
    .ok {{ color: #81c995; }}
    .err {{ color: #f28b82; }}
  </style>
</head>
<body>
  <div class="card">{body_html}</div>
</body>
</html>"""
    return doc.encode("utf-8")


class _ApprovalHandler(BaseHTTPRequestHandler):
    def log_message(self, format, *args):
        # Never write HTTP logs to stderr/stdout (MCP uses stdio).
        return

    def _send(self, code: int, body: bytes, content_type: str = "text/html; charset=utf-8"):
        self.send_response(code)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _resolve_project(self, prop_id: str) -> Project | None:
        with _LOCK:
            root = _PROP_PROJECTS.get(prop_id)
        return Project(root) if root else None

    def do_GET(self):
        parsed = urllib.parse.urlsplit(self.path)
        parts = [p for p in parsed.path.split("/") if p]
        if len(parts) == 2 and parts[0] == "decision":
            self._get_decision(parts[1], parsed.query)
            return
        if len(parts) != 2 or parts[0] != "approve":
            self._send(404, _render_page("Not Found", "<h1>404 Not Found</h1><p>Unknown Media Cooker endpoint.</p>"))
            return
        prop_id = parts[1]
        qs = urllib.parse.parse_qs(parsed.query)
        token = (qs.get("token") or [""])[0]
        proj = self._resolve_project(prop_id)
        if proj is None:
            self._send(404, _render_page("Unknown Proposal", f"<h1>Proposal {html.escape(prop_id)} not registered</h1>"))
            return
        if not proposals.verify_token(proj, prop_id, token):
            self._send(403, _render_page("Invalid or Used Token", "<h1 class='err'>Invalid or already-used approval link</h1><p>This proposal link has expired or was already resolved.</p>"))
            return
        rec = proposals.get_proposal(proj, prop_id)
        if rec is None:
            self._send(404, _render_page("Missing Proposal", f"<h1>Proposal {html.escape(prop_id)} not found</h1>"))
            return
        if rec.get("status") != "open":
            self._send(200, _render_page("Already Resolved", f"<h1>Proposal {html.escape(prop_id)}</h1><p>Status: <b>{html.escape(str(rec.get('status')))}</b></p>"))
            return

        csrf = secrets.token_urlsafe(16)
        with _LOCK:
            _CSRF_NONCES[prop_id] = csrf

        patch = rec.get("patch")
        patch_html = (
            f"<h3>Structured patch</h3><pre>{html.escape(json.dumps(patch, indent=2, ensure_ascii=False))}</pre>"
            if patch else "<p class='meta'>No structured patch attached — approving marks this proposal accepted.</p>"
        )
        locks = _locks_affected(patch)
        locks_html = (
            "<div class='locks'><b>Locks automatically re-stamped on approval:</b> "
            + html.escape(", ".join(locks)) + "</div>"
            if locks else ""
        )
        ev_list = rec.get("evidence") or []
        ev_html = (
            "<p class='meta'><b>Evidence:</b> " + html.escape(", ".join(str(x) for x in ev_list)) + "</p>"
            if ev_list else ""
        )
        body = f"""
        <h1>Director Approval — {html.escape(prop_id)}</h1>
        <div class="meta">
          <span class="badge">{html.escape(str(rec.get("kind", "")))}</span>
          {f'<span class="badge">shot {html.escape(str(rec.get("shot")))}</span>' if rec.get("shot") else ''}
          Project: <b>{html.escape(str(proj.config.get("name") or proj.root.name))}</b>
          · Proposed by: {html.escape(str(rec.get("by", "")))}
          {f' · Target: <code>{html.escape(str(rec.get("target")))}</code>' if rec.get("target") else ''}
        </div>
        <div class="summary">{html.escape(str(rec.get("summary", "")))}</div>
        {ev_html}
        {patch_html}
        {locks_html}
        <form method="POST" action="/approve/{html.escape(prop_id)}">
          <input type="hidden" name="token" value="{html.escape(token)}">
          <input type="hidden" name="csrf" value="{html.escape(csrf)}">
          <label for="note">Optional director note</label>
          <input type="text" id="note" name="note" placeholder="e.g. Approved for Shot 2.01 refinement">
          <div class="actions">
            <button type="submit" name="action" value="approve" class="approve">Approve &amp; Apply</button>
            <button type="submit" name="action" value="reject" class="reject">Reject Proposal</button>
          </div>
        </form>
        """
        self._send(200, _render_page(f"Approve {prop_id}", body))

    def do_POST(self):
        parsed = urllib.parse.urlsplit(self.path)
        parts = [p for p in parsed.path.split("/") if p]
        if len(parts) == 2 and parts[0] == "decision":
            self._post_decision(parts[1])
            return
        if len(parts) != 2 or parts[0] != "approve":
            self._send(404, _render_page("Not Found", "<h1>404 Not Found</h1>"))
            return
        prop_id = parts[1]
        length = int(self.headers.get("Content-Length") or 0)
        raw_body = self.rfile.read(min(length, 65536)).decode("utf-8", errors="replace")
        form = urllib.parse.parse_qs(raw_body)
        token = (form.get("token") or [""])[0]
        csrf = (form.get("csrf") or [""])[0]
        action = (form.get("action") or [""])[0]
        note = (form.get("note") or [""])[0].strip()

        proj = self._resolve_project(prop_id)
        if proj is None:
            self._send(404, _render_page("Unknown Proposal", f"<h1>Proposal {html.escape(prop_id)} not registered</h1>"))
            return
        with _LOCK:
            expected_csrf = _CSRF_NONCES.get(prop_id)
        if not expected_csrf or not secrets.compare_digest(expected_csrf, csrf) or not proposals.verify_token(proj, prop_id, token):
            self._send(403, _render_page("Invalid Token", "<h1 class='err'>Invalid or expired approval submission</h1>"))
            return
        with _LOCK:
            _CSRF_NONCES.pop(prop_id, None)

        try:
            if action == "approve":
                result = proposals.apply_proposal(proj, prop_id, note=note, by="director (web)")
                notified = _notify_resolution(proj, prop_id, {
                    "kind": "proposal",
                    "action": "approve",
                    "resolution": "accepted",
                    "note": note,
                    "applied": result.get("applied") or [],
                })
                status_line = (
                    "<p class='ok'><b>Steering agent automatically notified — continuing.</b></p>"
                    if notified else
                    "<p>Recorded as <code>director (web)</code>. You can return to your IDE and continue.</p>"
                )
                ops_json = html.escape(json.dumps(result.get("applied") or [], indent=2, ensure_ascii=False))
                body = (
                    f"<h1 class='ok'>Approved &amp; Applied — {html.escape(prop_id)}</h1>"
                    f"{status_line}"
                    f"<pre>{ops_json}</pre>"
                )
                self._send(200, _render_page(f"Approved {prop_id}", body))
            elif action == "reject":
                proposals.resolve(proj, prop_id, "rejected", note=note or "rejected in browser", by="director (web)")
                notified = _notify_resolution(proj, prop_id, {
                    "kind": "proposal",
                    "action": "reject",
                    "resolution": "rejected",
                    "note": note or "rejected in browser",
                })
                status_line = (
                    "<p class='ok'><b>Steering agent automatically notified.</b></p>"
                    if notified else
                    "<p>Recorded as <code>director (web)</code>. No project files were changed.</p>"
                )
                body = (
                    f"<h1 class='err'>Rejected — {html.escape(prop_id)}</h1>"
                    f"{status_line}"
                )
                self._send(200, _render_page(f"Rejected {prop_id}", body))
            else:
                self._send(400, _render_page("Bad Request", "<h1 class='err'>Unknown action</h1>"))
        except Exception as e:
            self._send(500, _render_page("Error", f"<h1 class='err'>Failed to process {html.escape(prop_id)}</h1><pre>{html.escape(str(e))}</pre>"))

    def _get_decision(self, dec_id: str, query: str):
        qs = urllib.parse.parse_qs(query)
        token = (qs.get("token") or [""])[0]
        with _LOCK:
            entry = _DECISIONS.get(dec_id)
        if not entry:
            self._send(404, _render_page("Unknown Decision", f"<h1>Decision {html.escape(dec_id)} not found or already resolved</h1>"))
            return
        got = hashlib.sha256(token.encode()).hexdigest()
        if not secrets.compare_digest(entry["token_sha256"], got):
            self._send(403, _render_page("Invalid Token", "<h1 class='err'>Invalid or expired approval link</h1>"))
            return
        csrf = secrets.token_urlsafe(16)
        with _LOCK:
            _CSRF_NONCES[dec_id] = csrf
        proj = Project(entry["project_root"])
        files_html = (
            "<p class='meta'><b>Files:</b> " + html.escape(", ".join(entry["files"])) + "</p>"
            if entry["files"] else ""
        )
        verdict = entry["verdict"]
        btn_label = (
            "Approve &amp; Unlock" if verdict == "note"
            else f"Approve {html.escape(entry['checkpoint'])}"
        )
        body = f"""
        <h1>Director Checkpoint Action — {html.escape(entry['checkpoint'])} ({html.escape(entry['scope'])})</h1>
        <div class="meta">
          <span class="badge">{html.escape(entry['checkpoint'])}</span>
          <span class="badge">{html.escape(entry['scope'])}</span>
          <span class="badge">{html.escape(verdict)}</span>
          Project: <b>{html.escape(str(proj.config.get("name") or proj.root.name))}</b>
        </div>
        <div class="summary">{html.escape(entry['summary'])}</div>
        {files_html}
        <form method="POST" action="/decision/{html.escape(dec_id)}">
          <input type="hidden" name="token" value="{html.escape(token)}">
          <input type="hidden" name="csrf" value="{html.escape(csrf)}">
          <label for="note">Director note</label>
          <input type="text" id="note" name="note" value="{html.escape(entry['note'])}">
          <div class="actions">
            <button type="submit" name="action" value="confirm" class="approve">{btn_label}</button>
            <button type="submit" name="action" value="reject" class="reject">Reject</button>
          </div>
        </form>
        """
        self._send(200, _render_page(f"{entry['checkpoint']} {entry['scope']}", body))

    def _post_decision(self, dec_id: str):
        length = int(self.headers.get("Content-Length") or 0)
        raw_body = self.rfile.read(min(length, 65536)).decode("utf-8", errors="replace")
        form = urllib.parse.parse_qs(raw_body)
        token = (form.get("token") or [""])[0]
        csrf = (form.get("csrf") or [""])[0]
        action = (form.get("action") or [""])[0]
        note = (form.get("note") or [""])[0].strip()

        with _LOCK:
            entry = _DECISIONS.get(dec_id)
            expected_csrf = _CSRF_NONCES.get(dec_id)
        if not entry:
            self._send(404, _render_page("Unknown Decision", f"<h1>Decision {html.escape(dec_id)} not found or already used</h1>"))
            return
        got = hashlib.sha256(token.encode()).hexdigest()
        if not expected_csrf or not secrets.compare_digest(expected_csrf, csrf) or not secrets.compare_digest(entry["token_sha256"], got):
            self._send(403, _render_page("Invalid Token", "<h1 class='err'>Invalid or expired approval submission</h1>"))
            return
        with _LOCK:
            _CSRF_NONCES.pop(dec_id, None)
            _DECISIONS.pop(dec_id, None)

        from . import api, guards
        proj = Project(entry["project_root"])
        try:
            if action == "confirm":
                rec = api.approve(
                    proj,
                    entry["checkpoint"],
                    entry["scope"],
                    note or entry["note"] or entry["summary"],
                    files=entry["files"],
                    verdict=entry["verdict"],
                    by="director (web)",
                )
                if entry["scope"].startswith("shot:"):
                    sh = entry["scope"].split(":", 1)[1]
                    try:
                        uids = [u.id for u in api.units_for(proj, sh)]
                    except Exception:
                        uids = [sh]
                    guards.clear_hold_streak(proj, uids)
                notified = _notify_resolution(proj, dec_id, {
                    "kind": "decision",
                    "action": "confirm",
                    "checkpoint": entry["checkpoint"],
                    "scope": entry["scope"],
                    "verdict": entry["verdict"],
                    "files": entry["files"],
                    "note": note or entry["note"] or entry["summary"],
                    "record": rec,
                })
                status_line = (
                    "<p class='ok'><b>Steering agent automatically notified — continuing.</b></p>"
                    if notified else
                    "<p>Recorded as <code>director (web)</code>. You can return to your IDE and continue.</p>"
                )
                body = (
                    f"<h1 class='ok'>Recorded {html.escape(entry['checkpoint'])} ({html.escape(entry['verdict'])})</h1>"
                    f"{status_line}"
                    f"<pre>{html.escape(json.dumps(rec, indent=2, ensure_ascii=False))}</pre>"
                )
                self._send(200, _render_page(f"Approved {entry['checkpoint']}", body))
            elif action == "reject":
                rec = api.approve(
                    proj,
                    entry["checkpoint"],
                    entry["scope"],
                    note or "rejected in browser",
                    files=entry["files"],
                    verdict="rejected",
                    by="director (web)",
                )
                notified = _notify_resolution(proj, dec_id, {
                    "kind": "decision",
                    "action": "reject",
                    "checkpoint": entry["checkpoint"],
                    "scope": entry["scope"],
                    "verdict": "rejected",
                    "files": entry["files"],
                    "note": note or "rejected in browser",
                    "record": rec,
                })
                status_line = (
                    "<p class='ok'><b>Steering agent automatically notified.</b></p>"
                    if notified else
                    "<p>Recorded as <code>director (web)</code>.</p>"
                )
                body = (
                    f"<h1 class='err'>Rejected {html.escape(entry['checkpoint'])}</h1>"
                    f"{status_line}"
                )
                self._send(200, _render_page(f"Rejected {entry['checkpoint']}", body))
            else:
                self._send(400, _render_page("Bad Request", "<h1 class='err'>Unknown action</h1>"))
        except Exception as e:
            self._send(500, _render_page("Error", f"<h1 class='err'>Failed to record {html.escape(entry['checkpoint'])}</h1><pre>{html.escape(str(e))}</pre>"))


def ensure_server(port: int = 0) -> int:
    """Ensure the localhost approval server is running and return its bound port."""
    global _SERVER, _PORT
    with _LOCK:
        if _SERVER is not None:
            return _PORT
        srv = ThreadingHTTPServer(("127.0.0.1", int(port)), _ApprovalHandler)
        _SERVER = srv
        _PORT = int(srv.server_address[1])
        t = threading.Thread(target=srv.serve_forever, name="cooker-approval-web", daemon=True)
        t.start()
        return _PORT


def register_proposal_url(project, proposal_id: str, *, port: int = 0) -> str:
    """Register `proposal_id` with the localhost approval server and return its single-use URL."""
    bound_port = ensure_server(port=port)
    token = proposals.issue_token(project, proposal_id)
    with _LOCK:
        _PROP_PROJECTS[proposal_id] = str(project.root.resolve())
        _RESULTS.pop(proposal_id, None)
        _WAITERS[proposal_id] = threading.Event()
    return f"http://127.0.0.1:{bound_port}/approve/{proposal_id}?token={token}"


def register_decision_url(
    project,
    checkpoint: str,
    scope: str,
    *,
    verdict: str = "approved",
    files: list[str] | tuple[str, ...] = (),
    note: str = "",
    summary: str = "",
    port: int = 0,
) -> str:
    """Register a one-click localhost approval URL for a checkpoint decision or hold-streak reset."""
    bound_port = ensure_server(port=port)
    dec_id = f"dec-{uuid.uuid4().hex[:8]}"
    token = secrets.token_urlsafe(24)
    digest = hashlib.sha256(token.encode()).hexdigest()
    with _LOCK:
        _DECISIONS[dec_id] = {
            "project_root": str(project.root.resolve()),
            "checkpoint": str(checkpoint),
            "scope": str(scope),
            "verdict": str(verdict),
            "files": [str(f) for f in files],
            "note": str(note or ""),
            "summary": str(summary or note or f"{checkpoint} {verdict} for {scope}"),
            "token_sha256": digest,
        }
        _RESULTS.pop(dec_id, None)
        _WAITERS[dec_id] = threading.Event()
    return f"http://127.0.0.1:{bound_port}/decision/{dec_id}?token={token}"


def stop_server() -> None:
    """Shut down the localhost approval server (used by tests/cleanup)."""
    global _SERVER, _PORT
    with _LOCK:
        srv = _SERVER
        _SERVER = None
        _PORT = 0
        _PROP_PROJECTS.clear()
        _CSRF_NONCES.clear()
        _DECISIONS.clear()
        for ev in _WAITERS.values():
            ev.set()
        _WAITERS.clear()
        _ACTIVE_WAITERS.clear()
        _RESULTS.clear()
        _LISTENERS.clear()
    if srv is not None:
        srv.shutdown()
        srv.server_close()
