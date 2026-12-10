# ruff: noqa: E501  (browser-side JavaScript kept on readable lines)
"""Crawl the running app in a real browser (14.18 / 14.21), as member and as admin.

For every route (the known ones plus every internal link found on them) it records:
the tab title, console errors, API calls that failed (4xx/5xx), buttons and links that
do nothing (no click handler, not a submit button, no href), e-mail addresses and phone
numbers shown without a mailto:/tel: link, placeholder text (lorem, TODO, FIXME), images
not in WebP/AVIF/SVG, not lazy below the fold, without width/height, much larger than
shown or heavier than 300 KB, links that lead to the "Page not found" page or carry
"undefined"/"null", a logo that does not link home, and sideways scrolling at 360, 390,
768 and 1280 px. Screenshots at 360/390/768/1024/1440 px in light and dark, each checked
for the crash page. Also: robots.txt, the noindex meta, the sign-in link preview, the
404 page, the footer year and the first-load budget (median of 3 cold loads).

14.21: `scripts/eko_deploy.py deploy` runs this before every deploy and stops on failure.

Exit code 0 only when nothing was found. Uses made-up data only (seed.py).
"""

import argparse
import contextlib
import json
import os
import re
import sys
import time
from pathlib import Path
from urllib.parse import urljoin, urlparse

from playwright.sync_api import Browser, Page, sync_playwright

WIDTHS = [360, 390, 768, 1024, 1440]
OVERFLOW_WIDTHS = [360, 390, 768, 1280]
TABS = ["summary", "decisions", "commitments", "actions", "speakers", "metrics"]
SECTIONS = ["notifications", "voice", "privacy", "sessions", "help"]
PLACEHOLDER = re.compile(r"\b(lorem ipsum|TODO|FIXME|TBD|xxx+)\b", re.IGNORECASE)
EMAIL = re.compile(r"[\w.+-]+@[\w-]+\.[\w.]+")
# Indian mobile numbers, or any number written with a country code; one line only.
PHONE = re.compile(
    r"(?<![\w/-])(?:\+\d{1,3}[ -]?)?[6-9]\d{4}[ -]?\d{5}(?![\w/-])|\+\d{1,3}[ -]?\d[\d -]{7,}\d"
)
# Expected refusals (the crawl visits pages a member may not use on purpose).
EXPECTED = re.compile(r"/api/(auth/refresh|auth/google)")

FIND_DEAD = """
() => {
  const out = [];
  const visible = (el) => { const r = el.getBoundingClientRect(); const s = getComputedStyle(el);
    return r.width > 0 && r.height > 0 && s.visibility !== 'hidden' && s.display !== 'none'; };
  const props = (el) => { const k = Object.keys(el).find((k) => k.startsWith('__reactProps$')); return k ? el[k] : {}; };
  const handled = (el) => { for (let n = el; n && n !== document.body; n = n.parentElement) {
      const p = props(n); if (p.onClick || p.onMouseDown || p.onPointerDown || p.onKeyDown && n !== el) return true; }
    return false; };
  for (const b of document.querySelectorAll('button')) {
    if (!visible(b) || b.disabled) continue;
    const form = b.closest('form');
    if ((b.type === 'submit' && form) || handled(b) || b.closest('label,summary,details')) continue;
    out.push({ kind: 'button', text: (b.innerText || b.getAttribute('aria-label') || '').trim().slice(0, 60) });
  }
  for (const a of document.querySelectorAll('a')) {
    if (!visible(a)) continue;
    const href = a.getAttribute('href');
    if ((!href || href === '#' || href.startsWith('javascript:')) && !handled(a))
      out.push({ kind: 'link', text: (a.innerText || a.getAttribute('aria-label') || '').trim().slice(0, 60) });
  }
  return out;
}
"""

CONTACTS = """
() => {
  const text = []; const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
  for (let n = walker.nextNode(); n; n = walker.nextNode()) {
    if (n.parentElement.closest('a[href^="mailto:"],a[href^="tel:"],input,textarea,script,style,[data-qa-no-contact]')) continue;
    if (n.textContent.trim()) text.push(n.textContent);
  }
  return text.join('\\n');
}
"""

IMAGES = """
() => { const sizes = Object.fromEntries(performance.getEntriesByType('resource')
    .map((r) => [r.name, r.encodedBodySize || r.transferSize || 0]));
  return [...document.images].map((i) => ({ src: i.currentSrc || i.src, lazy: i.loading === 'lazy',
    below: i.getBoundingClientRect().top > innerHeight, w: i.naturalWidth, shown: i.clientWidth,
    sized: i.hasAttribute('width') && i.hasAttribute('height'), bytes: sizes[i.currentSrc || i.src] || 0 })); }
"""

