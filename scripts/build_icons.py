"""Generate PNG PWA icons matching web/public/icon.svg using Pillow."""

from __future__ import annotations

import math
from pathlib import Path

from PIL import Image, ImageChops, ImageDraw

OUTPUT_DIR = Path(__file__).resolve().parent.parent / "web" / "public"
TARGETS = (
    ("icon-512.png", 512),
    ("icon-192.png", 192),
    ("apple-touch-icon.png", 180),
)

RGB = tuple[int, int, int]
Point = tuple[float, float]


def _lerp_rgb(c0: RGB, c1: RGB, t: float) -> RGB:
    return (
        int(round(c0[0] + (c1[0] - c0[0]) * t)),
        int(round(c0[1] + (c1[1] - c0[1]) * t)),
        int(round(c0[2] + (c1[2] - c0[2]) * t)),
    )


def _sample_stops(stops: tuple[tuple[float, RGB], ...], t: float) -> RGB:
    t = max(0.0, min(1.0, t))
    for i in range(len(stops) - 1):
        t0, c0 = stops[i]
        t1, c1 = stops[i + 1]
        if t <= t1:
            return _lerp_rgb(c0, c1, (t - t0) / (t1 - t0))
    return stops[-1][1]


def _linear_gradient(
    size: int,
    p0: Point,
    p1: Point,
    stops: tuple[tuple[float, RGB], ...],
) -> Image.Image:
    k = size / 512.0
    x0, y0 = p0[0] * k, p0[1] * k
    dx, dy = (p1[0] - p0[0]) * k, (p1[1] - p0[1]) * k
    denom = dx * dx + dy * dy
    img = Image.new("RGBA", (size, size))
    px = img.load()
    assert px is not None
    for y in range(size):
        dy_term = (y - y0) * dy
        for x in range(size):
            t = ((x - x0) * dx + dy_term) / denom
            px[x, y] = (*_sample_stops(stops, t), 255)
    return img


def _background(size: int) -> Image.Image:
    c0, c1 = (0x1B, 0x22, 0x26), (0x0B, 0x0F, 0x12)
    glow = (0x3E, 0xB8, 0xA8)
    img = Image.new("RGBA", (size, size))
    px = img.load()
    assert px is not None
    inv = 1.0 / (size - 1)
    for y in range(size):
        ny = y * inv
        for x in range(size):
            nx = x * inv
            rgb = _lerp_rgb(c0, c1, 0.5 * (nx + ny))
            d = math.hypot(nx - 0.28, ny - 0.20) / 0.72
            if d < 1.0:
                a = 0.16 * (1.0 - d)
                rgb = _lerp_rgb(rgb, glow, a)
            px[x, y] = (*rgb, 255)
    return img


def _cubic_bezier(p0: Point, p1: Point, p2: Point, p3: Point, steps: int = 80) -> list[Point]:
    pts: list[Point] = []
    for i in range(steps + 1):
        t = i / steps
        u = 1.0 - t
        x = u**3 * p0[0] + 3 * u**2 * t * p1[0] + 3 * u * t**2 * p2[0] + t**3 * p3[0]
        y = u**3 * p0[1] + 3 * u**2 * t * p1[1] + 3 * u * t**2 * p2[1] + t**3 * p3[1]
        pts.append((x, y))
    return pts


def _stroke_mask(size: int, polylines: list[list[Point]], width: float) -> Image.Image:
    k = size / 512.0
    r = (width * k) / 2.0
    mask = Image.new("L", (size, size), 0)
    draw = ImageDraw.Draw(mask)
    for pts in polylines:
        scaled = [(x * k, y * k) for x, y in pts]
        for i in range(len(scaled) - 1):
            x0, y0 = scaled[i]
            x1, y1 = scaled[i + 1]
            dx, dy = x1 - x0, y1 - y0
            length = math.hypot(dx, dy)
            if length > 0:
                nx, ny = -dy / length * r, dx / length * r
                draw.polygon(
                    [(x0 + nx, y0 + ny), (x1 + nx, y1 + ny), (x1 - nx, y1 - ny), (x0 - nx, y0 - ny)],
                    fill=255,
                )
            draw.ellipse([x0 - r, y0 - r, x0 + r, y0 + r], fill=255)
        x, y = scaled[-1]
        draw.ellipse([x - r, y - r, x + r, y + r], fill=255)
    return mask


def render_icon(size: int = 1024) -> Image.Image:
    img = _background(size)

    under_pts = _cubic_bezier((124, 128), (198, 156), (244, 242), (384, 384))
    over_pts = _cubic_bezier((124, 384), (198, 356), (244, 270), (370, 144))
    chevron_pts: list[Point] = [(304, 136), (380, 134), (378, 210)]

    # Under-arc (NW -> SE) with crossing gap cut out
    under_mask = _stroke_mask(size, [under_pts], width=56.0)
    gap_mask = _stroke_mask(size, [over_pts], width=90.0)
    under_mask = ImageChops.subtract(under_mask, gap_mask)
    teal_grad = _linear_gradient(
        size,
        (120, 124),
        (388, 384),
        ((0.0, (0x6C, 0xE0, 0xD1)), (1.0, (0x1F, 0x8C, 0x7D))),
    )
    img.paste(teal_grad, (0, 0), under_mask)

    # Over-arc (SW -> NE) with single rounded chevron arrowhead
    over_mask = _stroke_mask(size, [over_pts, chevron_pts], width=56.0)
    ivory_grad = _linear_gradient(
        size,
        (120, 388),
        (388, 128),
        (
            (0.0, (0xF8, 0xFA, 0xFB)),
            (0.65, (0xF7, 0xEF, 0xE0)),
            (1.0, (0xF2, 0xC9, 0x78)),
        ),
    )
    img.paste(ivory_grad, (0, 0), over_mask)

    return img


def main() -> None:
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    master = render_icon(1024)
    for filename, size in TARGETS:
        master.resize((size, size), Image.Resampling.LANCZOS).save(
            OUTPUT_DIR / filename,
            optimize=True,
        )


if __name__ == "__main__":
    main()



