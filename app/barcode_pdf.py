from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import ExitStack, closing
from dataclasses import dataclass
import math
from pathlib import Path
from threading import Lock
from typing import Any

from .barcode_damaged import read_damaged_code128
from .barcode_deskew import DeskewedBarcodeCrop, deskew_barcode_crop, iter_deskewed_barcode_crops
from .barcode_legacy import read_legacy_damaged_bands
from .barcode_matches import BarcodeMatches, DamagedBarcodeMatches
from .core.execution import ScenarioCancelled
from .pdf_barcode_options import BARCODE_PAGE_BYTES_PER_KB, BARCODE_TYPE_KEYS, barcode_page_limit_kb
from .pdf_page_dimensions import pdf_page_format, pdf_page_size_cm
from .pdf_source_images import pdf_source_image_values


BARCODE_SETTING_KEYS = BARCODE_TYPE_KEYS
BARCODE_SCAN_SCOPES = {"first", "all", "range"}
BARCODE_AUTOMATIC_DPI_SEQUENCE = (200, 300)
BARCODE_RETRY_ZOOM_PERCENT = 200
BARCODE_MAX_RENDER_DIMENSION = 6000
# The existing 6000-pixel side limit corresponds to this many grayscale
# sample bytes. Account for actual channels/stride before exposing pixels.
BARCODE_MAX_RENDER_BYTES = BARCODE_MAX_RENDER_DIMENSION ** 2
_BARCODE_DETAIL_DPI = 450
_DAMAGED_BARCODE_DETAIL_DPI = 600
_LEGACY_BARCODE_DPI_SEQUENCE = (300, 600)
_PDFIUM_LOCK = Lock()
_DAMAGED_BARCODE_CONTRAST_THRESHOLDS = (100, 110)
_BARCODE_DETAIL_DIMENSION = 1800
_BARCODE_MAX_DETAIL_CROPS = 4
_BARCODE_ZOOM_OVERLAP_PIXELS = 1200


@dataclass
class BarcodePageResult:
    page: int
    codes: list[dict[str, str]]
    page_format: str = ""
    source_image_values: tuple[str, str, str] = ("", "", "")
    page_size_cm: str = ""
    page_size_bytes: int | None = None
    skip_reason: str = ""
    page_error: str = ""


@dataclass
class BarcodeScanResult:
    page_count: int
    pages: list[BarcodePageResult]
    warning: str = ""




def _page_dimensions(page: Any) -> tuple[float, float]:
    rect = page.rect
    width, height = float(rect.width), float(rect.height)
    if not all(math.isfinite(value) and value > 0 for value in (width, height)):
        raise ValueError("Ungültige Seitengröße für die Barcode-Erkennung")
    return width, height


def _bounded_dpi(page: Any, requested_dpi: int, max_dimension: int = BARCODE_MAX_RENDER_DIMENSION) -> int:
    width, height = _page_dimensions(page)
    maximum_points = max(width, height)
    requested_dpi = int(requested_dpi)
    if requested_dpi < 1 or max_dimension < 1:
        raise ValueError("Ungültige Bildgrenze für die Barcode-Erkennung")
    projected = maximum_points / 72.0 * requested_dpi
    if projected <= max_dimension:
        return requested_dpi
    dpi = math.floor(max_dimension * 72.0 / maximum_points)
    if dpi < 1:
        raise ValueError(
            f"Seitenformat überschreitet die Bildgrenze von {max_dimension} Pixeln bereits bei 1 DPI; "
            "Seite wurde nicht gerastert"
        )
    return min(requested_dpi, dpi)


def _render_dimensions(page: Any, dpi: int, pymupdf: Any) -> tuple[int, int]:
    width, height = _page_dimensions(page)
    if hasattr(pymupdf, "Matrix") and hasattr(page.rect, "irect"):
        bounds = (page.rect * pymupdf.Matrix(dpi / 72.0, dpi / 72.0)).irect
        return int(bounds.width), int(bounds.height)
    return math.ceil(width / 72.0 * dpi), math.ceil(height / 72.0 * dpi)


