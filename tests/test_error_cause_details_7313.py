"""Technical detail logs retain original reader failures behind friendly errors."""
from app.error_reporting import safe_exception_report
from app.io_diagnostics import csv_read_error


def test_csv_friendly_error_keeps_codec_cause_in_detail_report():
    try:
        try:
            b"\xff".decode("utf-8")
        except UnicodeDecodeError as source_error:
            raise csv_read_error(source_error, "Quelle.csv", "utf-8") from source_error
    except UnicodeDecodeError as error:
        report = safe_exception_report(error)
    assert 'CSV-Datei "Quelle.csv"' in report
    assert "Dateikodierung prüfen" in report
    assert "UnicodeDecodeError:" in report
    assert "invalid start byte" in report
    assert "Verursacht durch:" in report


def test_exception_cause_cycle_is_bounded():
    first = ValueError("first")
    second = OSError("second")
    first.__cause__ = second
    second.__cause__ = first
    report = safe_exception_report(first)
    assert report.count("ValueError: first") == 1
    assert report.count("OSError: second") == 1
    assert len(report) < 1000


def test_explicitly_suppressed_context_stays_out_of_report():
    try:
        try:
            raise ValueError("hidden context")
        except ValueError:
            raise RuntimeError("public failure") from None
    except RuntimeError as error:
        report = safe_exception_report(error)
    assert "RuntimeError: public failure" in report
    assert "hidden context" not in report
