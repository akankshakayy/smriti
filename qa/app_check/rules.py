# ruff: noqa: E501  (problem messages kept on one line each)
"""What counts as a problem in the app check (14.18 / 14.21), kept apart from the
browser code so each rule has a unit test (qa/tests/test_page_rules.py)."""

import json
import os
import re

BUDGET_MS = 2500
BUSY_LOAD_PER_CPU = 0.5  # load average per CPU above which timings are not trustworthy

IMAGE_MAX_BYTES = 300 * 1024
IMAGE_MAX_SCALE = 2.5  # natural width over shown width (2x screens included)
BAD_HREF = re.compile(r"undefined|\bnull\b|^mailto:$|^tel:$")
CRASH = ".crash-page"


def image_problems(images: list[dict]) -> list[dict]:
    """Images in an old format, not lazy below the fold, without width/height (layout
    shift), much larger than shown, or heavier than IMAGE_MAX_BYTES."""
    out = []
    for i in images:
        why = []
        if not re.search(r"\.(webp|avif|svg)(\?|$)|^data:|^blob:", i["src"]):
            why.append("format")
        if i["below"] and not i["lazy"]:
            why.append("not lazy")
        if not i.get("sized", True):
            why.append("no width/height")
        if i["shown"] and i["w"] > IMAGE_MAX_SCALE * i["shown"]:
            why.append(f"{i['w']} px shown at {i['shown']} px")
        if i.get("bytes", 0) > IMAGE_MAX_BYTES:
            why.append(f"{i['bytes'] // 1024} KB")
        if why:
            out.append({"src": i["src"][-80:], "why": why})
    return out


def this_year() -> str:
    """The year as people here see it (the footer computes it in the browser)."""
    from datetime import datetime
    from zoneinfo import ZoneInfo

    return str(datetime.now(ZoneInfo(os.environ.get("LOCAL_TIMEZONE", "Asia/Kolkata"))).year)


def problems(pages: list[dict], site: dict) -> list[str]:
    out = []
    year = this_year()
    titles: dict[str, list[str]] = {}
    for p in pages:
        where = f"{p['role']} {p['path']}"
        titles.setdefault(p["title"], []).append(where)
        for key in ("console_errors", "failed_api", "dead", "plain_emails", "plain_phones",
                    "placeholders", "images"):  # fmt: skip
            if p[key]:
                out.append(f"{where}: {key} {json.dumps(p[key], ensure_ascii=False)[:300]}")
        if p["overflow"]:
            out.append(f"{where}: sideways scroll {p['overflow']}")
        if p.get("broken_link_from"):
            out.append(
                f"{where}: broken link (leads to 'Page not found'), linked from {p['broken_link_from']}"
            )
        if p.get("bad_hrefs"):
            out.append(f"{where}: links with a broken address {p['bad_hrefs']}")
        if p.get("logo_missing"):
            out.append(f"{where}: logo does not link home at {p['logo_missing']} px")
        if p.get("crashed"):
            out.append(f"{where}: crash page in screenshots {p['crashed']}")
        if p.get("footer_year") is not None and p["footer_year"] != year:
            out.append(f"{where}: footer year {p['footer_year']!r}, expected {year}")
        if p["path"] == "/no-such-page" and not p.get("not_found_page"):
            out.append(f"{where}: no 'Page not found' page with a link home")
        if not p["title"] or p["title"].strip().lower() == "smriti":
            out.append(f"{where}: no page title ({p['title']!r})")
    busy = site.get("load_per_cpu", 0) >= BUSY_LOAD_PER_CPU
    for load in site.get("first_load", []):
        if not load["ok"]:
            out.append(
                f"site: first load of {load['path']} over {BUDGET_MS} ms on a phone over 4G: {load['lcp_ms']} ms ({load['largest']})"
                + (
                    f"; this machine was busy (load {site['load_per_cpu']} per CPU): rerun when it is idle"
                    if busy
                    else ""
                )
            )
    signin = site.get("signin", {})
    if signin.get("overflow"):
        out.append(f"site: sign-in page sideways scroll {signin['overflow']}")
    if signin.get("logo_missing"):
        out.append(f"site: sign-in page logo does not link home at {signin['logo_missing']} px")
    if site.get("signin_footer_year") != year:
        out.append(f"site: sign-in footer year {site.get('signin_footer_year')!r}, expected {year}")
    for key in ("robots_disallows_all", "noindex", "description", "og_image"):
        if not site[key]:
            out.append(f"site: {key} missing")
    return out
