# ruff: noqa: E501  (browser-side JavaScript kept on readable lines)
"""Crawl the running app in a real browser (14.18 / 14.21), as member and as admin.

For every route (the known ones plus every internal link found on them) it records:
the tab title, console errors, API calls that failed (4xx/5xx), buttons and links that
do nothing (no click handler, not a submit button, no href), e-mail addresses and phone
numbers shown without a mailto:/tel: link, placeholder text (lorem, TODO, FIXME), images
not in WebP/AVIF/SVG or not lazy below the fold, and sideways scrolling at 360 and
390 px. Screenshots at 360/390/768/1024/1440 px in light and dark. Also: robots.txt,
the noindex meta, the sign-in link preview and the 404 page.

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
OVERFLOW_WIDTHS = [360, 390]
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
() => [...document.images].map((i) => ({ src: i.currentSrc || i.src, lazy: i.loading === 'lazy',
  below: i.getBoundingClientRect().top > innerHeight, w: i.naturalWidth, shown: i.clientWidth }))
"""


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
    seen: set[str] = set()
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
        for w in OVERFLOW_WIDTHS:
            page.set_viewport_size({"width": w, "height": 800})
            page.wait_for_timeout(250)
            sw = page.evaluate("document.documentElement.scrollWidth")
            if sw > w + 1:
                overflow[w] = sw
        images = page.evaluate(IMAGES)
        for href in page.eval_on_selector_all(
            "a[href]", "els => els.map(e => e.getAttribute('href'))"
        ):
            full = urljoin(base + path, href)
            if full.startswith(base) and "/api/" not in full and not full.endswith(".json"):
                rel = full[len(base) :] or "/"
                if rel not in seen and rel not in queue and not rel.startswith("/signin"):
                    queue.append(rel)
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
            "images": [i for i in images if not re.search(r"\.(webp|avif|svg)(\?|$)|^data:|^blob:", i["src"])
                       or (i["below"] and not i["lazy"])],
        }  # fmt: skip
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
            page.emulate_media(color_scheme="light")
    return pages


def signin_shots(page: Page, base: str, out: Path) -> dict:
    """The sign-in page (public): screenshots, and sideways scrolling at 360/390."""
    page.goto(base + "/")
    settle(page)
    overflow = {}
    for scheme in ("light", "dark"):
        page.emulate_media(color_scheme=scheme)  # type: ignore[arg-type]
        for w in WIDTHS:
            page.set_viewport_size({"width": w, "height": 900})
            page.wait_for_timeout(200)
            sw = page.evaluate("document.documentElement.scrollWidth")
            if w in OVERFLOW_WIDTHS and sw > w + 1:
                overflow[w] = sw
            page.screenshot(
                path=str(out / "shots" / f"public-signin-{w}-{scheme}.png"), full_page=True
            )
    return overflow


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


def first_load(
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
    return {
        "robots_disallows_all": bool(re.search(r"Disallow:\s*/\s*$", robots, re.M)),
        "noindex": "noindex" in (meta.get("robots") or ""),
        "description": bool(meta.get("description")),
        "og_image": bool(meta.get("og:image")),
        "signin_title": page.title(),
    }


def problems(pages: list[dict], site: dict) -> list[str]:
    out = []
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
        if not p["title"] or p["title"].strip().lower() == "smriti":
            out.append(f"{where}: no page title ({p['title']!r})")
    for load in site.get("first_load", []):
        if not load["ok"]:
            out.append(
                f"site: first load of {load['path']} over {BUDGET_MS} ms on a phone over 4G: {load['lcp_ms']} ms ({load['largest']})"
            )
    if site.get("signin_overflow"):
        out.append(f"site: sign-in page sideways scroll {site['signin_overflow']}")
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
        site["signin_overflow"] = (
            {} if args.no_shots else signin_shots(browser.new_page(), args.base_url, args.out)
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
