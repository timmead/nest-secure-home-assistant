"""Render every PNG icon and logo from icon.svg.

Run from the repository root (any Python 3.10+ with Pillow and resvg-py):
    python -m venv /tmp/brandvenv && /tmp/brandvenv/bin/pip install pillow resvg-py
    /tmp/brandvenv/bin/python assets/brand/build.py

icon.svg is the master. Edit it, re-run this script, and commit the PNGs.
The logo's wordmark uses a system sans-serif font, so it can differ slightly
between machines.
"""
from __future__ import annotations

import io
import re
from pathlib import Path

import resvg_py
from PIL import Image

ROOT = Path(__file__).resolve().parents[2]
MASTER = ROOT / "assets/brand/icon.svg"

_svg = MASTER.read_text(encoding="utf-8")
SHIELD = re.search(r"<path\b.*?/>", _svg, re.S).group(0)
# The shield's painted extent inside icon.svg's 200x200 canvas (stroke included).
TIGHT = (26.5, 12.0, 147.0, 177.0)  # x, y, w, h (measured)


def _square_viewbox(margin: float) -> str:
    """A square viewBox around the shield with `margin` (fraction of side) on each edge."""
    x, y, w, h = TIGHT
    side = max(w, h) / (1 - 2 * margin)
    cx, cy = x + w / 2, y + h / 2
    return f"{cx - side / 2:.2f} {cy - side / 2:.2f} {side:.2f} {side:.2f}"


def _render(svg: str, width: int, height: int, background: str | None = None) -> Image.Image:
    png = bytes(resvg_py.svg_to_bytes(svg_string=svg, width=width, height=height,
                                      background=background))
    return Image.open(io.BytesIO(png))


def icon(size: int, margin: float, background: str | None = None) -> Image.Image:
    svg = (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="{_square_viewbox(margin)}">'
           f"{SHIELD}</svg>")
    image = _render(svg, size, size, background)
    return image.convert("RGB") if background else image


def logo(width: int = 250, height: int = 100) -> Image.Image:
    """Shield on the left, two-line wordmark on the right, transparent background.

    The wordmark is a mid grey so it stays legible on light and dark themes.
    """
    x, y, w, h = TIGHT
    pad = 8
    scale = (height - 2 * pad) / h
    tx, ty = pad - x * scale, pad - y * scale
    svg = (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {width} {height}">'
        f'<g transform="translate({tx:.2f} {ty:.2f}) scale({scale:.4f})">{SHIELD}</g>'
        '<g font-family="Helvetica Neue, Helvetica, Arial, sans-serif" fill="#64757E">'
        '<text x="90" y="45" font-size="25" font-weight="700">Secure Alarm</text>'
        '<text x="90" y="74" font-size="25" font-weight="400">Companion</text>'
        "</g></svg>"
    )
    return _render(svg, width, height)


def main() -> None:
    outputs = {
        # Home Assistant app store page (icon 1:1, logo about 250x100).
        "app/secure_alarm_companion/icon.png": icon(128, 0.04),
        "app/secure_alarm_companion/logo.png": logo(),
        # Integration brand images, served locally on Home Assistant 2026.3+.
        "custom_components/secure_alarm_companion/brand/icon.png": icon(256, 0.04),
        "custom_components/secure_alarm_companion/brand/icon@2x.png": icon(512, 0.04),
        # iOS app icon: opaque, the system applies its own corner mask.
        "assets/brand/ios-icon-1024.png": icon(1024, 0.17, background="#FFFFFF"),
    }
    for rel, image in outputs.items():
        path = ROOT / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        image.save(path, optimize=True)
        print(f"{rel}: {image.size[0]}x{image.size[1]} {image.mode}")


if __name__ == "__main__":
    main()
