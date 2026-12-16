#!/usr/bin/env python3
"""Detached single-business outreach-draft worker.

Spawned by agents._draft_one_business when the owner presses ✉ Draft on a Sales
pipeline row. Runs the web-search + draft + Gmail-save in a session-detached
process (the work takes too long to hold the HTTP request open), then posts the
result to the website feed. NEVER sends — it only saves a Gmail draft.

Invoked as:  python draft_worker.py <payload.json>
where payload.json = {"business": "<name>", "vertical": "<type>"}
"""
import importlib.util
import json
import sys
from pathlib import Path


def _load_agents():
    """Load pais-runtime/agents.py by explicit file path. A bare `import agents`
    resolves to ~/agentic_os/agents/ (an empty PACKAGE that shadows it) → no
    _draft_for_business. Loading by path is what scout_worker + the bridge do
    for the same reason."""
    path = Path(__file__).resolve().parent / "agents.py"
    spec = importlib.util.spec_from_file_location("pais_runtime_agents", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def main() -> None:
    if len(sys.argv) < 2:
        print("usage: draft_worker.py <payload.json>", file=sys.stderr)
        return
    payload = json.loads(Path(sys.argv[1]).read_text())
    business = (payload.get("business") or "").strip()
    vertical = (payload.get("vertical") or "").strip()
    if not business:
        return

    # ~/pais-runtime hosts agents.py (draft logic) + the feed client; ~/agentic_os
    # hosts the shared pitch module. Put both on the path before importing either.
    for p in (str(Path.home() / "pais-runtime"), str(Path.home() / "agentic_os")):
        if p not in sys.path:
            sys.path.insert(0, p)

    agents = _load_agents()
    from client import PaisClient

    client = None
    try:
        client = PaisClient()
        secrets = client.secrets().get("connections", {})
    except Exception as e:
        secrets = {}
        print(f"secrets load failed: {e}", file=sys.stderr)

    # Soft-fail everything: an unhandled raise here (e.g. _claude's "session
    # limit" RuntimeError) used to kill the worker silently — the button said
    # "running in background" and then nothing ever reached the feed or phone.
    try:
        res = agents._draft_for_business(business, vertical, secrets)
    except Exception as e:
        res = {"ok": False, "business": business, "error": str(e)[:200]}

    if res.get("ok"):
        # Remember this business so the Control Room hides its ✉ Draft button.
        try:
            import time
            d = Path.home() / ".pais"; d.mkdir(exist_ok=True)
            f = d / "sales_drafted.json"
            data = {}
            if f.exists():
                try:
                    data = json.loads(f.read_text())
                except Exception:
                    data = {}
            data[business.strip().lower()] = {"business": business,
                                              "email": res.get("email", ""),
                                              "ts": int(time.time() * 1000)}
            f.write_text(json.dumps(data))
        except Exception as e:
            print(f"drafted-mark failed: {e}", file=sys.stderr)
        to = res.get("email") or "no address found — add a recipient before sending"
        msg = (f"✉️ Outreach draft saved for {business} → To: {to}\n\n"
               "Review it in Gmail → Drafts and hit send when you're ready. "
               "Nothing was sent automatically.")
    else:
        msg = (f"⚠️ Couldn't draft for {business}: {res.get('error', 'unknown error')}")

    if client is not None:
        try:
            client.post_message("sales", msg)
        except Exception as e:
            print(f"post_message failed: {e}", file=sys.stderr)
    try:
        from runtime import _telegram  # reuse the runtime's Telegram sender
        _telegram(msg)
    except Exception as e:
        print(f"telegram failed: {e}", file=sys.stderr)
    print(msg)


if __name__ == "__main__":
    main()