def _render_dpi(page: Any, requested_dpi: int, pymupdf: Any) -> int:
    dpi = _bounded_dpi(page, requested_dpi)
    channels = int(getattr(pymupdf.csGRAY, "n", 1))
    while dpi >= 1:
        width, height = _render_dimensions(page, dpi, pymupdf)
        if (0 < width <= BARCODE_MAX_RENDER_DIMENSION and 0 < height <= BARCODE_MAX_RENDER_DIMENSION
                and channels > 0 and width * height * channels <= BARCODE_MAX_RENDER_BYTES):
            return dpi
        dpi -= 1
    raise ValueError("Seite überschreitet die Bild- oder Speichergrenze bereits bei 1 DPI; Seite wurde nicht gerastert")


def _pixmap_image(pix: Any, np: Any) -> Any:
    width, height = int(pix.width), int(pix.height)
    channels = int(getattr(pix, "n", 1))
    stride = int(getattr(pix, "stride", width * channels))
    if (width < 1 or height < 1 or width > BARCODE_MAX_RENDER_DIMENSION
            or height > BARCODE_MAX_RENDER_DIMENSION):
        raise ValueError(f"Gerastertes Bild überschreitet die Bildgrenze von {BARCODE_MAX_RENDER_DIMENSION} Pixeln")
    if channels not in {1, 3, 4} or stride < width * channels:
        raise ValueError("Ungültige Bildkanäle oder Zeilenbreite bei der Barcode-Erkennung")
    if stride * height > BARCODE_MAX_RENDER_BYTES:
        raise ValueError(f"Gerastertes Bild überschreitet die Speichergrenze von {BARCODE_MAX_RENDER_BYTES} Bildbytes")
    samples = getattr(pix, "samples_mv", None)
    if samples is None:
        samples = pix.samples
    if len(samples) < stride * height or len(samples) > BARCODE_MAX_RENDER_BYTES:
        raise ValueError("Bilddaten stimmen nicht mit der zulässigen Bildgröße überein")
    image = np.frombuffer(samples, dtype=np.uint8, count=stride * height).reshape(height, stride)
    image = image[:, :width * channels]
    return image.reshape(height, width) if channels == 1 else image.reshape(height, width, channels)



def _positive_page(value: Any, default: int) -> int:
    try:
        return max(1, int(value))
    except (TypeError, ValueError):
        return max(1, int(default))



def selected_pdf_pages(page_count: int, settings: dict[str, Any], *,
                       page_limit: int | None = None) -> tuple[list[int], str]:
    """Return the selected 1-based pages, optionally bounded for a sample."""
    total = max(0, int(page_count))
    if total < 1:
        raise ValueError("PDF enthält keine Seiten")

    scope = str(settings.get("scan_scope", "first") or "first").strip().lower()
    if scope not in BARCODE_SCAN_SCOPES:
        raise ValueError("Ungültiger Seitenbereich für die Barcode-Erkennung")
    if scope == "first":
        return [1], ""
    if scope == "all":
        end = total if page_limit is None else min(total, page_limit)
        return list(range(1, end + 1)), ""

    start = _positive_page(settings.get("page_start", 1), 1)
    end = _positive_page(settings.get("page_end", start), start)
    if end < start:
        raise ValueError("Beim Seitenbereich muss die letzte Seite größer oder gleich der ersten Seite sein")
    requested = f"{start}-{end}" if start != end else str(start)
    if start > total:
        return [], (
            f"Angeforderter Seitenbereich {requested} ist nicht verfügbar; "
            f"die PDF-Datei enthält nur {total} Seite(n)"
        )
    actual_end = min(end, total)
    warning = ""
    if end > total:
        warning = (
            f"Angeforderter Seitenbereich {requested} wurde auf {start}-{actual_end} begrenzt; "
            f"die PDF-Datei enthält nur {total} Seite(n)"
        )
    end = actual_end if page_limit is None else min(actual_end, start + page_limit - 1)
    return list(range(start, end + 1)), warning



def _selected_formats(zxingcpp: Any, settings: dict[str, Any]) -> tuple[list[Any], dict[Any, str]]:
    formats: list[Any] = []
    format_labels: dict[Any, str] = {}
    if bool(settings.get("barcode_code39", True)):
        fmt = zxingcpp.BarcodeFormat.Code39
        formats.append(fmt)
        format_labels[fmt] = "Code 39"
    if bool(settings.get("barcode_code128", True)):
        fmt = zxingcpp.BarcodeFormat.Code128
        formats.append(fmt)
        format_labels[fmt] = "Code 128"
    if bool(settings.get("barcode_qr", True)):
        fmt = zxingcpp.BarcodeFormat.QRCode
        formats.append(fmt)
        format_labels[fmt] = "QR Code"
    return formats, format_labels


