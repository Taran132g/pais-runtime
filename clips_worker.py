#!/usr/bin/env python3
"""Detached clips worker.

Spawned by the Mac bridge when the owner presses Run on the Clips agent (or asks
"generate clips for the day"). A daily clips run (download VOD + claude scoring
+ ffmpeg cuts) can take 5-15 min — too long to hold the site's HTTP request
open, so the request returns an immediate ack and this session-detached process
does the real work, then posts the report to the website feed. Rendered clips
are tracked in the vault Clip Pipeline note by clip_pipeline itself.

Invoked as:  python clips_worker.py
"""
import subprocess
import sys
import time
from pathlib import Path

AGENTIC = Path.home() / "agentic_os"
LAST_RUN_FILE = Path("/tmp/pais_clips_last.txt")   # chat-context handoff for the bridge


def main() -> None:
    t0 = time.time()
    try:
        p = subprocess.run(
            ["python3", "clip_pipeline.py", "daily"],
            cwd=AGENTIC, capture_output=True, text=True, timeout=3600,
        )
        raw = ((p.stdout or "") + ("\n[stderr]\n" + p.stderr if p.stderr.strip() else "")).strip()
        status = "completed" if p.returncode == 0 else f"exited with code {p.returncode}"
    except subprocess.TimeoutExpired:
        raw, status = "(run exceeded 60 min and was stopped)", "timed out"
    raw = raw[-8000:] or "(no output)"
    try:
        LAST_RUN_FILE.write_text(raw)
    except Exception:
        pass
    mins = (time.time() - t0) / 60

    msg = None
    prompt = (
        f"The user's Clips agent just ran on their computer ({status}, {mins:.0f} min). "
        f"It checks their watched creators for new videos, cuts the best moments into "
        f"captioned 9:16 clips, and queues them in the Clip Pipeline for posting.\n\n"
        f"Write the update to post to the user's feed. STRICTLY FACTUAL to the log — "
        f"never invent items. Include: which creators were checked, which videos were "
        f"clipped (titles), every clip rendered (hook + length), the posting queue with "
        f"suggested captions and the campaign submit links, and anything that failed. "
        f"Plain text, short section headers and bullets (no markdown #).\n\n"
        f"RUN LOG:\n{raw}"
    )
    try:
        r = subprocess.run(["claude", "-p", "--model", "claude-sonnet-4-6"],
                           input=prompt, capture_output=True, text=True, timeout=240)
        if r.returncode == 0 and r.stdout.strip():
            msg = r.stdout.strip()
    except Exception:
        pass
    if not msg:
        msg = f"🎬 Clips run {status} in {mins:.0f} min. Raw log:\n\n{raw[-2500:]}"

    sys.path.insert(0, str(Path(__file__).resolve().parent))
    try:
        from client import PaisClient
        PaisClient().post_message("clips", msg)
    except Exception as e:
        print(f"feed post failed: {e}", file=sys.stderr)
    print(msg)


if __name__ == "__main__":
    main()
