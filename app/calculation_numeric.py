"""Checked scalar arithmetic without intermediate fixed-width integer wrapping."""
from __future__ import annotations

from decimal import Decimal, InvalidOperation
from fractions import Fraction
import math
from numbers import Integral, Real
from typing import Any

from .core.types import is_missing_scalar


INTEGER_MIN = -(2**63)
INTEGER_MAX = 2**63 - 1


def checked_integer(value: int) -> int:
    if value < INTEGER_MIN or value > INTEGER_MAX:
        raise ValueError("Ganzzahlüberlauf: Wert liegt außerhalb des Ganzzahlbereichs (-2^63 bis 2^63-1)")
    return value


def numeric_operand(value: Any, *, constant: bool = False) -> int | float | None:
    if not constant and is_missing_scalar(value):
        return None
    if isinstance(value, Integral) and not (constant and isinstance(value, bool)):
        return checked_integer(int(value))
    if isinstance(value, Real) and not constant:
        number = float(value)
        if not math.isfinite(number):
            raise ValueError("Numerischer Wert muss endlich sein")
        return number
    text = str("" if value is None else value).strip()
    if constant:
        text = text.replace(" ", "")
        if "," in text and "." in text:
            raise ValueError(f"Ungültige numerische Konstante '{value}'")
        text = text.replace(",", ".")
    if not text and not constant:
        return None
    label = "numerische Konstante" if constant else "numerischer Wert"
    if not text or (not constant and ("," in text or "_" in text)):
        raise ValueError(f"Ungültige {label}: '{value}'" if constant else f"Ungültiger {label}: '{value}'")
    try:
        numeric = Decimal(text)
    except (InvalidOperation, ValueError) as exc:
        raise ValueError(f"Ungültige {label}: '{value}'" if constant else f"Ungültiger {label}: '{value}'") from exc
    if not numeric.is_finite():
        raise ValueError("Numerische Konstante muss endlich sein" if constant else "Numerischer Wert muss endlich sein")
    # Whole values within Int64 stay exact even when written with '.0'/'E'.
    # Outside Int64, explicit float notation in source data retains the
    # existing floating-point contract; integral constants remain bounded.
    if numeric == numeric.to_integral_value():
        if INTEGER_MIN <= numeric <= INTEGER_MAX:
            return int(numeric)
        if constant or ("." not in text and "e" not in text.lower()):
            raise ValueError("Ganzzahlüberlauf: Wert liegt außerhalb des Ganzzahlbereichs (-2^63 bis 2^63-1)")
    number = float(numeric)
    if not math.isfinite(number):
        raise ValueError("Numerischer Wert kann nicht als endliche Dezimalzahl dargestellt werden")
    return number


def checked_operation(left: int | float | None, right: int | float | None, operation: str) -> int | float | None:
    if left is None or right is None:
        return None
    if operation == "div" and right == 0:
        raise ValueError("Division durch null ist nicht zulässig")
    if (
        (isinstance(left, int) and isinstance(right, float) and int(float(left)) != left)
        or (isinstance(right, int) and isinstance(left, float) and int(float(right)) != right)
    ):
        raise ValueError(
            "Ganzzahl kann nicht verlustfrei mit einer Dezimalzahl verrechnet werden. "
            "Werte verkleinern oder eine verlustfreie Ganzzahlberechnung verwenden"
        )
    try:
        if operation == "add":
            result = left + right
        elif operation == "sub":
            result = left - right
        elif operation == "mul":
            result = left * right
        else:
            result = left / right
    except (ArithmeticError, ValueError) as exc:
        raise ValueError(f"Berechnung konnte nicht ausgeführt werden: {exc}") from exc
    if isinstance(result, int):
        return checked_integer(result)
    if not math.isfinite(result):
        raise ValueError("Berechnung ergibt keinen endlichen Wert")
    if operation == "div" and isinstance(left, int) and isinstance(right, int):
        exact = Fraction(left, right)
        # Ordinary fractional arithmetic retains the Float64 contract. Large
        # exact integer operands must not silently lose digits at division.
        if (abs(left) > 2**53 or abs(right) > 2**53) and Fraction(result) != exact:
            raise ValueError(
                "Division kann wegen begrenzter Dezimalgenauigkeit nicht verlustfrei "
                "gespeichert werden. Werte verkleinern oder eine verlustfreie "
                "Ganzzahlberechnung ohne Division verwenden"
            )
    return result


def checked_result(value: int | float | None, logical_type: str) -> int | float | None:
    if value is None:
        return None
    if logical_type == "integer":
        if isinstance(value, float) and not value.is_integer():
            raise ValueError("Ergebnis kann nicht verlustfrei als Ganzzahl gespeichert werden")
        return checked_integer(int(value))
    result = float(value)
    if not math.isfinite(result):
        raise ValueError("Berechnung ergibt keinen endlichen Wert")
    if isinstance(value, int) and int(result) != value:
        raise ValueError(
            "Ganzzahlergebnis kann nicht verlustfrei als Dezimalzahl gespeichert werden. "
            "Numerische Textspalten vorher ausdrücklich in Ganzzahl konvertieren"
        )
    return result
