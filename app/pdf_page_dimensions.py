from __future__ import annotations

from math import isfinite


ISO_A_SIZES_MM = (
    (841, 1189),
    (594, 841),
    (420, 594),
    (297, 420),
    (210, 297),
    (148, 210),
    (105, 148),
    (74, 105),
    (52, 74),
    (37, 52),
    (26, 37),
)
PDF_PAGE_FORMAT_TOLERANCE_CM = 0.4
PDF_PAGE_FORMAT_MIN_TOLERANCE_CM = 0.0
PDF_PAGE_FORMAT_MAX_TOLERANCE_CM = 0.7

_FORMAT_EPSILON_MM = 0.0001
_POINTS_PER_INCH = 72
_MM_PER_INCH = 25.4


def page_format_tolerance_cm(value: object) -> float:
    """Normalize the saved tolerance in centimetres."""
    try:
        tolerance = float(str(value).replace(",", "."))
    except (TypeError, ValueError):
        return PDF_PAGE_FORMAT_TOLERANCE_CM
    if not isfinite(tolerance):
        return PDF_PAGE_FORMAT_TOLERANCE_CM
    return min(PDF_PAGE_FORMAT_MAX_TOLERANCE_CM, max(PDF_PAGE_FORMAT_MIN_TOLERANCE_CM, tolerance))


def _page_dimensions_mm(width_points: float, height_points: float) -> tuple[float, float] | None:
    if not all(isfinite(value) and value > 0 for value in (width_points, height_points)):
        return None
    return (
        width_points / _POINTS_PER_INCH * _MM_PER_INCH,
        height_points / _POINTS_PER_INCH * _MM_PER_INCH,
    )


def pdf_page_size_cm(width_points: float, height_points: float) -> str:
    """Display the measured PDF page width and height in centimetres."""
    dimensions = _page_dimensions_mm(width_points, height_points)
    if dimensions is None:
        return "Nicht verfügbar"
    width_mm, height_mm = dimensions
    return f"{width_mm / 10:.1f} × {height_mm / 10:.1f}".replace(".", ",")


def pdf_page_format(
    width_points: float,
    height_points: float,
    tolerance_cm: float = PDF_PAGE_FORMAT_TOLERANCE_CM,
) -> str:
    """Identify the visible PDF page's ISO A format and orientation."""
    dimensions = _page_dimensions_mm(width_points, height_points)
    if dimensions is None:
        return "Nicht verfügbar"

    width_mm, height_mm = dimensions
    short_side, long_side = sorted((width_mm, height_mm))
    tolerance_mm = page_format_tolerance_cm(tolerance_cm) * 10 + _FORMAT_EPSILON_MM
    matches = []
    for number, (format_short, format_long) in enumerate(ISO_A_SIZES_MM):
        short_delta = abs(short_side - format_short)
        long_delta = abs(long_side - format_long)
        if short_delta <= tolerance_mm and long_delta <= tolerance_mm:
            matches.append((short_delta**2 + long_delta**2, number))
    if matches:
        _, number = min(matches)
        orientation = "Hochformat" if width_mm < height_mm else "Querformat"
        return f"A{number} ({orientation})"

    return "Sonderformat"