def _detail_pixmap(
    page: Any, bounds: tuple[int, int, int, int], page_point: Callable[[float, float], tuple[float, float]],
    page_dpi: int, pymupdf: Any, *, max_dpi: int = _BARCODE_DETAIL_DPI,
) -> tuple[Any, int] | None:
    left, top, right, bottom = bounds
    clip = pymupdf.Rect(*page_point(left, top), *page_point(right, bottom)) & page.rect
    if clip.is_empty:
        return None
    dpi = min(max_dpi, math.floor(_BARCODE_DETAIL_DIMENSION * 72 / max(clip.width, clip.height)))
    if dpi <= page_dpi:
        return None
    return page.get_pixmap(dpi=dpi, colorspace=pymupdf.csGRAY, alpha=False, clip=clip), dpi


def _zoom_clips(rect: Any, dpi: int, pymupdf: Any) -> Iterator[Any]:
    points_per_pixel = 72.0 / dpi
    # Leave room for PyMuPDF to round the raster bounds outward on both ends.
    max_span = (BARCODE_MAX_RENDER_DIMENSION - 2) * points_per_pixel
    overlap = _BARCODE_ZOOM_OVERLAP_PIXELS * points_per_pixel

    def axis_ranges(start: float, end: float) -> list[tuple[float, float]]:
        count = max(1, math.ceil((end - start - overlap) / (max_span - overlap)))
        if count == 1:
            return [(start, end)]
        step = (end - start - overlap) / count
        return [(start + i * step, min(end, start + (i + 1) * step + overlap)) for i in range(count)]

    columns = axis_ranges(rect.x0, rect.x1)
    for top, bottom in axis_ranges(rect.y0, rect.y1):
        for left, right in columns:
            yield pymupdf.Rect(left, top, right, bottom)


def _contrast_thresholds(image: Any, np: Any) -> tuple[int, ...]:
    histogram = np.bincount(image[::4, ::4].ravel(), minlength=256)
    levels = np.flatnonzero(histogram)
    if levels.size < 3:
        return (int(levels[0]),) if levels.size == 2 else ()

    weights = histogram[levels]
    counts = weights.cumsum(dtype=np.float64)
    sums = (weights * levels).cumsum(dtype=np.float64)

    def score(total: Any, count: Any) -> Any:
        return np.divide(total ** 2, count, out=np.zeros_like(total), where=count > 0)

    # Separate bars, label and surrounding paper so the background does not set the only cutoff.
    middle = counts[None, :] - counts[:, None]
    scores = score(sums, counts)[:, None] + score(sums[None, :] - sums[:, None], middle)
    scores += score(sums[-1] - sums, counts[-1] - counts)[None, :]
    scores[(middle <= 0) | (counts[None, :] == counts[-1])] = -np.inf
    first, second = np.unravel_index(scores.argmax(), scores.shape)

    # Alternate cutoffs for dark or light bars that occupy only a small part of a crop.
    tails = np.searchsorted(counts, counts[-1] * np.array([0.125, 0.15, 0.85, 0.875]))
    indices = (first, second, *tails)
    return tuple(dict.fromkeys(int(levels[index]) for index in indices if index < levels.size - 1))


def _close_legacy_document(document: Any) -> None:
    with _PDFIUM_LOCK:
        document.close()