# The logo (built-in mark or the organization's logo) must sit inside a link to home.
LOGO = """
(home) => { const marks = [...document.querySelectorAll('.orb-brand, .brand-logo')]
    .filter((m) => m.getBoundingClientRect().width > 0);
  if (!marks.length) return null;
  return marks.some((m) => { const a = m.closest('a[href]'); return a && new URL(a.href, location.href).href === home; }); }
"""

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


def sign_in(page: Page, base: str, username: str, password: str, user_id: str) -> None:
    # The first-run tour has its own test; here it would cover every screenshot.
    page.add_init_script(f"localStorage.setItem('smriti.tour.{user_id}', 'seen')")
    page.goto(base + "/")
    page.get_by_label("Username or e-mail").fill(username)
    page.get_by_label("Password").fill(password)
    page.get_by_role("button", name=re.compile("sign in", re.I)).click()
    # Signed in once a menu shows (the sidebar on wide screens, the bottom bar on phones).
    page.wait_for_function(
        "() => [...document.querySelectorAll('nav')].some((n) => n.offsetParent)", timeout=20_000
    )


def settle(page: Page) -> None:
    # Polling pages never go idle; the check goes on after the wait.
    with contextlib.suppress(Exception):
        page.wait_for_load_state("networkidle", timeout=10_000)
    page.wait_for_timeout(300)


def routes_for(role: str, seed: dict) -> list[str]:
    meeting = seed["meetings"][0]
    paths = ["/", "/conversations", "/search?q=partner", "/ask", "/actions", "/inbox", "/voice",
             "/settings", *[f"/settings/{s}" for s in SECTIONS], "/no-such-page"]  # fmt: skip
    if role == "member":  # the owner; admins get no meeting content (404 by design)
        paths += [f"/conversations/{m}" for m in seed["meetings"]]
        paths += [f"/conversations/{meeting}?tab={t}" for t in TABS]
    if role == "admin":
        paths += ["/settings/admin", "/admin/status", "/admin/performance", "/admin/organization",
                  "/admin/voice-enrollment", "/admin/users"]  # fmt: skip
    return paths


def crawl(page: Page, base: str, role: str, seed: dict, out: Path, shots: bool) -> list[dict]:
    pages: list[dict] = []
    console: list[str] = []
    failed: list[dict] = []
    page.on("console", lambda m: console.append(m.text) if m.type == "error" else None)
    page.on(
        "response",
        lambda r: (
            failed.append({"url": urlparse(r.url).path, "status": r.status})
            if "/api/" in r.url and r.status >= 400 and not EXPECTED.search(r.url)
            else None
        ),
    )
    queue = routes_for(role, seed)
    linked_from: dict[str, str] = {}  # a link found on a page -> the first page it was on
    seen: set[str] = set()
    home = base + "/"
    while queue and len(seen) < 120:
        path = queue.pop(0)
        if path in seen:
            continue
        seen.add(path)
        console.clear()
        failed.clear()
        page.set_viewport_size({"width": 1440, "height": 900})
        page.goto(base + path)
        settle(page)
        title = page.title()
        dead = page.evaluate(FIND_DEAD)
        text = page.evaluate(CONTACTS)
        body = page.inner_text("body")
        overflow = {}
        logo_missing = []
        for w in OVERFLOW_WIDTHS:
            page.set_viewport_size({"width": w, "height": 800})
            page.wait_for_timeout(250)
            sw = page.evaluate("document.documentElement.scrollWidth")
            if sw > w + 1:
                overflow[w] = sw
            if page.evaluate(LOGO, home) is False:
                logo_missing.append(w)
        images = page.evaluate(IMAGES)
        hrefs = page.eval_on_selector_all("a[href]", "els => els.map(e => e.getAttribute('href'))")
        bad_hrefs = sorted({h for h in hrefs if BAD_HREF.search(h)})
        for href in hrefs:
            full = urljoin(base + path, href)
            if full.startswith(base) and "/api/" not in full and not full.endswith(".json"):
                rel = full[len(base) :] or "/"
                if rel not in seen and rel not in queue and not rel.startswith("/signin"):
                    queue.append(rel)
                    linked_from.setdefault(rel, path)
        not_found = title.startswith("Page not found")
        footer_year = None
        if path == "/settings/help":
            footer_year = page.evaluate(
                "() => (document.querySelector('.app-footer')?.innerText.match(/© (\\d{4})/) || [])[1] || ''"
            )
        entry = {
            "role": role,
            "path": path,
            "title": title,
            "console_errors": list(dict.fromkeys(console))[:5],
            "failed_api": [f for f in failed if not (path == "/no-such-page" and f["status"] == 404)],
            "dead": dead,
            "plain_emails": sorted(set(EMAIL.findall(text))),
            "plain_phones": sorted({p.strip() for p in PHONE.findall(text) if len(re.sub(r"\D", "", p)) >= 10}),
            "placeholders": sorted(set(m.group(0) for m in PLACEHOLDER.finditer(body))),
            "overflow": overflow,
            "images": image_problems(images),
            "broken_link_from": linked_from.get(path) if not_found and path != "/no-such-page" else None,
            "bad_hrefs": bad_hrefs,
            "logo_missing": logo_missing,
            "footer_year": footer_year,
            "crashed": [],
        }  # fmt: skip
        if path == "/no-such-page":
            entry["not_found_page"] = (
                not_found and page.locator("a[href]", has_text="My Smriti").count() > 0
            )
        pages.append(entry)
        if shots:
            slug = path
            for n, m in enumerate(seed["meetings"], 1):
                slug = slug.replace(m, f"meeting{n}")
            slug = re.sub(r"[0-9a-f]{8}-[0-9a-f-]{27}", "id", slug)
            slug = re.sub(r"[^a-z0-9]+", "-", slug.lower()).strip("-") or "home"
            for scheme in ("light", "dark"):
                page.emulate_media(color_scheme=scheme)  # type: ignore[arg-type]
                for w in WIDTHS:
                    page.set_viewport_size({"width": w, "height": 900})
                    page.wait_for_timeout(200)
                    page.screenshot(
                        path=str(out / "shots" / f"{role}-{slug}-{w}-{scheme}.png"), full_page=True
                    )
                    if page.locator(CRASH).count():
                        entry["crashed"].append(f"{w}-{scheme}")
            page.emulate_media(color_scheme="light")
    return pages


