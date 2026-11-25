"""Admin tasks against the deployed Smriti, from this laptop (plan 16.7).

    python scripts/server_admin.py import-evals [files...]   # default: eval/results/*/*.json
    python scripts/server_admin.py summary [--from 2026-10-01] [--to 2026-11-25]

Logs in as an admin through the API (username: ADMIN_BOOTSTRAP_USERNAME from
eko-deploy.toml unless --user; the password is asked for, hidden, or read from
SMRITI_ADMIN_PASSWORD). Tokens are never printed. Eval files are reduced to numbers
by the server before anything is stored (metrics.evals). The summary prints counts
only: no meeting titles or text.
"""

import argparse
import getpass
import json
import os
import sys
import tomllib
import urllib.error
import urllib.parse
import urllib.request
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_URL = "https://indev.eko.in/smriti"


def default_user() -> str | None:
    try:
        config = tomllib.loads((ROOT / "eko-deploy.toml").read_text())
        return config["web"]["env"].get("ADMIN_BOOTSTRAP_USERNAME")
    except (OSError, KeyError, tomllib.TOMLDecodeError):
        return None


class Api:
    def __init__(self, base: str) -> None:
        self.base = base.rstrip("/") + "/api"
        self.token: str | None = None

    def call(self, method: str, path: str, body: object | None = None) -> object:
        data = json.dumps(body).encode() if body is not None else None
        request = urllib.request.Request(self.base + path, data=data, method=method)
        request.add_header("Content-Type", "application/json")
        if self.token:
            request.add_header("Authorization", f"Bearer {self.token}")
        try:
            with urllib.request.urlopen(request, timeout=120) as response:
                return json.loads(response.read() or b"null")
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode(errors="replace")[:300]
            raise SystemExit(f"{method} {path}: HTTP {exc.code} {detail}") from None

    def login(self, user: str, password: str) -> None:
        tokens = self.call("POST", "/auth/login", {"username": user, "password": password})
        assert isinstance(tokens, dict)
        self.token = tokens["access_token"]


def import_evals(api: Api, files: list[str]) -> int:
    paths = [Path(f) for f in files] or sorted(ROOT.glob("eval/results/*/*.json"))
    if not paths:
        print("no eval result files found")
        return 1
    for path in paths:
        query = urllib.parse.urlencode({"filename": path.name})
        run = api.call("POST", f"/admin/eval-runs?{query}", json.loads(path.read_text()))
        assert isinstance(run, dict)
        print(
            f"imported {path.name}: {run['suite']} · provider {run['provider']} · "
            f"{run['sample_count']} samples ({run['verified_samples']} verified)"
        )
    return 0


def hours(seconds_or_hours: float | None, unit: str = "h") -> str:
    return "–" if seconds_or_hours is None else f"{seconds_or_hours:.2f} {unit}"


def summary(api: Api, start: str, end: str) -> int:
    d = api.call("GET", f"/admin/performance?{urllib.parse.urlencode({'from': start, 'to': end})}")
    s = api.call("GET", "/admin/status")
    assert isinstance(d, dict) and isinstance(s, dict)
    t, c = d["totals"], d["cost"]
    meter = c["sarvam_meter"]
    print(f"Range {d['from']} to {d['to']} ({d['timezone']})")
    print(f"Meetings: {t['meetings']} · audio {t['audio_hours']:.2f} h · words {t['words']}")
    print(f"  audio sources: {t['captures']}")
    print(
        f"  avg real-time factor {t['avg_real_time_factor']} · avg upload→transcript "
        f"{t['avg_to_transcript_ms']} ms · avg upload→summary {t['avg_to_summary_ms']} ms"
    )
    for a in d["asr"]:
        print(
            f"  ASR {a['provider']} · {a['model']}: {a['meetings']} meetings, "
            f"{a['audio_hours']:.2f} h, {a['fallbacks']} fallback(s)"
        )
    print(f"Fallbacks: {t['fallbacks']} {t['fallback_reasons'] or ''}")
    print(
        f"Sarvam: today {hours(meter['today_hours'])} · this month {hours(meter['month_hours'])}"
        f" of {meter['budget_hours']} h ({meter['budget_percent']}%) · in range "
        f"{c['sarvam_seconds'] / 3600:.2f} h billed"
    )
    print(
        f"Cost (charged): ₹{c['total_inr']} · Sarvam ₹{c['sarvam_inr']} · on premises "
        f"{c['onprem_compute_seconds'] / 3600:.2f} h compute (₹{c['onprem_inr']})"
    )
    print(
        f"Claude CLI API-equivalent estimate (not charged): ₹{c['claude_inr_estimate']} "
        f"(${c['claude_usd']})"
    )
    print(f"AI calls: {d['llm']['total']['calls']} ({d['llm']['total']['errors']} failed)")
    q = d["quality"]
    print(
        f"Quality: verdicts {q['verdicts']} · action points {q['action_points']} · "
        f"assignees confirmed {q['assignees_confirmed']}/{q['assignees']}"
    )
    bad = [
        f"{p['stage']} {p['failed']}/{p['jobs']}" for p in d["pipeline"]["stages"] if p["failed"]
    ]
    print(
        f"Pipeline: failed jobs {', '.join(bad) or 'none'} · waiting now "
        f"{d['pipeline']['queue_now']} · running {d['pipeline']['running_now']}"
    )
    print(
        f"Status: healthy={s['healthy']} · fallback meetings (current transcripts) "
        f"{s['asr']['fallback_meetings']}"
    )
    runs = api.call("GET", "/admin/eval-runs")
    assert isinstance(runs, dict)
    print(
        f"Eval runs stored: {len(runs['runs'])} "
        f"({', '.join(sorted({r['suite'] for r in runs['runs']})) or 'none'})"
    )
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="server_admin")
    parser.add_argument("--url", default=os.environ.get("SMRITI_URL", DEFAULT_URL))
    parser.add_argument("--user", default=default_user())
    commands = parser.add_subparsers(dest="command", required=True)
    imp = commands.add_parser("import-evals")
    imp.add_argument("files", nargs="*")
    summ = commands.add_parser("summary")
    summ.add_argument("--from", dest="start", default="2026-10-01")
    summ.add_argument("--to", dest="end", default=date.today().isoformat())
    commands.add_parser("all", help="import-evals, then summary")
    args = parser.parse_args(argv)
    if not args.user:
        raise SystemExit("no admin username: pass --user")
    password = os.environ.get("SMRITI_ADMIN_PASSWORD") or getpass.getpass(
        f"Password for {args.user} at {args.url}: "
    )
    api = Api(args.url)
    api.login(args.user, password)
    if args.command == "import-evals":
        return import_evals(api, args.files)
    if args.command == "summary":
        return summary(api, args.start, args.end)
    import_evals(api, [])
    print()
    return summary(api, "2026-10-01", date.today().isoformat())


if __name__ == "__main__":
    sys.exit(main())
