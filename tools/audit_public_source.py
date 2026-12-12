from __future__ import annotations

import argparse
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TEXT_SUFFIXES = {".py", ".bat", ".ps1", ".txt", ".md"}
SKIP_PARTS = {".git", ".venv", ".venv_build", "build", "dist", "__pycache__", ".pytest_cache", ".test-artifacts", "release_test_logs", "release_signing"}


def _text(codes: tuple[int, ...]) -> str:
    return "".join(chr(value) for value in codes)


def _pattern(codes: tuple[int, ...], *, flexible_space: bool = False, whole_word: bool = False) -> re.Pattern[str]:
    value = _text(codes)
    if flexible_space:
        value = re.escape(value).replace(r"\ ", r"\s*")
    else:
        value = re.escape(value)
    if whole_word:
        value = r"\b" + value + r"\b"
    return re.compile(value, re.IGNORECASE)


FORBIDDEN_SOURCE_PATTERNS = (
    re.compile(r"\b" + re.escape(_text((97, 105))) + r"\b", re.IGNORECASE),
    re.compile(r"\b" + re.escape(_text((1080, 1080))) + r"\b", re.IGNORECASE),
    _pattern((99, 104, 97, 116, 32, 103, 112, 116), flexible_space=True),
    _pattern((111, 112, 101, 110, 97, 105), whole_word=True),
    _pattern((99, 108, 97, 117, 100, 101), whole_word=True),
    _pattern((103, 101, 109, 105, 110, 105), whole_word=True),
    _pattern((99, 111, 112, 105, 108, 111, 116), whole_word=True),
    _pattern((108, 108, 109), whole_word=True),
    _pattern((97, 114, 116, 105, 102, 105, 99, 105, 97, 108, 32, 105, 110, 116, 101, 108, 108, 105, 103, 101, 110, 99, 101)),
    _pattern((107, 252, 110, 115, 116, 108, 105, 99, 104, 101, 32, 105, 110, 116, 101, 108, 108, 105, 103, 101, 110, 122)),
    _pattern((1080, 1089, 1082, 1091, 1089, 1089, 1090, 1074, 1077, 1085, 1085, 1099, 1081, 32, 1080, 1085, 1090, 1077, 1083, 1083, 1077, 1082, 1090)),
    _pattern((1085, 1077, 1081, 1088, 1086, 1089, 1077, 1090, 1100)),
    _pattern((109, 97, 99, 104, 105, 110, 101, 32, 108, 101, 97, 114, 110, 105, 110, 103)),
    _pattern((110, 101, 117, 114, 97, 108, 32, 110, 101, 116, 119, 111, 114, 107)),
)
RELEASE_VERSION_IN_COMMENT = re.compile(r"\b\d+\.\d+\.\d+\.\d+\b")


def _iter_files(root: Path):
    for path in root.rglob("*"):
        if not path.is_file() or path.suffix.lower() not in TEXT_SUFFIXES:
            continue
        relative = path.relative_to(root)
        if any(part in SKIP_PARTS for part in relative.parts):
            continue
        yield path


def audit(root: Path = ROOT) -> list[str]:
    issues: list[str] = []
    for path in _iter_files(root):
        try:
            lines = path.read_text(encoding="utf-8").splitlines()
        except UnicodeDecodeError:
            continue
        for number, line in enumerate(lines, 1):
            if any(pattern.search(line) for pattern in FORBIDDEN_SOURCE_PATTERNS):
                issues.append(f"{path.relative_to(root)}:{number}: unerwünschter Quellenmarker")
            stripped = line.lstrip()
            is_comment = stripped.startswith("#") or stripped.lower().startswith("rem ")
            if is_comment and RELEASE_VERSION_IN_COMMENT.search(line):
                issues.append(f"{path.relative_to(root)}:{number}: Release-Version in Kommentar")
    return issues


def main() -> int:
    parser = argparse.ArgumentParser(description="Audit public ReportFlow sources for unwanted source markers and stale release comments")
    parser.parse_args()
    issues = audit()
    for issue in issues:
        print(issue)
    if issues:
        return 1
    print("Public-source audit: OK")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
