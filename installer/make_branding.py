#!/usr/bin/env python3
"""Generate DeckDeck installer wizard branding images (24-bit BMP).

The images are used by Inno Setup (installer/DeckDeck.iss):

    branding/wizard-large.bmp   410x797   left-side image (modern wizard style)
    branding/wizard-small.bmp   138x138   small image (welcome / finish pages)

Inno Setup scales both images down automatically (to 164x314 and 55x55 at
100% DPI), so they are rendered at high resolution and downsampled with
LANCZOS for crisp edges.

Requirements: Python 3.9+, Pillow, Windows fonts (Segoe UI family).

Usage:
    python installer/make_branding.py
    python installer/make_branding.py --version 4.3.0 --preview-dir some/dir
"""

from __future__ import annotations

import argparse
import math
import sys
from pathlib import Path

try:
    from PIL import Image, ImageChops, ImageDraw, ImageFilter, ImageFont
except ImportError:  # pragma: no cover
    sys.exit("Pillow is required: python -m pip install pillow")

BASE_DIR = Path(__file__).resolve().parent
ROOT_DIR = BASE_DIR.parent
ICON_PNG = ROOT_DIR / "assets" / "icon.png"
OUT_DIR = BASE_DIR / "branding"

FONT_DIR = Path(r"C:\Windows\Fonts")
FONT_BOLD = FONT_DIR / "segoeuib.ttf"
FONT_SEMIBOLD = FONT_DIR / "seguisb.ttf"
FONT_REGULAR = FONT_DIR / "segoeui.ttf"

# Palette (matches the app icon / UI accents)
BG = (10, 14, 22)  # #0A0E16
BLUE = (59, 130, 246)  # #3B82F6
VIOLET = (139, 92, 246)  # #8B5CF6
CYAN = (34, 211, 238)  # #22D3EE
PINK = (236, 72, 153)  # #EC4899

LARGE_W, LARGE_H = 410, 797
SMALL_W, SMALL_H = 138, 138


