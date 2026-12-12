from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


@dataclass
class StepOutcome:
    value: Any
    extras: dict[str, Any] = field(default_factory=dict)
    message: str = ""
    result_file: Path | None = None


@dataclass(frozen=True)
class SourceFingerprint:
    size: int
    modified_ns: int


class ScenarioValidationError(ValueError):
    pass


class ScenarioCancelled(RuntimeError):
    pass
