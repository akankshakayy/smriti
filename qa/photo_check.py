"""Profile photo check in a real browser (plan 14.16), for a local copy or the live site.

For each test photo (qa/photos.py) at 390 px and 1440 px: sign in as a member, open
Settings > Profile, choose the file, and record what the person sees (the message on
the page), the photo request and its response (method, path, status, error body,
bytes sent), console errors, and whether the new photo shows at once in the page header
(phones) or the sidebar (computers) and Settings. Then "Remove photo" is checked. Prints a JSON
report (no credentials, no image data) and saves screenshots.

    QA_USERNAME=... QA_PASSWORD=... uv run --no-project --with playwright python -I \\
        qa/photo_check.py --base-url http://127.0.0.1:8011 --photos <dir> --out <dir>

Exit code 0 only when every file was saved and shown, and removal worked.
"""

import argparse
import contextlib
import json
import os
import sys
import time
from pathlib import Path

from playwright.sync_api import Page, sync_playwright

FILES = ["phone.jpg", "screenshot.png", "iphone.heic", "photo.webp", "tiny.png"]
VIEWPORTS = {"phone-390": (390, 844), "desktop-1440": (1440, 900)}
CHROMIUM = Path.home() / ".cache/ms-playwright/chromium-1248/chrome-linux64/chrome"


def sign_in(page: Page, base: str, username: str, password: str) -> None:
    page.goto(f"{base}/")
    page.get_by_label("Username or e-mail").fill(username)
    page.get_by_label("Password").fill(password)
    page.get_by_role("button", name="Sign in").click()
    page.wait_for_url(lambda u: "signin" not in u and u.rstrip("/") != base or True, timeout=15000)
    page.wait_for_selector(".shell", timeout=20000)
    # The first-run tour covers the page for a new account: close it.
    skip = page.get_by_role("button", name="Skip")
    try:
        skip.wait_for(timeout=5000)
        skip.click()
    except Exception:  # noqa: BLE001 - already seen on this browser
        pass


def shown_photos(page: Page) -> dict[str, str | None]:
    """src of the photo in each place (None = initials shown)."""
    out: dict[str, str | None] = {}
    for name, selector in {
        "settings": ".profile-photo img",
        "sidebar": ".user-chip .avatar img",
        "header": ".topbar .avatar img",
    }.items():
        el = page.query_selector(selector)
        visible = el is not None and el.is_visible()
        out[name] = el.get_attribute("src") if visible else None
    return out


def pixel_of(page: Page, selector: str) -> list[int] | None:
    """The centre pixel of a shown photo, to tell two photos apart."""
    return page.evaluate(
        """(sel) => {
          const img = document.querySelector(sel);
          if (!img || !img.complete || !img.naturalWidth) return null;
          const c = document.createElement('canvas');
          c.width = img.naturalWidth; c.height = img.naturalHeight;
          const x = c.getContext('2d'); x.drawImage(img, 0, 0);
          return Array.from(x.getImageData(c.width >> 1, c.height >> 1, 1, 1).data);
        }""",
        selector,
    )


def try_file(page: Page, base: str, photo: Path, shots: Path, tag: str) -> dict:
    requests: list[dict] = []
    console: list[str] = []

    def on_response(resp) -> None:  # noqa: ANN001
        req = resp.request
        if "/api/me/photo" in req.url and req.method in ("POST", "PUT"):
            body = ""
            with contextlib.suppress(Exception):
                body = resp.text()[:300]
            size = int(req.all_headers().get("content-length") or 0)  # whole form
            requests.append({"method": req.method, "path": req.url.split("/api", 1)[-1],
                             "status": resp.status, "body": body, "bytes_sent": size})  # fmt: skip

    page.on("response", on_response)
    page.on("console", lambda m: console.append(m.text[:300]) if m.type == "error" else None)
    page.on("pageerror", lambda e: console.append(f"pageerror: {str(e)[:300]}"))
    page.goto(f"{base}/settings/profile")
    page.wait_for_selector(".profile-row", timeout=15000)
    before = shown_photos(page)
    page.set_input_files("input[type=file][aria-label='Choose a photo']", str(photo))
    # The crop step (from 14.16): confirm the default square crop when it appears.
    save = page.get_by_role("button", name="Save photo")
    try:
        save.wait_for(timeout=20000)
        save.click()
    except Exception:  # noqa: BLE001 - the old page has no crop step
        pass
    message = ""
    deadline = time.time() + 30
    while time.time() < deadline:
        alert = page.query_selector("[role=alert]")
        status = page.query_selector(".settings-hint[role=status]")
        if alert and alert.inner_text().strip():
            message = "error: " + alert.inner_text().strip()
            break
        if status and "Photo saved" in status.inner_text():
            message = status.inner_text().strip()
            break
        time.sleep(0.3)
    page.wait_for_timeout(1500)
    after = shown_photos(page)
    page.screenshot(path=str(shots / f"{tag}-{photo.stem}.png"), full_page=False)
    page.remove_listener("response", on_response)
    changed = {k: after[k] is not None and after[k] != before[k] for k in after}
    return {
        "file": photo.name,
        "file_kb": round(photo.stat().st_size / 1024, 1),
        "user_sees": message or "(nothing)",
        "requests": requests,
        "console_errors": console,
        "photo_shown": {k: v is not None for k, v in after.items()},
        "photo_changed": changed,
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base-url", required=True)
    ap.add_argument("--photos", type=Path, required=True)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--chromium", type=Path, default=CHROMIUM)
    args = ap.parse_args()
    username, password = os.environ["QA_USERNAME"], os.environ["QA_PASSWORD"]
    base = args.base_url.rstrip("/")
    args.out.mkdir(parents=True, exist_ok=True)
    report: dict = {"base_url": base, "runs": []}
    ok = True
    with sync_playwright() as p:
        launch = {"executable_path": str(args.chromium)} if args.chromium.exists() else {}
        browser = p.chromium.launch(**launch)
        for tag, (w, h) in VIEWPORTS.items():
            ctx = browser.new_context(viewport={"width": w, "height": h},
                                      is_mobile=w < 600, has_touch=w < 600)  # fmt: skip
            page = ctx.new_page()
            sign_in(page, base, username, password)
            results = []
            for name in FILES:
                r = try_file(page, base, args.photos / name, args.out, tag)
                results.append(r)
                # Phones: header + Settings (the sidebar is a closed drawer);
                # computers: sidebar + Settings (no header bar).
                where = ["settings", "header" if w <= 900 else "sidebar"]
                good = r["user_sees"].startswith("Photo saved") and all(
                    r["photo_shown"][k] and r["photo_changed"][k] for k in where
                )
                ok &= good
                r["ok"] = good
            # Remove photo.
            page.goto(f"{base}/settings/profile")
            removed = False
            page.wait_for_selector(".profile-row", timeout=15000)
            button = page.get_by_role("button", name="Remove photo")
            with contextlib.suppress(Exception):
                button.wait_for(timeout=10000)
            if button.count():
                button.click()
                page.get_by_role("dialog").get_by_role("button", name="Remove photo").click()
                page.wait_for_timeout(1500)
                removed = all(v is None for v in shown_photos(page).values())
            ok &= removed
            run = {"viewport": tag, "files": results, "remove_photo_works": removed}
            report["runs"].append(run)
            ctx.close()
        browser.close()
    report["all_ok"] = ok
    print(json.dumps(report, indent=1))
    (args.out / "report.json").write_text(json.dumps(report, indent=1))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
