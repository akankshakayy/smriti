# ruff: noqa: E501  (the card's HTML and CSS kept on readable lines)
"""The sign-in page's link-preview image (14.18): web/public/og-image.png, 1200x630.

An original card (the Smriti mark, the name, one line about it) drawn as HTML with the
bundled Nunito font and rendered in Chromium. No meeting content, no photos.

    uv run --no-project --with playwright python -I scripts/og_image.py
"""

import os
import sys
import tempfile
from pathlib import Path

from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[1]
FONT = ROOT / "web/node_modules/@fontsource-variable/nunito/files/nunito-latin-wght-normal.woff2"
OUT = ROOT / "web/public/og-image.png"

HTML = f"""<!doctype html><html><head><style>
@font-face {{ font-family: Nunito; src: url("{FONT.as_uri()}") format("woff2"); font-weight: 200 1000; }}
html, body {{ margin: 0; width: 1200px; height: 630px; background: #efe9dc; font-family: Nunito, sans-serif; }}
.card {{ box-sizing: border-box; width: 1200px; height: 630px; padding: 88px 96px; display: flex;
  flex-direction: column; justify-content: space-between; color: #1c2420; }}
.mark {{ width: 120px; height: 120px; border-radius: 44px; background: #0b4f3a; display: grid; place-items: center; }}
h1 {{ font-size: 96px; font-weight: 900; margin: 0; letter-spacing: -1px; }}
p {{ font-size: 40px; font-weight: 600; margin: 12px 0 0; max-width: 900px; line-height: 1.3; color: #5a6058; }}
.wave {{ position: absolute; right: 96px; bottom: 96px; }}
</style></head><body><div class="card">
<div class="mark"><svg width="64" height="64" viewBox="0 0 24 24" fill="none">
<path d="M4 14c2-5 4-5 6 0s4 5 6 0 3-4 4-2" stroke="#fff" stroke-width="2.6" stroke-linecap="round" stroke-linejoin="round"/>
<circle cx="12" cy="6" r="1.8" fill="#e34234"/></svg></div>
<div><h1>Smriti</h1><p>Meetings remembered: transcripts, summaries and action points, every point with its source.</p></div>
</div></body></html>"""


def main() -> int:
    chrome = os.path.expanduser("~/.cache/ms-playwright/chromium-1248/chrome-linux64/chrome")
    with sync_playwright() as p:
        browser = p.chromium.launch(executable_path=chrome if os.path.exists(chrome) else None)
        page = browser.new_page(viewport={"width": 1200, "height": 630})
        with tempfile.TemporaryDirectory() as tmp:
            card = Path(tmp) / "card.html"  # a file page may load the local font
            card.write_text(HTML)
            page.goto(card.as_uri())
            page.evaluate("document.fonts.ready")
            page.wait_for_timeout(300)
            page.screenshot(path=str(OUT))
        browser.close()
    print(f"wrote {OUT.relative_to(ROOT)} ({OUT.stat().st_size // 1024} KB)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
