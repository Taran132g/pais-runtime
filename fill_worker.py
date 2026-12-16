#!/usr/bin/env python3
"""Detached, queue-based job-application fill worker.

Spawned by the jobs agent (agents._spawn_fill / _fill_one_url, via the routine or
the Control Room 'Fill' button) so the Playwright fill OUTLIVES the routine and so
back-to-back Fill presses don't collide on the shared Chromium profile.

How it works:
  1. Each invocation ENQUEUES its job(s) to ~/.pais/fill_queue.json, then tries to
     become THE worker (a single pid-stamped lock dir, ~/.pais/fill_worker.lock).
  2. Only one worker runs. It opens ONE browser and drains the queue — so a second
     Fill pressed while a fill is in progress is picked up in the SAME window
     instead of launching a second Chromium (the ProcessSingleton error). A press
     that can't get the lock just leaves its job queued for the active worker.
  3. Per job: fill it. On success → mark Applied + Telegram + feed. On FAILURE
     (no form / login-walled / error) → Telegram the reason and MOVE ON to the next
     queued job. Nothing is ever submitted automatically.
  4. When the queue stays empty for the review window, the browser closes.

Invoked as:  python fill_worker.py [payload.json]
where payload.json = {"batch": [<job dicts>], "keep_open": <seconds>}.
With no payload it just becomes the worker and drains whatever is queued (used as
a self-handoff if a job was enqueued in the instant the previous worker exited).
"""
import contextlib
import json
import os
import subprocess
import sys
import time
from pathlib import Path

PAIS_DIR = Path.home() / ".pais"
QUEUE_FILE = PAIS_DIR / "fill_queue.json"
QUEUE_LOCK = PAIS_DIR / "fill_queue.lock"      # short-held mkdir lock for queue r/w
WORKER_LOCK = PAIS_DIR / "fill_worker.lock"    # held for the worker's whole life
DEFAULT_KEEP_OPEN = int(os.environ.get("FILL_KEEP_OPEN", "600"))   # review window (s)


def _pid_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


# ── queue (short mkdir lock — macOS has no flock) ─────────────────────────────
@contextlib.contextmanager
def _qlock(timeout: float = 10.0):
    PAIS_DIR.mkdir(exist_ok=True)
    start = time.time()
    while True:
        try:
            QUEUE_LOCK.mkdir()
            break
        except FileExistsError:
            if time.time() - start > timeout:
                break                          # take it anyway — never deadlock the fill
            time.sleep(0.05)
    try:
        yield
    finally:
        with contextlib.suppress(OSError):
            QUEUE_LOCK.rmdir()


def _queue_read() -> list:
    try:
        return json.loads(QUEUE_FILE.read_text())
    except Exception:
        return []


def _enqueue(batch: list) -> None:
    if not batch:
        return
    with _qlock():
        items = _queue_read()
        seen = {j.get("url") for j in items}
        for j in batch:
            if j.get("url") and j.get("url") not in seen:
                items.append(j)
                seen.add(j.get("url"))
        QUEUE_FILE.write_text(json.dumps(items))


def _pop_next():
    with _qlock():
        items = _queue_read()
        if not items:
            return None
        job = items.pop(0)
        QUEUE_FILE.write_text(json.dumps(items))
        return job


# ── worker lock (long-held, pid-stamped, self-heals a dead holder) ────────────
def _acquire_worker() -> bool:
    PAIS_DIR.mkdir(exist_ok=True)
    try:
        WORKER_LOCK.mkdir()
    except FileExistsError:
        try:
            old = int((WORKER_LOCK / "pid").read_text())
        except Exception:
            old = None
        if old and _pid_alive(old):
            return False                       # a live worker already owns it
        # stale (dead holder) → steal it
        with contextlib.suppress(OSError):
            (WORKER_LOCK / "pid").unlink()
        with contextlib.suppress(OSError):
            WORKER_LOCK.rmdir()
        try:
            WORKER_LOCK.mkdir()
        except FileExistsError:
            return False
    (WORKER_LOCK / "pid").write_text(str(os.getpid()))
    return True


def _release_worker() -> None:
    with contextlib.suppress(OSError):
        (WORKER_LOCK / "pid").unlink()
    with contextlib.suppress(OSError):
        WORKER_LOCK.rmdir()


def main() -> None:
    payload = {}
    if len(sys.argv) >= 2:
        try:
            payload = json.loads(Path(sys.argv[1]).read_text())
        except Exception:
            payload = {}
    batch = payload.get("batch", [])
    keep = int(payload.get("keep_open", DEFAULT_KEEP_OPEN))

    # ~/agentic_os hosts the Playwright filler + job sheet; ~/pais-runtime hosts the
    # feed client + Telegram helper. Put both on the path before importing either.
    for p in (str(Path.home() / "agentic_os"), str(Path.home() / "pais-runtime")):
        if p not in sys.path:
            sys.path.insert(0, p)

    _enqueue(batch)

    if not _acquire_worker():
        print(f"[fill_worker] another worker is active — {len(batch)} job(s) queued",
              flush=True)
        return

    try:
        _run_worker(keep)
    finally:
        _release_worker()
        # Hand-off safety net: if a job was enqueued in the instant we were exiting
        # (after our last empty check, before releasing the lock), spawn a fresh
        # worker to drain it so nothing is stranded.
        if _queue_read():
            with contextlib.suppress(Exception):
                subprocess.Popen([sys.executable, str(Path(__file__).resolve())],
                                 start_new_session=True)


def _run_worker(keep_open: int) -> None:
    from tools.pais_browser import browser_fill_queue  # type: ignore

    try:
        from tools import job_sheet  # type: ignore
    except Exception:
        job_sheet = None
    try:
        from client import PaisClient
        client = PaisClient()
    except Exception:
        client = None
    try:
        from runtime import _telegram  # reuse the runtime's Telegram sender
    except Exception:
        def _telegram(_text: str) -> None:  # noqa: D401 - fallback no-op
            pass

    def _notify(text: str) -> None:
        _telegram(text)
        if client is not None:
            with contextlib.suppress(Exception):
                client.post_message("jobs", text)

    def on_result(job: dict, r: dict) -> None:
        company, role, url = job.get("company", "?"), job.get("role", ""), job.get("url", "")
        who = f"{company} — {role}".strip(" —")
        if r.get("ok"):
            n = len(r.get("filled", []))
            if job_sheet is not None:
                with contextlib.suppress(Exception):
                    job_sheet.mark_applied(url)
            _notify(f"📋 Filled: {who}\n{url}\n✓ {n} field(s) filled — review the form, "
                    f"attach your résumé, and submit yourself. Nothing was submitted "
                    f"automatically.")
        else:
            reason = (r.get("error") or "no fillable form / login-walled")[:80]
            _notify(f"📋 Could not fill: {who}\n{url}\n⚠ {reason}\nMoving on to the next "
                    f"job — finish this one by hand from your Jobs pipeline.")

    try:
        browser_fill_queue(_pop_next, on_result, idle_review_seconds=keep_open)
    except Exception as e:
        # The browser couldn't even launch. Don't strand the queue (or trigger a
        # respawn storm): report each remaining job on Telegram and clear it.
        emsg = str(e)[:160]
        while True:
            job = _pop_next()
            if job is None:
                break
            on_result(job, {"ok": False, "error": f"browser couldn't start: {emsg}"})


if __name__ == "__main__":
    main()