# --------------------------------------------------------------------------- #
# Background helpers
# --------------------------------------------------------------------------- #
def add_glow(img, cx, cy, rx, ry, color, intensity, falloff=2.3, scale=1):
    """Screen a soft elliptical gaussian glow onto an RGB image.

    Coordinates and radii are given in design units and multiplied by *scale*.
    The glow mask is computed at 1/4 resolution and upscaled bicubically,
    which keeps the pure-Pillow implementation fast and perfectly smooth.
    """
    w, h = img.size
    cx_px, cy_px = cx * scale, cy * scale
    rx_px, ry_px = rx * scale, ry * scale
    step = 4
    lw, lh = max(8, (w + step - 1) // step), max(8, (h + step - 1) // step)
    mask = Image.new("L", (lw, lh), 0)
    px = mask.load()
    inv_rx = 1.0 / rx_px
    inv_ry = 1.0 / ry_px
    for y in range(lh):
        dy = ((y + 0.5) * step - cy_px) * inv_ry
        dy2 = dy * dy
        base = -falloff * dy2
        for x in range(lw):
            dx = ((x + 0.5) * step - cx_px) * inv_rx
            v = math.exp(base - falloff * dx * dx)
            if v > 0.002:
                px[x, y] = min(255, int(round(v * intensity * 255)))
    mask = mask.resize((w, h), Image.Resampling.BICUBIC)
    glow = Image.new("RGB", (w, h), color)
    glow = ImageChops.multiply(glow, Image.merge("RGB", (mask, mask, mask)))
    return ImageChops.screen(img, glow)


def bottom_fade(img, start_frac, strength):
    """Darken the bottom part of an RGB image towards BG for footer contrast."""
    w, h = img.size
    y0 = int(h * start_frac)
    grad = Image.linear_gradient("L").resize((w, h - y0), Image.Resampling.BILINEAR)
    grad = grad.point(lambda v: int(v * strength))
    mask = Image.new("L", (w, h), 0)
    mask.paste(grad, (0, y0))
    dark = Image.new("RGB", (w, h), BG)
    return Image.composite(dark, img, mask)


# --------------------------------------------------------------------------- #
# Foreground helpers
# --------------------------------------------------------------------------- #
def alpha_over(img, color, alpha_mask):
    """Alpha-composite a solid colour with the given L mask over an RGBA image."""
    layer = Image.new("RGBA", img.size, color + (0,))
    layer.putalpha(alpha_mask)
    return Image.alpha_composite(img, layer)


def add_icon(img, icon_path, cx, cy, size, scale, glow=0.55, shadow=0.55):
    """Composite the app icon with a soft coloured glow and a drop shadow."""
    w, h = img.size
    icon = Image.open(icon_path).convert("RGBA")
    side = int(round(size * scale))
    icon = icon.resize((side, side), Image.Resampling.LANCZOS)
    alpha = icon.getchannel("A")
    gx = int(round(cx * scale - side / 2))
    gy = int(round(cy * scale - side / 2))

    # coloured glow behind the icon
    if glow > 0:
        glow_mask = Image.new("L", (w, h), 0)
        glow_mask.paste(alpha, (gx, gy))
        glow_mask = glow_mask.filter(ImageFilter.GaussianBlur(10 * scale))
        glow_mask = glow_mask.point(lambda v: min(255, int(v * glow * 1.7)))
        img = alpha_over(img, (96, 165, 250), glow_mask)

    # drop shadow
    if shadow > 0:
        sh_mask = Image.new("L", (w, h), 0)
        sh_mask.paste(alpha, (gx, gy + int(round(5 * scale))))
        sh_mask = sh_mask.filter(ImageFilter.GaussianBlur(7 * scale))
        sh_mask = sh_mask.point(lambda v: int(v * shadow))
        img = alpha_over(img, (0, 0, 0), sh_mask)

    layer = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    layer.paste(icon, (gx, gy), icon)
    return Image.alpha_composite(img, layer)


def gradient_image(size, stops, horizontal=False):
    """Build a linear multi-stop RGB gradient image of the given size."""
    w, h = size
    stops = sorted(stops, key=lambda s: s[0])
    n = 256
    line = Image.new("RGB", (n, 1) if horizontal else (1, n))
    px = line.load()
    for i in range(n):
        t = i / (n - 1)
        seg = stops[-1]
        for (t0, c0), (t1, c1) in zip(stops, stops[1:]):
            if t <= t1:
                u = 0.0 if t1 == t0 else (t - t0) / (t1 - t0)
                u = min(1.0, max(0.0, u))
                seg = (0, tuple(int(round(c0[k] + (c1[k] - c0[k]) * u)) for k in range(3)))
                break
        if horizontal:
            px[i, 0] = seg[1]
        else:
            px[0, i] = seg[1]
    return line.resize((w, h), Image.Resampling.BILINEAR)


def draw_text(img, text, font_path, size, cx, cy, scale, fill=None, gradient=None,
              max_width=None, shadow=None):
    """Draw centred text with optional vertical gradient and blurred shadow.

    size / cx / cy / max_width are in design units; *scale* converts to pixels.
    Returns (img, bbox_px).
    """
    px_size = max(8, int(round(size * scale)))
    font = ImageFont.truetype(str(font_path), px_size)
    l, t, r, b = font.getbbox(text)
    w, h = r - l, b - t
    if max_width is not None and w > max_width * scale:
        px_size = max(8, int(px_size * (max_width * scale) / w))
        font = ImageFont.truetype(str(font_path), px_size)
        l, t, r, b = font.getbbox(text)
        w, h = r - l, b - t
    x = int(round(cx * scale - w / 2 - l))
    y = int(round(cy * scale - h / 2 - t))

    mask = Image.new("L", img.size, 0)
    ImageDraw.Draw(mask).text((x, y), text, font=font, fill=255)

    if shadow:
        dx, dy, blur, opacity = shadow
        sh_mask = Image.new("L", img.size, 0)
        ImageDraw.Draw(sh_mask).text(
            (x + int(round(dx * scale)), y + int(round(dy * scale))),
            text, font=font, fill=255,
        )
        sh_mask = sh_mask.filter(ImageFilter.GaussianBlur(blur * scale))
        sh_mask = sh_mask.point(lambda v: min(255, int(v * opacity)))
        img = alpha_over(img, (0, 0, 0), sh_mask)

    if gradient is not None:
        top, bottom = y + t, y + b
        grad = gradient_image((img.size[0], max(1, bottom - top)), gradient, horizontal=False)
        full = Image.new("RGB", img.size, gradient[0][1])
        full.paste(grad, (0, top))
        img.paste(full.convert("RGBA"), (0, 0), mask)
    else:
        img.paste(Image.new("RGBA", img.size, fill + (255,)), (0, 0), mask)
    return img, (x + l, y + t, w, h)


def draw_rounded_bar(img, cx, cy, width, height, scale, stops, glow_color=None):
    """Draw a rounded horizontal gradient bar (anti-aliased via supersampling)."""
    w, h = img.size
    bw, bh = int(round(width * scale)), int(round(height * scale))
    x0 = int(round(cx * scale - bw / 2))
    y0 = int(round(cy * scale - bh / 2))
    mask = Image.new("L", (w, h), 0)
    ImageDraw.Draw(mask).rounded_rectangle(
        [x0, y0, x0 + bw - 1, y0 + bh - 1], radius=max(1, bh // 2), fill=255
    )
    if glow_color is not None:
        glow_mask = mask.filter(ImageFilter.GaussianBlur(5 * scale))
        glow_mask = glow_mask.point(lambda v: min(255, int(v * 0.5)))
        img = alpha_over(img, glow_color, glow_mask)
    grad = gradient_image((bw, bh), stops, horizontal=True)
    full = Image.new("RGB", (w, h), BG)
    full.paste(grad, (x0, y0))
    img.paste(full.convert("RGBA"), (0, 0), mask)
    return img


def draw_hline(img, cx, cy, width, thickness, color, alpha, scale):
    overlay = Image.new("RGBA", img.size, (0, 0, 0, 0))
    d = ImageDraw.Draw(overlay)
    x0 = int(round((cx - width / 2) * scale))
    x1 = int(round((cx + width / 2) * scale))
    y = int(round(cy * scale))
    d.line([(x0, y), (x1, y)], fill=color + (alpha,), width=max(1, int(round(thickness * scale))))
    return Image.alpha_composite(img, overlay)


def finish(img, w, h, scale, noise=2.2):
    """Downsample to the final size and add subtle dithering (anti-banding)."""
    out = img.convert("RGB").resize((w, h), Image.Resampling.LANCZOS)
    if noise > 0:
        grain = Image.effect_noise((w, h), noise).convert("RGB")
        out = ImageChops.add(out, grain, scale=1.0, offset=-128)
    return out


# --------------------------------------------------------------------------- #
# Layouts
# --------------------------------------------------------------------------- #
def make_large(version: str) -> Image.Image:
    """Left-side wizard image: 410x797 (Inno scales it to 164x314 @ 100% DPI)."""
    s = 2
    w, h = LARGE_W * s, LARGE_H * s
    img = Image.new("RGB", (w, h), BG)

    # soft colour fields echoing the app palette
    for gx, gy, rx, ry, color, intensity, falloff in (
        (38, 66, 285, 285, BLUE, 0.48, 2.4),
        (388, 300, 275, 300, VIOLET, 0.40, 2.4),
        (6, 505, 240, 255, CYAN, 0.24, 2.6),
        (392, 705, 255, 245, PINK, 0.32, 2.4),
        (205, 240, 175, 175, BLUE, 0.15, 2.2),
    ):
        img = add_glow(img, gx, gy, rx, ry, color, intensity, falloff, s)

    img = bottom_fade(img, 0.78, 0.55)
    img = img.convert("RGBA")

    # thin decorative rings around the icon
    icon_cx, icon_cy = 205, 240
    ring = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    rd = ImageDraw.Draw(ring)
    for radius, alpha, width in ((103, 26, 1.2), (137, 13, 1.0)):
        r = radius * s
        rd.ellipse(
            [icon_cx * s - r, icon_cy * s - r, icon_cx * s + r, icon_cy * s + r],
            outline=(255, 255, 255, alpha),
            width=max(1, int(round(width * s))),
        )
    img = Image.alpha_composite(img, ring)

    # app icon
    img = add_icon(img, ICON_PNG, icon_cx, icon_cy, 132, s, glow=0.55, shadow=0.55)

    # title
    img, _ = draw_text(
        img, "DeckDeck", FONT_BOLD, 78, 205, 424, s,
        gradient=[(0.0, (255, 255, 255)), (1.0, (212, 224, 242))],
        max_width=334,
        shadow=(0, 5, 9, 0.55),
    )

    # gradient accent bar
    img = draw_rounded_bar(
        img, 205, 486, 128, 5, s,
        stops=[(0.0, CYAN), (0.36, BLUE), (0.70, VIOLET), (1.0, PINK)],
        glow_color=VIOLET,
    )

    # subtitle
    img, _ = draw_text(
        img, "Steam Deck Manager", FONT_SEMIBOLD, 27, 205, 521, s,
        fill=(199, 212, 232), max_width=320,
        shadow=(0, 2, 4, 0.35),
    )

    # footer
    img = draw_hline(img, 205, 709, 190, 1.0, (255, 255, 255), 24, s)
    img, _ = draw_text(
        img, "github.com/FunnyRain/DeckDeck", FONT_REGULAR, 21.5, 205, 734, s,
        fill=(168, 182, 203), max_width=336,
    )
    img, _ = draw_text(
        img, f"Version {version}", FONT_REGULAR, 19, 205, 762, s,
        fill=(126, 142, 165), max_width=300,
    )

    return finish(img, LARGE_W, LARGE_H, s)


def make_small(version: str) -> Image.Image:
    """Small wizard image: 138x138 (Inno scales it to 55x55 @ 100% DPI)."""
    s = 4
    w, h = SMALL_W * s, SMALL_H * s
    img = Image.new("RGB", (w, h), BG)

    for gx, gy, rx, ry, color, intensity, falloff in (
        (16, 12, 96, 96, BLUE, 0.58, 2.3),
        (128, 108, 100, 100, VIOLET, 0.48, 2.3),
        (128, 8, 76, 76, CYAN, 0.30, 2.5),
        (12, 132, 82, 82, PINK, 0.30, 2.4),
    ):
        img = add_glow(img, gx, gy, rx, ry, color, intensity, falloff, s)

    img = img.convert("RGBA")
    img = add_icon(img, ICON_PNG, 69, 69, 94, s, glow=0.45, shadow=0.45)
    return finish(img, SMALL_W, SMALL_H, s)


# --------------------------------------------------------------------------- #
# Entry point
# --------------------------------------------------------------------------- #
def save_bmp(img: Image.Image, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    img.convert("RGB").save(path, format="BMP")
    # sanity check: 24 bits per pixel
    with open(path, "rb") as fh:
        header = fh.read(30)
    bpp = int.from_bytes(header[28:30], "little")
    if header[:2] != b"BM" or bpp != 24:
        raise RuntimeError(f"{path}: expected 24-bit BMP, got bpp={bpp}")


def main() -> int:
    parser = argparse.ArgumentParser(description="Generate DeckDeck installer wizard branding (BMP).")
    parser.add_argument("--version", default="4.3.0", help="version shown on the large image (default: 4.3.0)")
    parser.add_argument("--out-dir", default=str(OUT_DIR), help="output directory for BMP files")
    parser.add_argument("--preview-dir", default=None, help="optional directory for PNG previews")
    args = parser.parse_args()

    for path in (ICON_PNG, FONT_BOLD, FONT_SEMIBOLD, FONT_REGULAR):
        if not path.exists():
            sys.exit(f"Required file not found: {path}")

    out_dir = Path(args.out_dir)
    large = make_large(args.version)
    small = make_small(args.version)

    save_bmp(large, out_dir / "wizard-large.bmp")
    save_bmp(small, out_dir / "wizard-small.bmp")

    if args.preview_dir:
        preview_dir = Path(args.preview_dir)
        preview_dir.mkdir(parents=True, exist_ok=True)
        large.save(preview_dir / "wizard-large.png")
        small.save(preview_dir / "wizard-small.png")
        # 100% DPI logical size preview (as Inno Setup shows it)
        large.resize((164, 314), Image.Resampling.LANCZOS).save(preview_dir / "wizard-large-logical.png")
        small.resize((55, 55), Image.Resampling.LANCZOS).save(preview_dir / "wizard-small-logical.png")

    for name in ("wizard-large.bmp", "wizard-small.bmp"):
        p = out_dir / name
        with Image.open(p) as im:
            print(f"  {p}  {im.size[0]}x{im.size[1]}  {im.mode}  24-bit  {p.stat().st_size} bytes")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
