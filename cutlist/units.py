"""Length parsing and formatting for metric and imperial woodworking units.

All internal model values are stored in millimetres (float). Input accepts bare
numbers in the active display unit as well as explicit suffixes (``mm``, ``cm``,
``m``, ``in``, ``"``, ``'``) and fractions such as ``3/4``, ``12 3/4``, ``12-3/4``
or ``6' 2 1/2"`` from anywhere.
"""

from __future__ import annotations

import math
import re

MM = "mm"
CM = "cm"
IN_FRAC = "in"
IN_DEC = "in_dec"

UNITS: list[tuple[str, str]] = [
    ("mm (millimetres)", MM),
    ("cm (centimetres)", CM),
    ('in (fractional: 1/8")', IN_FRAC),
    ('in (decimal: 0.125")', IN_DEC),
]

UNIT_LABELS = {MM: "mm", CM: "cm", IN_FRAC: "in", IN_DEC: "in"}

_VULGAR = {
    "½": " 1/2 ",
    "¼": " 1/4 ",
    "¾": " 3/4 ",
    "⅛": " 1/8 ",
    "⅜": " 3/8 ",
    "⅝": " 5/8 ",
    "⅞": " 7/8 ",
    "⅓": " 1/3 ",
    "⅔": " 2/3 ",
}

_SUFFIX_RE = re.compile(
    r"""(?P<num>.+?)\s*
        (?P<unit>mm|millimetres?|millimeters?|cm|centimetres?|centimeters?|
                  m|metres?|meters?|in|inch|inches|"|'|ft|feet)\s*$""",
    re.IGNORECASE | re.VERBOSE,
)


def _parse_number(text: str) -> float:
    s = text.strip().lower()
    if not s:
        raise ValueError("Empty value")
    for k, v in _VULGAR.items():
        s = s.replace(k, v)
    s = re.sub(r"\s+", " ", s).strip()

    # Thousands separators like 1,200
    if re.fullmatch(r"[+-]?\d{1,3}(,\d{3})+(\.\d+)?", s):
        s = s.replace(",", "")

    # Mixed fraction with hyphen: 12-3/4
    m = re.fullmatch(r"([+-]?\d+)\s*-\s*(\d+)\s*/\s*(\d+)", s)
    if m:
        whole = float(m.group(1))
        num, den = float(m.group(2)), float(m.group(3))
        if den == 0:
            raise ValueError("Denominator cannot be zero")
        sign = -1.0 if whole < 0 else 1.0
        return whole + sign * (num / den)

    # Mixed fraction with space: 12 3/4
    m = re.fullmatch(r"([+-]?(?:\d+\.?\d*|\.\d+))\s+(\d+)\s*/\s*(\d+)", s)
    if m:
        whole = float(m.group(1))
        num, den = float(m.group(2)), float(m.group(3))
        if den == 0:
            raise ValueError("Denominator cannot be zero")
        sign = -1.0 if whole < 0 else 1.0
        return whole + sign * (num / den)

    # Simple fraction: 3/4 or -3/4
    m = re.fullmatch(r"([+-]?(?:\d+\.?\d*|\.\d+))\s*/\s*(\d+(?:\.\d+)?)", s)
    if m:
        num, den = float(m.group(1)), float(m.group(2))
        if den == 0:
            raise ValueError("Denominator cannot be zero")
        return num / den

    return float(s)


def parse_length(text: str, unit: str = MM) -> float:
    """Parse a user-entered length into millimetres."""
    s = str(text).strip()
    if not s:
        raise ValueError("Length is required")
    s_low = s.lower()

    # Feet + inches: 6' 2 1/2" or 6 ft 3 in
    m = re.fullmatch(r"\s*([+-]?(?:\d+\.?\d*|\.\d+))\s*(?:'|ft|feet)\s*(.*?)", s_low)
    if m:
        feet = float(m.group(1))
        rest = m.group(2).strip()
        if rest:
            m_in = _SUFFIX_RE.fullmatch(rest)
            if m_in:
                u = m_in.group("unit").lower()
                if u not in ("in", "inch", "inches", '"'):
                    raise ValueError(f"Expected inches after feet, got '{u}'")
                inches = _parse_number(m_in.group("num"))
            else:
                inches = _parse_number(rest)
        else:
            inches = 0.0
        return (feet * 12.0 + inches) * 25.4

    m2 = _SUFFIX_RE.fullmatch(s)
    if m2:
        num_str = m2.group("num")
        u = m2.group("unit").lower()
        val = _parse_number(num_str)
        if u in ("mm", "millimetre", "millimetres", "millimeter", "millimeters"):
            return val
        if u in ("cm", "centimetre", "centimetres", "centimeter", "centimeters"):
            return val * 10.0
        if u in ("m", "metre", "metres", "meter", "meters"):
            return val * 1000.0
        if u in ("'", "ft", "feet"):
            return val * 304.8
        # inches
        return val * 25.4

    val = _parse_number(s)
    if unit == MM:
        return val
    if unit == CM:
        return val * 10.0
    return val * 25.4