def signin_checks(page: Page, base: str, out: Path, shots: bool) -> dict:
    """The sign-in page (public): sideways scrolling and the logo link at every check
    width, and screenshots in light and dark."""
    page.goto(base + "/")
    settle(page)
    overflow: dict[int, int] = {}
    logo_missing: list[int] = []
    for scheme in ("light", "dark") if shots else ("light",):
        page.emulate_media(color_scheme=scheme)  # type: ignore[arg-type]
        for w in sorted(set(WIDTHS + OVERFLOW_WIDTHS) if shots else OVERFLOW_WIDTHS):
            page.set_viewport_size({"width": w, "height": 900})
            page.wait_for_timeout(200)
            sw = page.evaluate("document.documentElement.scrollWidth")
            if w in OVERFLOW_WIDTHS and sw > w + 1:
                overflow[w] = sw
            if w in OVERFLOW_WIDTHS and page.evaluate(LOGO, base + "/") is not True:
                logo_missing.append(w)
            if shots and w in WIDTHS:
                page.screenshot(
                    path=str(out / "shots" / f"public-signin-{w}-{scheme}.png"), full_page=True
                )
    return {"overflow": overflow, "logo_missing": sorted(set(logo_missing))}


# First-load budget (14.19): a mid-range Android phone on 4G, as Lighthouse's mobile
# preset: CPU 4x slower, 1.6 Mbps down / 750 kbps up, 150 ms round trip, cold cache.
BUDGET_MS = 2500
SLOW_4G = {
    "offline": False,
    "latency": 150,
    "downloadThroughput": 1_600_000 / 8,
    "uploadThroughput": 750_000 / 8,
}

LCP = """
() => new Promise((done) => {
  let last = null;
  new PerformanceObserver((list) => { for (const e of list.getEntries()) last = e; })
    .observe({ type: "largest-contentful-paint", buffered: true });
  setTimeout(() => {
    const el = last && last.element;
    const what = el ? `${el.tagName.toLowerCase()}.${el.className}`.slice(0, 60) : "";
    const files = performance.getEntriesByType("resource")
      .map((r) => `${Math.round(r.startTime)}-${Math.round(r.responseEnd)} ${r.name.split("/").pop().slice(0, 40)}`);
    done({ ms: last ? last.startTime : 0, what, files });
  }, 500);
})
"""


FIRST_LOAD_RUNS = 3