def _legacy_raster(document: Any, page_index: int, requested_dpi: int, minimum_dpi: int) -> tuple[Any, int] | None:
    # PDFium calls are serialized within each worker process, even across documents.
    # Copy the grayscale pixels before closing the bitmap, then decode outside the lock.
    with _PDFIUM_LOCK, closing(document[page_index]) as page:
        width, height = page.get_size()
        if not all(math.isfinite(value) and value > 0 for value in (width, height)):
            raise ValueError("Ungültige Seitengröße für die Barcode-Erkennung")
        # A 600-DPI A4 grayscale page fits the byte budget even though its long side exceeds 6000 px.
        max_side = 2 * BARCODE_MAX_RENDER_DIMENSION
        max_scale = min(max_side / max(width, height), math.sqrt(BARCODE_MAX_RENDER_BYTES / width / height))
        dpi = math.floor(min(requested_dpi, 72 * max_scale))
        while dpi > minimum_dpi:
            columns = math.ceil(width * dpi / 72)
            rows = math.ceil(height * dpi / 72)
            if columns <= max_side and rows <= max_side and ((columns + 3) // 4 * 4) * rows <= BARCODE_MAX_RENDER_BYTES:
                with closing(page.render(scale=dpi / 72, grayscale=True)) as bitmap:
                    return bitmap.to_numpy().copy(), dpi
            dpi -= 1
        return None


def _scan_legacy_page(
    document: Any, page_index: int, rect: Any, *,
    rescan_after_detection: bool, check_cancelled: Callable[[], None] | None,
) -> DamagedBarcodeMatches:
    matches = DamagedBarcodeMatches()
    last_dpi = 0
    for requested_dpi in _LEGACY_BARCODE_DPI_SEQUENCE:
        if check_cancelled is not None:
            check_cancelled()
        raster = _legacy_raster(document, page_index, requested_dpi, last_dpi)
        if raster is None:
            break
        image, last_dpi = raster
        scale_x = rect.width / image.shape[1]
        scale_y = rect.height / image.shape[0]
        candidates, small_band = read_legacy_damaged_bands(image, check_cancelled=check_cancelled)
        matches.add(candidates, lambda x, y: (rect.x0 + x * scale_x, rect.y0 + y * scale_y))
        del raster, image
        if not small_band or (matches and not rescan_after_detection):
            break
    return matches


def _scan_page(
    page: Any,
    *,
    formats: list[Any],
    format_labels: dict[Any, str],
    np: Any,
    pymupdf: Any,
    zxingcpp: Any,
    warnings: list[str] | None = None,
    rescan_after_detection: bool = False,
    check_cancelled: Callable[[], None] | None = None,
    detect_damaged: bool = False,
    legacy_damaged: DamagedBarcodeMatches | None = None,
) -> list[dict[str, str]]:
    if legacy_damaged and not formats and not rescan_after_detection and not legacy_damaged.has_unresolved:
        return legacy_damaged.results

    first_request, retry_request = BARCODE_AUTOMATIC_DPI_SEQUENCE
    first_dpi = _render_dpi(page, first_request, pymupdf)
    retry_dpi = _render_dpi(page, retry_request, pymupdf)
    scan_plan = [(first_request, first_dpi)]
    if retry_dpi != first_dpi:
        scan_plan.append((retry_request, retry_dpi))

    matches = BarcodeMatches(format_labels)
    damaged = legacy_damaged if legacy_damaged is not None else (DamagedBarcodeMatches() if detect_damaged else None)

    def needs_standard_search() -> bool:
        return bool(formats) and (rescan_after_detection or not matches.results)

    def needs_damaged_search() -> bool:
        return damaged is not None and (rescan_after_detection or not damaged)

    def needs_search() -> bool:
        return needs_standard_search() or needs_damaged_search()

    def add_damaged(image: Any, project: Callable[[float, float], tuple[float, float]]) -> bool:
        if damaged is None:
            return False
        candidates = read_damaged_code128(image, check_cancelled=check_cancelled)
        damaged.add(candidates, project)
        return bool(candidates)

    def read_barcodes(image: Any, **options: Any) -> Any:
        if check_cancelled is not None:
            check_cancelled()
        return zxingcpp.read_barcodes(
            image, formats=formats, try_rotate=True, try_downscale=True, try_invert=True, **options,
        )

    def read_corrected(image: Any) -> Any:
        decoded = read_barcodes(image)
        if not decoded:
            decoded = read_barcodes(image, binarizer=zxingcpp.Binarizer.FixedThreshold)
        return decoded

    def read_with_contrast(image: Any) -> Any:
        levels = np.arange(256)
        for threshold in _contrast_thresholds(image, np):
            lookup = np.where(levels <= threshold, np.uint8(0), np.uint8(255))
            decoded = read_barcodes(lookup[image])
            if decoded:
                return decoded
        return []

    def retry_raster(dpi: int, failure: str, **clip: Any) -> tuple[Any, Any] | None:
        if check_cancelled is not None:
            check_cancelled()
        try:
            pix = page.get_pixmap(dpi=dpi, colorspace=pymupdf.csGRAY, alpha=False, **clip)
            return pix, _pixmap_image(pix, np)
        except (RuntimeError, ValueError, MemoryError) as exc:
            if warnings is None or not (matches.results or damaged):
                raise
            message = str(exc) or "Nicht genügend Arbeitsspeicher"
            warnings.append(f"{failure}: {message}")
            return None

    def read_crop_detail(
        crop: DeskewedBarcodeCrop, project: Callable[[float, float], tuple[float, float]], dpi: int,
        *, standard: bool, scan_damaged: bool, max_dpi: int = _BARCODE_DETAIL_DPI,
    ) -> tuple[int, bool]:
        if check_cancelled is not None:
            check_cancelled()
        detail = _detail_pixmap(page, crop.bounds, project, dpi, pymupdf, max_dpi=max_dpi)
        if detail is None:
            return dpi, False
        pixmap, detail_dpi = detail
        corrected = deskew_barcode_crop(_pixmap_image(pixmap, np), crop.angle)

        def detail_page_point(x: float, y: float) -> tuple[float, float]:
            source_x, source_y = corrected.original_point(x, y)
            return (source_x + pixmap.x) * 72 / detail_dpi, (source_y + pixmap.y) * 72 / detail_dpi

        if standard:
            matches.add(read_corrected(corrected.image), detail_page_point)
        return detail_dpi, scan_damaged and add_damaged(corrected.image, detail_page_point)

    def corrective_crops(image: Any):
        yield from iter_deskewed_barcode_crops(image)
        if needs_search():
            if check_cancelled is not None:
                check_cancelled()
            yield from iter_deskewed_barcode_crops(image, rescue=True)

    for step, (requested_dpi, dpi) in enumerate(scan_plan):
        if check_cancelled is not None:
            check_cancelled()
        if dpi < requested_dpi and warnings is not None:
            warnings.append(
                f"Bildauflösung wegen der Bildgrenze von {BARCODE_MAX_RENDER_DIMENSION} Pixeln "
                f"auf {dpi} DPI begrenzt (angefordert: {requested_dpi} DPI)"
            )
        image = None
        if needs_search():
            pix = page.get_pixmap(dpi=dpi, colorspace=pymupdf.csGRAY, alpha=False)
        else:
            raster = retry_raster(dpi, "Barcode-Richtungsprüfung abgebrochen")
            if raster is None:
                break
            pix, image = raster
            del raster
        try:
            if image is None:
                image = _pixmap_image(pix, np)
            origin_x, origin_y = getattr(pix, "x", 0), getattr(pix, "y", 0)
            points_per_pixel = 72.0 / dpi

            def page_point(x: float, y: float) -> tuple[float, float]:
                return (x + origin_x) * points_per_pixel, (y + origin_y) * points_per_pixel

            if needs_standard_search():
                matches.add(read_barcodes(image), page_point)
            if needs_damaged_search() or (damaged is not None and damaged.has_unresolved):
                add_damaged(image, page_point)
            if not needs_search():
                # The higher full-page resolution may resolve a nearby caption.
                # Ambiguity alone does not require the zoom and deskew passes.
                if step + 1 < len(scan_plan) and damaged is not None and damaged.has_unresolved:
                    continue
                break
            if step == len(scan_plan) - 1:
                scan_standard_crops = needs_standard_search()
                scan_damaged_crops = needs_damaged_search()
                detail_attempts = 0
                for crop in corrective_crops(image):
                    def cropped_page_point(x: float, y: float) -> tuple[float, float]:
                        return page_point(*crop.original_point(x, y))

                    decoded = read_corrected(crop.image) if scan_standard_crops else ()
                    matches.add(decoded, cropped_page_point)
                    damage_detected = scan_damaged_crops and add_damaged(crop.image, cropped_page_point)
                    standard_needs_detail = scan_standard_crops and not decoded
                    damaged_needs_detail = scan_damaged_crops and not damage_detected
                    if detail_attempts >= _BARCODE_MAX_DETAIL_CROPS or not (standard_needs_detail or damaged_needs_detail):
                        continue
                    detail_dpi, damage_detected = read_crop_detail(
                        crop, page_point, dpi, standard=standard_needs_detail, scan_damaged=damaged_needs_detail,
                    )
                    if damaged_needs_detail and not damage_detected:
                        try:
                            detail_dpi, _ = read_crop_detail(
                                crop, page_point, detail_dpi, standard=False, scan_damaged=True,
                                max_dpi=_DAMAGED_BARCODE_DETAIL_DPI,
                            )
                        except ScenarioCancelled:
                            raise
                        except (RuntimeError, ValueError, MemoryError) as exc:
                            if warnings is None:
                                raise
                            message = str(exc) or "Nicht genügend Arbeitsspeicher"
                            warnings.append(f"Zusätzliche Barcode-Suche mit hoher Auflösung abgebrochen: {message}")
                    if detail_dpi > dpi:
                        detail_attempts += 1
        finally:
            del image
            del pix

    if needs_search():
        scan_standard_zoom = needs_standard_search()
        scan_damaged_zoom = needs_damaged_search()
        zoom_dpi = first_dpi * BARCODE_RETRY_ZOOM_PERCENT // 100
        points_per_pixel = 72.0 / zoom_dpi
        for clip in _zoom_clips(page.rect, zoom_dpi, pymupdf):
            raster = retry_raster(zoom_dpi, "Barcode-Suche mit Vergrößerung abgebrochen", clip=clip)
            if raster is None:
                break
            pix, image = raster
            del raster
            try:
                def zoom_page_point(x: float, y: float) -> tuple[float, float]:
                    return (x + pix.x) * points_per_pixel, (y + pix.y) * points_per_pixel

                if scan_standard_zoom:
                    matches.add(read_barcodes(image), zoom_page_point)
                if scan_damaged_zoom:
                    add_damaged(image, zoom_page_point)
            finally:
                del image
                del pix

    scan_standard_contrast = needs_standard_search()
    scan_damaged_contrast = needs_damaged_search()
    if scan_standard_contrast or scan_damaged_contrast:
        raster = retry_raster(first_dpi, "Barcode-Suche mit Kontrastkorrektur abgebrochen")
        if raster is not None:
            pix, image = raster
            points_per_pixel = 72.0 / first_dpi

            def contrast_page_point(x: float, y: float) -> tuple[float, float]:
                return (x + pix.x) * points_per_pixel, (y + pix.y) * points_per_pixel

            if scan_standard_contrast:
                matches.add(read_with_contrast(image), contrast_page_point)
                if rescan_after_detection or not matches.results:
                    for crop in iter_deskewed_barcode_crops(image, rescue=True):
                        def contrast_crop_point(x: float, y: float) -> tuple[float, float]:
                            return contrast_page_point(*crop.original_point(x, y))

                        matches.add(read_with_contrast(crop.image), contrast_crop_point)
                        if matches.results and not rescan_after_detection:
                            break

            if scan_damaged_contrast and damaged is not None:
                for threshold in _DAMAGED_BARCODE_CONTRAST_THRESHOLDS:
                    candidates = read_damaged_code128(
                        image, check_cancelled=check_cancelled, dark_threshold=threshold,
                    )
                    damaged.add(candidates, contrast_page_point)
                    if candidates and not rescan_after_detection and not damaged.has_unresolved:
                        break
    return matches.results + (damaged.results if damaged is not None else [])


def _standalone_page_bytes(document: Any, page_index: int, pymupdf: Any) -> int:
    """Measure the page as a standalone PDF with its resources, without rasterizing."""
    with pymupdf.open() as single_page:
        single_page.insert_pdf(document, from_page=page_index, to_page=page_index)
        return len(single_page.tobytes(garbage=3))


def _page_size_skip_reason(size_bytes: int, limit_kb: int) -> str:
    actual_kb = f"{size_bytes / BARCODE_PAGE_BYTES_PER_KB:.3f}".rstrip("0").rstrip(".").replace(".", ",")
    return f"Seite übersprungen. {actual_kb} KB überschreiten das Limit von {limit_kb} KB."


def scan_pdf_barcodes(path: str | Path | bytes, settings: dict[str, Any]) -> BarcodeScanResult:
    try:
        import numpy as np
        import pymupdf
        import zxingcpp
    except ImportError as exc:
        raise RuntimeError(
            "Barcode-Erkennung ist nicht verfügbar. PyMuPDF und zxing-cpp müssen installiert sein"
        ) from exc

    formats, format_labels = _selected_formats(zxingcpp, settings)
    detect_damaged = bool(settings.get("barcode_damaged_code128", False))
    if not formats and not detect_damaged:
        raise ValueError("Mindestens einen Barcode-Typ auswählen")
    if detect_damaged:
        try:
            from pypdfium2 import PdfDocument, PdfiumError
        except ImportError as exc:
            raise RuntimeError("Für beschädigte Barcodes muss PDFium (pypdfium2) installiert sein") from exc
    limit_kb = barcode_page_limit_kb(settings)
    include_page_sizes = bool(settings.get("pdf_include_page_sizes", True))
    rescan_after_detection = bool(settings.get("pdf_rescan_after_detection", False))
    check_cancelled = settings.get("_cancel_check")
    legacy_document = None
    legacy_open_failed = False
    with ExitStack() as stack:
        document = (pymupdf.open(stream=path, filetype="pdf") if isinstance(path, bytes)
                    else pymupdf.open(str(Path(path))))
        stack.callback(document.close)
        page_count = int(document.page_count)
        page_numbers, warning = selected_pdf_pages(page_count, settings)
        warnings = [warning] if warning else []
        page_results: list[BarcodePageResult] = []
        for page_number in page_numbers:
            if check_cancelled is not None:
                check_cancelled()
            result = BarcodePageResult(page=page_number, codes=[])
            page_results.append(result)
            if limit_kb is not None:
                try:
                    result.page_size_bytes = _standalone_page_bytes(document, page_number - 1, pymupdf)
                except (OSError, RuntimeError, ValueError, MemoryError) as exc:
                    message = str(exc) or "Nicht genügend Arbeitsspeicher"
                    result.page_error = f"Seitengröße konnte nicht ermittelt werden: {message}"
                    continue
                if result.page_size_bytes > limit_kb * BARCODE_PAGE_BYTES_PER_KB:
                    result.skip_reason = _page_size_skip_reason(result.page_size_bytes, limit_kb)
                    continue
            page = document[page_number - 1]
            page_warnings: list[str] = []
            legacy_damaged = None
            if detect_damaged and not legacy_open_failed:
                try:
                    if legacy_document is None:
                        with _PDFIUM_LOCK:
                            legacy_document = PdfDocument(path)
                        stack.callback(_close_legacy_document, legacy_document)
                    legacy_damaged = _scan_legacy_page(
                        legacy_document, page_number - 1, page.rect, rescan_after_detection=rescan_after_detection,
                        check_cancelled=check_cancelled,
                    )
                except ScenarioCancelled:
                    raise
                except (PdfiumError, OSError, RuntimeError, ValueError, IndexError, MemoryError) as exc:
                    legacy_open_failed = legacy_document is None
                    message = str(exc) or "Nicht genügend Arbeitsspeicher"
                    page_warnings.append(f"PDFium-Barcode-Suche fehlgeschlagen: {message}")
            try:
                result.codes = _scan_page(
                    page,
                    formats=formats,
                    format_labels=format_labels,
                    np=np,
                    pymupdf=pymupdf,
                    zxingcpp=zxingcpp,
                    warnings=page_warnings,
                    rescan_after_detection=rescan_after_detection,
                    check_cancelled=check_cancelled,
                    detect_damaged=detect_damaged,
                    legacy_damaged=legacy_damaged,
                )
            except (ValueError, MemoryError) as exc:
                message = str(exc) or "Nicht genügend Arbeitsspeicher"
                raise ValueError(f"Seite {page_number}: {message}") from exc
            if include_page_sizes:
                rect = page.rect
                result.page_size_cm = pdf_page_size_cm(rect.width, rect.height)
                result.page_format = pdf_page_format(
                    rect.width, rect.height, settings.get("pdf_page_format_tolerance_cm"),
                )
                try:
                    result.source_image_values = pdf_source_image_values(page)
                except (RuntimeError, ValueError) as exc:
                    page_warnings.append(f"Bildmaße konnten nicht ermittelt werden: {exc}")
            warnings.extend(f"Seite {page_number}: {message}" for message in page_warnings)
        return BarcodeScanResult(page_count=page_count, pages=page_results, warning="; ".join(warnings))



def scan_first_page_barcodes(path: str | Path, settings: dict[str, Any]) -> list[dict[str, str]]:
    """Compatibility wrapper for callers that explicitly need only page one."""
    first_page_settings = dict(settings)
    first_page_settings["scan_scope"] = "first"
    result = scan_pdf_barcodes(path, first_page_settings)
    return result.pages[0].codes if result.pages else []
