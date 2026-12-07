"""Synthetic test photos for the profile photo check (plan 14.16): the kinds of file
people really pick, made here so no real photo is ever committed.

    uv run --no-project --with pillow --with pillow-heif python -I qa/photos.py <out dir>

- phone.jpg      4032x3024 camera-size JPEG (~4 MB), EXIF orientation 6 (portrait,
                 stored sideways, as phones do)
- screenshot.png 2880x1800 PNG screenshot (several MB)
- iphone.heic    4032x3024 HEIC, as an iPhone saves it
- photo.webp     1600x1200 WebP
- tiny.png       64x64 PNG
"""

import random
import sys
from pathlib import Path

from PIL import Image, ImageDraw


def scene(w: int, h: int, seed: int, noise: int) -> Image.Image:
    """Bands, a face-like circle and pixel noise (noise keeps JPEGs camera-sized)."""
    rnd = random.Random(seed)
    img = Image.new("RGB", (w, h))
    draw = ImageDraw.Draw(img)
    for y in range(0, h, 40):
        colour = (rnd.randrange(60, 200), rnd.randrange(60, 200), 150)
        draw.rectangle([0, y, w, y + 40], fill=colour)
    r = min(w, h) // 4
    draw.ellipse([w // 2 - r, h // 2 - r, w // 2 + r, h // 2 + r], fill=(230, 180, 140))
    if noise:
        grain = Image.effect_noise((w, h), noise).convert("RGB")
        img = Image.blend(img, grain, 0.35)
    return img


def main(out: Path) -> None:
    out.mkdir(parents=True, exist_ok=True)
    phone = scene(4032, 3024, 1, 30)
    exif = Image.Exif()
    exif[0x0112] = 6  # Orientation: rotate 90 CW to display
    exif[0x010F] = "SyntheticCam"
    phone.save(out / "phone.jpg", quality=88, exif=exif)
    scene(2880, 1800, 2, 25).save(out / "screenshot.png", optimize=False)
    from pillow_heif import register_heif_opener

    register_heif_opener()
    scene(4032, 3024, 3, 12).save(out / "iphone.heic", quality=50)
    scene(1600, 1200, 4, 30).save(out / "photo.webp", quality=85)
    scene(64, 64, 5, 0).save(out / "tiny.png")
    for f in sorted(out.iterdir()):
        print(f"{f.name:15} {f.stat().st_size / 1024:9.1f} KB")


if __name__ == "__main__":
    main(Path(sys.argv[1] if len(sys.argv) > 1 else "qa/out/photos"))