def parse_price(text: str) -> float:
    """Parse a bare numeric price (plain number only, no currency symbols or units).

    Blank text parses to ``0.0``. Raises ``ValueError`` for currency symbols,
    unit suffixes, non-finite values, or negative numbers.
    """
    s = str(text).strip().lower()
    if not s:
        return 0.0
    # Reject currency symbols/codes and unit letters; allow digits and decimal/thousands separators.
    if re.search(r"[a-z\"'/$€£¥%]|[^\x00-\x7f]|\s", s):
        raise ValueError("Price must be a plain number without units or currency symbols")
    if "," in s and "." not in s:
        parts = s.split(",")
        if len(parts) == 2 and 1 <= len(parts[0]) <= 3 and len(parts[1]) == 3 and parts[1].isdigit():
            s = "".join(parts)
        else:
            s = s.replace(",", ".")
    else:
        s = s.replace(",", "")
    try:
        val = float(s)
    except ValueError as exc:
        raise ValueError("Price must be a plain number") from exc
    if not math.isfinite(val):
        raise ValueError("Price must be a finite number")
    if val < 0:
        raise ValueError("Price cannot be negative")
    return val


def parse_int(text: str) -> int:
    s = str(text).strip()
    if not s:
        raise ValueError("Quantity is required")
    # Reject floats like "2.5"
    if not re.fullmatch(r"\d+", s):
        raise ValueError("Quantity must be a whole number")
    return int(s)


def format_length(mm_value: float, unit: str = MM, suffix: bool = False, precision: int = 16) -> str:
    """Format millimetres in the requested unit."""
    suffix_str = ""
    if suffix:
        suffix_str = {
            MM: " mm",
            CM: " cm",
            IN_FRAC: '"',
            IN_DEC: '"',
        }.get(unit, "")

    if unit == MM:
        return _fmt_decimal(mm_value, 1) + suffix_str
    if unit == CM:
        return _fmt_decimal(mm_value / 10.0, 2) + suffix_str
    if unit == IN_DEC:
        return _fmt_decimal(mm_value / 25.4, 3) + suffix_str

    # Fractional inches
    inches = mm_value / 25.4
    total = int(round(inches * precision))
    sign = "-" if total < 0 else ""
    n = abs(total)
    whole, rem = divmod(n, precision)
    if rem == 0:
        body = f"{whole}"
    else:
        g = math.gcd(rem, precision)
        num, den = rem // g, precision // g
        body = f"{num}/{den}" if whole == 0 else f"{whole} {num}/{den}"
    return sign + body + suffix_str


def _fmt_decimal(value: float, decimals: int) -> str:
    v = round(value, decimals)
    if abs(v) < 10 ** (-decimals) / 2:
        v = 0.0
    s = f"{v:.{decimals}f}".rstrip("0").rstrip(".")
    return s if s not in ("", "-0") else "0"


def unit_label(unit: str) -> str:
    return UNIT_LABELS.get(unit, "mm")


def format_size(length_mm: float, width_mm: float, unit: str = MM) -> str:
    return f"{format_length(length_mm, unit)}×{format_length(width_mm, unit)}"


def format_price(value: float) -> str:
    """Format a price as a bare number (never any currency symbol or unit suffix)."""
    if value is None or not math.isfinite(float(value)):
        return str(value)
    s = f"{float(value):.2f}".rstrip("0").rstrip(".")
    return "0" if s in ("", "-0") else s
