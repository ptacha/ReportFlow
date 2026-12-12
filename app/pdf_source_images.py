from __future__ import annotations

from math import hypot, isfinite
from typing import Any


def _intersects_page(transform: tuple[float, ...], page_width: float, page_height: float) -> bool:
    a, b, c, d, e, f = transform
    offset_x = e + (a + c - page_width) / 2
    offset_y = f + (b + d - page_height) / 2

    # Test the axes perpendicular to the edges of both the image and the page.
    for x, y in ((1, 0), (0, 1), (-b, a), (-d, c)):
        image_span = abs(x * a + y * b) + abs(x * c + y * d)
        page_span = abs(x) * page_width + abs(y) * page_height
        if 2 * abs(x * offset_x + y * offset_y) >= image_span + page_span:
            return False
    return True


def _format_dpi(pixels: int, placement_points: float) -> str:
    dpi = pixels * 72 / placement_points
    return (f"{dpi:.0f}" if dpi >= 1 else f"{dpi:.2g}").replace(".", ",")


def _image_values(
    info: dict[str, Any], page_width: float, page_height: float,
) -> tuple[str, str, str] | None:
    try:
        width_px = int(info["width"])
        height_px = int(info["height"])
        transform = tuple(map(float, info["transform"]))
        a, b, c, d, _, _ = transform
    except (KeyError, OverflowError, TypeError, ValueError):
        return None
    if min(width_px, height_px) <= 0 or not all(map(isfinite, transform)) or a * d == b * c:
        return None
    if not _intersects_page(transform, page_width, page_height):
        return None

    width_points = hypot(a, b)
    height_points = hypot(c, d)
    width_cm = width_points * 2.54 / 72
    height_cm = height_points * 2.54 / 72
    dpi_x = _format_dpi(width_px, width_points)
    dpi_y = _format_dpi(height_px, height_points)
    dpi = dpi_x if dpi_x == dpi_y else f"{dpi_x} × {dpi_y}"
    return (
        f"{width_px} × {height_px}",
        dpi,
        f"{width_cm:.1f} × {height_cm:.1f}".replace(".", ","),
    )


def pdf_source_image_values(page: Any) -> tuple[str, str, str]:
    """Describe the native pixels, effective DPI, and placement of the page's raster images."""
    page_width, page_height = page.rect.width, page.rect.height
    if page.rotation % 180:
        page_width, page_height = page_height, page_width
    if not all(isfinite(side) and side > 0 for side in (page_width, page_height)):
        return "", "", ""

    rows = []
    for info in page.get_image_info():
        values = _image_values(info, page_width, page_height)
        if values is not None:
            rows.append(values)
    if not rows:
        return "", "", ""
    if len(rows) == 1:
        return rows[0]

    pixels, dpi, size = (
        " | ".join(f"{number}) {value}" for number, value in enumerate(column, start=1))
        for column in zip(*rows)
    )
    return pixels, dpi, size
