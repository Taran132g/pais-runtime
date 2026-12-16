#!/usr/bin/env python3
"""One-shot email backfill for the Sales pipeline (2026-07-09).

For every business on the vault Piontrix Sales Pipeline that has never had an
email lookup (no entry in ~/.pais/sales_drafted.json or sales_emails.json),
resolve a public contact email — claude web-search for the domain/email, then
the same Hunter + site-scrape fallback the ✉ Draft button uses — and record
the result in ~/.pais/sales_emails.json. Does NOT draft or send anything.

The bridge's _sales_rows() merges this registry, so after a run every pipeline
row on getpais.company/app shows either ✉ Draft (email findable) or ✕ No email.

Run:  python3 ~/pais-runtime/email_backfill.py
"""
import importlib.util
import json
import re
import sys
import time
from pathlib import Path

SHEET = (Path.home() / "Library" / "Mobile Documents" / "iCloud~md~obsidian" /
         "Documents" / "Digital Brain" / "Projects & Building" /
         "Piontrix Sales Pipeline.md")
BELOW, ABOVE = "<!-- SALES_AGENT_APPEND_BELOW", "<!-- SALES_AGENT_APPEND_ABOVE -->"
DRAFTED = Path.home() / ".pais" / "sales_drafted.json"
EMAILS = Path.home() / ".pais" / "sales_emails.json"


def _load_agents():
    """Load pais-runtime/agents.py by path (a bare `import agents` resolves to
    the agentic_os agents/ package — same shadowing the other workers dodge)."""
    path = Path(__file__).resolve().parent / "agents.py"
    spec = importlib.util.spec_from_file_location("pais_runtime_agents", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _sheet_rows() -> list[dict]:
    rows, in_p = [], False
    for line in SHEET.read_text().splitlines():
        s = line.strip()
        if BELOW in s:
            in_p = True
            continue
        if ABOVE in s:
            break
        if not (in_p and s.startswith("|")):
            continue
        cols = [c.strip() for c in s.strip("|").split("|")]
        if len(cols) < 2 or not cols[1] or cols[1].lower() == "business" or re.fullmatch(r"-+", cols[1]):
            continue
        rows.append({"business": cols[1], "vertical": cols[2] if len(cols) > 2 else ""})
    return rows


def _read(p: Path) -> dict:
    try:
        return json.loads(p.read_text()) if p.exists() else {}
    except Exception:
        return {}


def main() -> None:
    for p in (str(Path.home() / "pais-runtime"), str(Path.home() / "agentic_os")):
        if p not in sys.path:
            sys.path.insert(0, p)
    agents = _load_agents()

    hunter = ""
    client = None
    try:
        from client import PaisClient
        client = PaisClient()
        hunter = client.secrets().get("connections", {}).get("hunter_api_key", "") or ""
    except Exception as e:
        print(f"secrets load failed (continuing without Hunter): {e}", file=sys.stderr)

    drafted, known = _read(DRAFTED), _read(EMAILS)
    todo = [r for r in _sheet_rows()
            if r["business"].strip().lower() not in drafted
            and r["business"].strip().lower() not in known]
    print(f"{len(todo)} businesses to look up "
          f"({len(drafted)} drafted + {len(known)} already backfilled)")

    found, none = [], []
    for r in todo:
        biz, vert = r["business"], r["vertical"]
        prompt = (
            f"Find the official website domain and a public contact email for "
            f"'{biz}', a {vert or 'local'} business in the Collegeville / "
            f"Phoenixville / King of Prussia, PA area. Check their website's "
            f"contact page. Output EXACTLY these two labels, nothing else:\n"
            f"DOMAIN: <domain or none>\nEMAIL: <email or none>"
        )
        email, domain = "", ""
        try:
            out = agents._claude(prompt, tools="WebSearch,WebFetch", timeout=240) or ""
            g = lambda pat: (re.search(pat, out).group(1).strip()
                             if re.search(pat, out) else "")
            domain = g(r"(?mi)^DOMAIN:\s*(.+)$")
            email = g(r"(?mi)^EMAIL:\s*(.+)$")
            if email.lower() in ("none", "n/a"):
                email = ""
            if not email and domain and domain.lower() not in ("none", "n/a"):
                email = agents._resolve_contact(
                    re.sub(r"^https?://", "", domain).strip("/ "), hunter)
        except Exception as e:
            print(f"  ! {biz}: lookup failed ({str(e)[:80]})", file=sys.stderr)
        known = _read(EMAILS)  # re-read: a ✉ Draft press may have landed meanwhile
        known[biz.strip().lower()] = {"business": biz, "email": email,
                                      "source": "backfill",
                                      "ts": int(time.time() * 1000)}
        EMAILS.parent.mkdir(exist_ok=True)
        EMAILS.write_text(json.dumps(known))
        (found if email else none).append(f"{biz}{' → ' + email if email else ''}")
        print(f"  {'✓' if email else '✕'} {biz}: {email or 'no email found'}")

    # count no-email rows across BOTH registries for the summary
    drafted = _read(DRAFTED)
    no_mail_total = sum(1 for r in _sheet_rows()
                        for k in [r["business"].strip().lower()]
                        if (k in drafted or k in _read(EMAILS))
                        and not ((drafted.get(k) or _read(EMAILS).get(k) or {}).get("email")))
    msg = (f"📇 Email backfill done — looked up {len(todo)} pipeline businesses.\n"
           f"✓ Emails found ({len(found)}): " + ("; ".join(found) or "none") + "\n"
           f"✕ No public email ({len(none)}): " + ("; ".join(none) or "none") + "\n"
           f"Pipeline now shows ✕ No email on {no_mail_total} rows — call those instead.")
    print(msg)
    if client is not None:
        try:
            client.post_message("sales", msg)
        except Exception as e:
            print(f"post_message failed: {e}", file=sys.stderr)


if __name__ == "__main__":
    main()
