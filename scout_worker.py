#!/usr/bin/env python3
"""Detached job-scout worker.

Spawned by agents._spawn_scout when the owner presses Run on the Jobs agent. A
scout takes ~6-7 min (WebSearch + WebFetch + the HTTP live-URL gate) — too long to
hold the site's HTTP request open, so the request returns an immediate ack and
this session-detached process does the real work, then posts the result to the
website feed (new roles already appended to the vault Job Pipeline by run_jobs).

Invoked as:  python scout_worker.py <payload.json>
where payload.json = {"fields": {<agent fields>}, "persona": "<persona>"}.
"""
import importlib.util
import json
import sys
from pathlib import Path


def _load_agents():
    """Load pais-runtime/agents.py by explicit file path. A bare `import agents`
    resolves to ~/agentic_os/agents/ (an empty PACKAGE that shadows it) → no
    run_jobs. Loading by path is what the bridge does for the same reason."""
    path = Path(__file__).resolve().parent / "agents.py"
    spec = importlib.util.spec_from_file_location("pais_runtime_agents", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def main() -> None:
    if len(sys.argv) < 2:
        print("usage: scout_worker.py <payload.json>", file=sys.stderr)
        return
    try:
        payload = json.loads(Path(sys.argv[1]).read_text())
    except Exception as e:
        print(f"bad payload: {e}", file=sys.stderr)
        return
    fields = payload.get("fields") or {}
    persona = (payload.get("persona") or "").strip()

    # ~/pais-runtime hosts agents.py (scout logic) + the feed client; ~/agentic_os
    # hosts the shared job_sheet + URL verifier. Both on the path before importing.
    for p in (str(Path.home() / "pais-runtime"), str(Path.home() / "agentic_os")):
        if p not in sys.path:
            sys.path.insert(0, p)

    agents = _load_agents()

    client = None
    try:
        from client import PaisClient
        client = PaisClient()
    except Exception as e:
        print(f"feed client unavailable: {e}", file=sys.stderr)

    try:
        res = agents.run_jobs({}, fields, persona)
        msg = res.get("text", "") if isinstance(res, dict) else str(res)
    except Exception as e:
        msg = f"⚠️ Jobs scout failed: {str(e)[:200]}"

    if client is not None and msg:
        try:
            client.post_message("jobs", msg)
        except Exception as e:
            print(f"post_message failed: {e}", file=sys.stderr)
    print(msg)


if __name__ == "__main__":
    main()
