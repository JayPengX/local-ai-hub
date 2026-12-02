"""Make the .ico files for the desktop shortcuts (run with the hub's .venv).

    .venv\\Scripts\\python scripts\\make_icons.py [--show-art ..\\neverending-lane\\assets\\art\\title.webp]
"""

from __future__ import annotations

import argparse
from pathlib import Path

from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "tray" / "icons"
SIZES = [(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)]


def rounded(img: Image.Image, radius: float = 0.22) -> Image.Image:
    s = img.size[0]
    mask = Image.new("L", img.size, 0)
    ImageDraw.Draw(mask).rounded_rectangle([0, 0, s - 1, s - 1], radius=int(s * radius), fill=255)
    out = img.convert("RGBA")
    out.putalpha(mask)
    return out


def hub_icon() -> Image.Image:
    s = 256
    img = Image.new("RGBA", (s, s), (18, 16, 24, 255))
    d = ImageDraw.Draw(img)
    d.ellipse([60, 60, 196, 196], outline=(232, 211, 173, 255), width=20)
    d.ellipse([110, 110, 146, 146], fill=(232, 211, 173, 255))
    return rounded(img)


def show_icon(art: Path) -> Image.Image:
    im = Image.open(art).convert("RGB")
    w, h = im.size
    side = int(h * 0.8)
    cx = int(w * 0.72)  # the lighthouse side of the title painting
    left = max(0, min(w - side, cx - side // 2))
    return rounded(im.crop((left, 0, left + side, side)).resize((256, 256), Image.LANCZOS))


def main() -> None:
    ap = argparse.ArgumentParser()
    default_art = ROOT.parent / "neverending-lane" / "assets" / "art" / "title.webp"
    ap.add_argument("--show-art", default=str(default_art))
    args = ap.parse_args()
    OUT.mkdir(parents=True, exist_ok=True)
    hub_icon().save(OUT / "hub.ico", sizes=SIZES)
    art = Path(args.show_art)
    if art.exists():
        show_icon(art).save(OUT / "neverending-lane.ico", sizes=SIZES)
    print("icons written to", OUT)


if __name__ == "__main__":
    main()