def first_load(
    browser: Browser, base: str, path: str, sign_in_as: tuple[str, str, str] | None
) -> dict:
    """The median of FIRST_LOAD_RUNS cold loads (one slow run on a busy laptop must not
    stop a deploy by chance; a page that is really over budget fails every time)."""
    runs = [first_load_once(browser, base, path, sign_in_as) for _ in range(FIRST_LOAD_RUNS)]
    runs.sort(key=lambda r: r["lcp_ms"] if r["lcp_ms"] > 0 else 10**9)
    mid = dict(runs[len(runs) // 2])
    mid["runs_ms"] = [r["lcp_ms"] for r in runs]
    return mid


def first_load_once(
    browser: Browser, base: str, path: str, sign_in_as: tuple[str, str, str] | None
) -> dict:
    """Largest contentful paint of a cold load of `path` on a throttled phone."""
    context = browser.new_context(viewport={"width": 390, "height": 844}, device_scale_factor=2,
                                  is_mobile=True, has_touch=True)  # fmt: skip
    page = context.new_page()
    if sign_in_as:  # sign in unthrottled, then measure a cold reload of the page
        sign_in(page, base, *sign_in_as)
    cdp = context.new_cdp_session(page)
    cdp.send("Network.enable")
    cdp.send("Network.setCacheDisabled", {"cacheDisabled": True})
    cdp.send("Network.emulateNetworkConditions", SLOW_4G)
    cdp.send("Emulation.setCPUThrottlingRate", {"rate": 4})
    page.goto(base + path, wait_until="load")
    with contextlib.suppress(Exception):
        page.wait_for_load_state("networkidle", timeout=15_000)
    lcp_entry = page.evaluate(LCP)
    lcp = lcp_entry["ms"]
    nav = page.evaluate(
        "() => { const n = performance.getEntriesByType('navigation')[0];"
        " return { load: n.loadEventEnd, bytes: performance.getEntriesByType('resource')"
        ".reduce((s, r) => s + (r.transferSize || 0), n.transferSize || 0) }; }"
    )
    context.close()
    return {"path": path, "lcp_ms": round(lcp), "load_ms": round(nav["load"]),
            "kb": round(nav["bytes"] / 1024), "ok": 0 < lcp <= BUDGET_MS,
            "largest": lcp_entry["what"], "files": lcp_entry["files"]}  # fmt: skip


def site_checks(page: Page, base: str) -> dict:
    page.goto(base + "/robots.txt")
    robots = page.inner_text("body") if page.url.endswith("robots.txt") else ""
    page.goto(base + "/")
    settle(page)
    meta = page.evaluate(
        """() => Object.fromEntries([...document.querySelectorAll('meta[name],meta[property]')]
             .map(m => [m.getAttribute('name') || m.getAttribute('property'), m.content]))"""
    )
    footer = page.evaluate(
        "() => (document.querySelector('.app-footer')?.innerText.match(/© (\\d{4})/) || [])[1] || ''"
    )
    return {
        "signin_footer_year": footer,
        "robots_disallows_all": bool(re.search(r"Disallow:\s*/\s*$", robots, re.M)),
        "noindex": "noindex" in (meta.get("robots") or ""),
        "description": bool(meta.get("description")),
        "og_image": bool(meta.get("og:image")),
        "signin_title": page.title(),
    }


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
    for load in site.get("first_load", []):
        if not load["ok"]:
            out.append(
                f"site: first load of {load['path']} over {BUDGET_MS} ms on a phone over 4G: {load['lcp_ms']} ms ({load['largest']})"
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


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--base-url", required=True)
    parser.add_argument("--seed", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--no-shots", action="store_true")
    args = parser.parse_args()
    seed = json.loads(args.seed.read_text())
    (args.out / "shots").mkdir(parents=True, exist_ok=True)
    chrome = os.path.expanduser("~/.cache/ms-playwright/chromium-1248/chrome-linux64/chrome")
    started = time.time()
    with sync_playwright() as p:
        browser = p.chromium.launch(executable_path=chrome if os.path.exists(chrome) else None)
        site = site_checks(browser.new_page(), args.base_url)
        site["signin"] = signin_checks(
            browser.new_page(), args.base_url, args.out, not args.no_shots
        )
        member = ("qa-member", seed["password"], seed["member_id"])
        site["first_load"] = [
            first_load(browser, args.base_url, "/", None),  # the sign-in page
            first_load(browser, args.base_url, "/", member),  # My Smriti
            first_load(browser, args.base_url, f"/conversations/{seed['meetings'][0]}", member),
        ]
        pages: list[dict] = []
        for role, user in (("member", "qa-member"), ("admin", "qa-admin")):
            context = browser.new_context()
            page = context.new_page()
            sign_in(page, args.base_url, user, seed["password"], seed[f"{role}_id"])
            pages += crawl(page, args.base_url, role, seed, args.out, not args.no_shots)
            context.close()
        browser.close()
    found = problems(pages, site)
    report = {
        "site": site,
        "pages": pages,
        "problems": found,
        "seconds": round(time.time() - started),
    }
    (args.out / "report.json").write_text(json.dumps(report, indent=1, ensure_ascii=False))
    lines = [f"# App check: {len(pages)} pages, {len(found)} problem(s)", "", "## Site", ""]
    lines += [f"- {k}: {v}" for k, v in site.items()]
    lines += ["", "## Pages", "", "| Role | Path | Title |", "|---|---|---|"]
    lines += [f"| {p['role']} | `{p['path']}` | {p['title']} |" for p in pages]
    lines += ["", "## Problems", ""] + [f"- {x}" for x in found or ["none"]]
    (args.out / "report.md").write_text("\n".join(lines) + "\n")
    print("\n".join(lines[-len(found) - 1 :]) if found else "app check: no problems")
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main())
