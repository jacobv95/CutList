"""Data models for stocks, parts, placements and cut plans."""

from __future__ import annotations

import math
import uuid
from dataclasses import dataclass, field
from enum import Enum

from cutlist.units import MM, format_size


class Grain(str, Enum):
    NONE = "none"
    LENGTH = "length"  # grain runs along the length dimension (horizontal when unrotated)
    WIDTH = "width"    # grain runs along the width dimension (vertical when unrotated)

    @classmethod
    def from_str(cls, value: str) -> "Grain":
        try:
            return cls(value)
        except ValueError:
            return cls.NONE


GRAIN_OPTIONS = [
    ("Grain: any", Grain.NONE.value),
    ("Grain: length ↔", Grain.LENGTH.value),
    ("Grain: width ↕", Grain.WIDTH.value),
]

GRAIN_SHORT = {
    Grain.NONE: "—",
    Grain.LENGTH: "↔",
    Grain.WIDTH: "↕",
}


def new_uid() -> str:
    return uuid.uuid4().hex[:10]


@dataclass
class Stock:
    label: str
    length: float
    width: float
    quantity: int = 1
    unlimited: bool = False
    grain: Grain = Grain.NONE
    price: float = 0.0  # plain number, no currency/units
    uid: str = field(default_factory=new_uid)

    def title(self, unit: str = MM) -> str:
        base = self.label.strip() or "Stock"
        return f"{base} {format_size(self.length, self.width, unit)}"

    def to_dict(self) -> dict:
        return {
            "uid": self.uid,
            "label": self.label,
            "length": self.length,
            "width": self.width,
            "quantity": self.quantity,
            "unlimited": self.unlimited,
            "grain": self.grain.value,
            "price": self.price,
        }

    @classmethod
    def from_dict(cls, d: dict) -> "Stock":
        raw_price = d.get("price", 0.0)
        return cls(
            label=str(d.get("label", "")),
            length=float(d["length"]),
            width=float(d["width"]),
            quantity=int(d.get("quantity", 1)),
            unlimited=bool(d.get("unlimited", False)),
            grain=Grain.from_str(str(d.get("grain", "none"))),
            price=float(raw_price if raw_price is not None else 0.0),
            uid=str(d.get("uid") or new_uid()),
        )


@dataclass
class Part:
    label: str
    length: float
    width: float
    quantity: int = 1
    grain: Grain = Grain.NONE
    uid: str = field(default_factory=new_uid)

    def to_dict(self) -> dict:
        return {
            "uid": self.uid,
            "label": self.label,
            "length": self.length,
            "width": self.width,
            "quantity": self.quantity,
            "grain": self.grain.value,
        }

    @classmethod
    def from_dict(cls, d: dict) -> "Part":
        return cls(
            label=str(d.get("label", "")),
            length=float(d["length"]),
            width=float(d["width"]),
            quantity=int(d.get("quantity", 1)),
            grain=Grain.from_str(str(d.get("grain", "none"))),
            uid=str(d.get("uid") or new_uid()),
        )


@dataclass
class Settings:
    kerf: float = 3.0
    trim: float = 0.0
    unit: str = MM
    cut_mode: str = "guillotine"       # "guillotine" | "nest"
    optimize_for: str = "waste"        # "waste" | "sheets" | "price"
    effort: str = "balanced"           # "fast" | "balanced" | "thorough"
    precision: int = 16

    def __post_init__(self) -> None:
        # Millimetres only — ignore any legacy non-mm unit value.
        self.unit = MM

    def to_dict(self) -> dict:
        return {
            "kerf": self.kerf,
            "trim": self.trim,
            "unit": self.unit,
            "cut_mode": self.cut_mode,
            "optimize_for": self.optimize_for,
            "effort": self.effort,
            "precision": self.precision,
        }

    @classmethod
    def from_dict(cls, d: dict) -> "Settings":
        return cls(
            kerf=float(d.get("kerf", 3.0)),
            trim=float(d.get("trim", 0.0)),
            unit=str(d.get("unit", MM)),
            cut_mode=str(d.get("cut_mode", "guillotine")),
            optimize_for=str(d.get("optimize_for", "waste")),
            effort=str(d.get("effort", "balanced")),
            precision=int(d.get("precision", 16)),
        )


@dataclass
class PlacedPart:
    part_uid: str
    part_label: str
    color_index: int
    instance: int
    x: float
    y: float
    w: float
    h: float
    rotated: bool
    orig_length: float
    orig_width: float
    grain: Grain

    def grain_symbol(self) -> str:
        if self.grain == Grain.NONE:
            return ""
        axis = "X" if (
            (self.grain == Grain.LENGTH and not self.rotated)
            or (self.grain == Grain.WIDTH and self.rotated)
        ) else "Y"
        return "↔" if axis == "X" else "↕"


@dataclass
class Leaf:
    """A leaf in a guillotine cutting tree."""

    x: float
    y: float
    w: float
    h: float
    kind: str = "free"  # "free" | "part" | "waste"
    placement: PlacedPart | None = None


@dataclass
class Cut:
    """A guillotine cut splitting region (x, y, w, h).

    ``direction == 'V'`` is a vertical line on the diagram, measured from the
    left edge of this region. ``direction == 'H'`` is a horizontal line, measured
    from the top edge. ``offset`` is to the near side of the saw blade.
    """

    x: float
    y: float
    w: float
    h: float
    direction: str  # "V" | "H"
    offset: float
    kerf: float
    first: object  # Leaf | Cut (top for H, left for V)
    second: object  # Leaf | Cut (bottom for H, right for V)


def node_parts_count(node: object) -> int:
    if isinstance(node, Leaf):
        return 1 if node.kind == "part" else 0
    assert isinstance(node, Cut)
    return node_parts_count(node.first) + node_parts_count(node.second)


@dataclass
class CutStep:
    number: int
    workpiece_id: str
    workpiece_w: float
    workpiece_h: float
    direction: str
    offset: float
    kerf: float
    first_desc: str
    second_desc: str
    first_new_id: str | None = None
    second_new_id: str | None = None
    workpiece_x: float = 0.0  # workpiece left edge on sheet (mm from sheet left)
    workpiece_y: float = 0.0  # workpiece top edge on sheet (mm from sheet top)

    def cut_description(self, unit: str = MM) -> str:
        from cutlist.units import format_length

        off = format_length(self.offset, unit)
        if self.direction == "V":
            return f"Vertical at {off} from left"
        return f"Horizontal at {off} from top"

    # ---- coordinate helpers (mm) -------------------------------------------------
    # Global = mm from the sheet's top-left origin (0, 0); sheet top-left is (0, 0).
    # Local  = mm from the cut workpiece/subpanel's own top-left corner (0, 0).
    def cut_position_global(self) -> float:
        """Global cut line coordinate: X from sheet left for V cuts, Y from sheet top for H cuts."""
        return (self.workpiece_x + self.offset) if self.direction == "V" else (self.workpiece_y + self.offset)

    def cut_position_local(self) -> float:
        """Local cut line offset inside the workpiece: x from its left (V) or y from its top (H)."""
        return self.offset

    def cut_endpoints_global(self) -> tuple[tuple[float, float], tuple[float, float]]:
        """Start and end ``(x, y)`` points of the cut line in global sheet mm."""
        if self.direction == "V":
            x = self.cut_position_global()
            return (x, self.workpiece_y), (x, self.workpiece_y + self.workpiece_h)
        y = self.cut_position_global()
        return (self.workpiece_x, y), (self.workpiece_x + self.workpiece_w, y)

    def cut_endpoints_local(self) -> tuple[tuple[float, float], tuple[float, float]]:
        """Start and end ``(x, y)`` points of the cut line relative to the workpiece top-left."""
        if self.direction == "V":
            x = self.cut_position_local()
            return (x, 0.0), (x, self.workpiece_h)
        y = self.cut_position_local()
        return (0.0, y), (self.workpiece_w, y)

    def kerf_band_global(self) -> tuple[float, float]:
        """Global span occupied by saw kerf perpendicular to the cut: X range (V) or Y range (H)."""
        p = self.cut_position_global()
        return (p, p + max(0.0, self.kerf))


@dataclass
class SheetPlan:
    index: int  # 1-based sheet number in plan
    stock: Stock
    placements: list[PlacedPart]
    usable_x: float
    usable_y: float
    usable_w: float
    usable_h: float
    root: object = None  # Cut | Leaf | None
    free_rects: list[tuple[float, float, float, float]] = field(default_factory=list)
    cuts: list[CutStep] = field(default_factory=list)

    @property
    def used_area(self) -> float:
        return sum(p.w * p.h for p in self.placements)

    @property
    def stock_area(self) -> float:
        return self.stock.length * self.stock.width

    @property
    def utilization(self) -> float:
        return self.used_area / self.stock_area if self.stock_area > 0 else 0.0

    def grain_text(self) -> str:
        return GRAIN_SHORT[self.stock.grain]

    def large_offcuts(self, unit: str = MM, limit: int = 3) -> list[tuple[float, float]]:
        cands = []
        for (x, y, w, h) in self.free_rects:
            if w >= 100 and h >= 100 and w * h >= 0.015 * self.stock_area:
                cands.append((w * h, w, h))
        cands.sort(reverse=True)
        return [(w, h) for (_, w, h) in cands[:limit]]


@dataclass
class Solution:
    sheets: list[SheetPlan]
    unplaced: list[tuple[Part, int]]
    cut_mode: str = "guillotine"
    optimize_for: str = "waste"
    runs: int = 1
    elapsed_ms: float = 0.0

    @property
    def total_stock_area(self) -> float:
        return sum(s.stock_area for s in self.sheets)

    @property
    def total_used_area(self) -> float:
        return sum(s.used_area for s in self.sheets)

    @property
    def utilization(self) -> float:
        return self.total_used_area / self.total_stock_area if self.total_stock_area > 0 else 0.0

    @property
    def total_cuts(self) -> int:
        return sum(len(s.cuts) for s in self.sheets)

    @property
    def total_price(self) -> float:
        """Sum of lumber prices for all sheets used (plain number, no units)."""
        return sum(float(s.stock.price) for s in self.sheets)

    @property
    def placed_count(self) -> int:
        return sum(len(s.placements) for s in self.sheets)

    @property
    def unplaced_count(self) -> int:
        return sum(q for (_, q) in self.unplaced)

    def sheets_by_stock(self) -> list[tuple[Stock, int]]:
        order: list[Stock] = []
        counts: dict[str, int] = {}
        for s in self.sheets:
            counts[s.stock.uid] = counts.get(s.stock.uid, 0) + 1
            if s.stock.uid not in [o.uid for o in order]:
                order.append(s.stock)
        return [(st, counts[st.uid]) for st in order]


# ---------------------------------------------------------------------------
# Strict input field validation (never silently skip incomplete/invalid rows)
# ---------------------------------------------------------------------------


class FieldValidationError(ValueError, AssertionError):
    """Raised when lumber/part/setting fields are missing or invalid.

    Subclasses BOTH ``ValueError`` and ``AssertionError`` so callers expecting a
    value error or an assertion failure both catch it. ``errors`` holds every
    individual field error message.
    """

    def __init__(self, errors: list[str] | tuple[str, ...] | str):
        if isinstance(errors, str):
            self.errors = [errors]
        else:
            self.errors = list(errors)
        msg = "Invalid input fields:\n" + "\n".join(f"  • {e}" for e in self.errors)
        super().__init__(msg)


def _is_real_number(v: object) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(float(v))


def stock_field_errors(s: Stock) -> list[tuple[str, str]]:
    """Return ``(field_name, error_message)`` for every invalid Stock field."""
    errs: list[tuple[str, str]] = []
    if not isinstance(s.label, str) or not s.label.strip():
        errs.append(("label", "Label is empty (enter a lumber name)"))
    if not _is_real_number(s.length) or float(s.length) <= 0:
        errs.append(("length", f"Length must be > 0 mm (currently {s.length!r}; fill in Length)"))
    if not _is_real_number(s.width) or float(s.width) <= 0:
        errs.append(("width", f"Width must be > 0 mm (currently {s.width!r}; fill in Width)"))
    if not isinstance(s.unlimited, bool):
        errs.append(("qty", "Quantity unlimited flag must be True or False"))
    elif not s.unlimited and (not isinstance(s.quantity, int) or isinstance(s.quantity, bool) or s.quantity < 1):
        errs.append(("qty", f"Qty must be a whole number >= 1 or unlimited ∞ (currently {s.quantity!r})"))
    if not _is_real_number(s.price) or float(s.price) < 0:
        errs.append(("price", f"Price must be a non-negative number with no units (currently {s.price!r})"))
    if not isinstance(s.grain, Grain):
        errs.append(("grain", f"Grain is not a valid Grain value ({s.grain!r})"))
    return errs


def part_field_errors(p: Part) -> list[tuple[str, str]]:
    """Return ``(field_name, error_message)`` for every invalid Part field."""
    errs: list[tuple[str, str]] = []
    if not isinstance(p.label, str) or not p.label.strip():
        errs.append(("label", "Label is empty (enter a part name)"))
    if not _is_real_number(p.length) or float(p.length) <= 0:
        errs.append(("length", f"Length must be > 0 mm (currently {p.length!r}; fill in Length)"))
    if not _is_real_number(p.width) or float(p.width) <= 0:
        errs.append(("width", f"Width must be > 0 mm (currently {p.width!r}; fill in Width)"))
    if not isinstance(p.quantity, int) or isinstance(p.quantity, bool) or p.quantity < 1:
        errs.append(("qty", f"Qty must be a whole number >= 1 (currently {p.quantity!r})"))
    if not isinstance(p.grain, Grain):
        errs.append(("grain", f"Grain is not a valid Grain value ({p.grain!r})"))
    return errs


def settings_field_errors(settings: Settings) -> list[tuple[str, str]]:
    """Return ``(field_name, error_message)`` for invalid settings fields."""
    errs: list[tuple[str, str]] = []
    if not _is_real_number(settings.kerf) or float(settings.kerf) < 0:
        errs.append(("kerf", f"Kerf must be a non-negative mm number (currently {settings.kerf!r})"))
    if not _is_real_number(settings.trim) or float(settings.trim) < 0:
        errs.append(("trim", f"Trim must be a non-negative mm number (currently {settings.trim!r})"))
    if settings.cut_mode not in ("guillotine", "nest"):
        errs.append(("cut_mode", f"Cut mode must be 'guillotine' or 'nest' (currently {settings.cut_mode!r})"))
    if settings.optimize_for not in ("waste", "sheets", "price"):
        errs.append(("optimize_for", f"Goal must be 'waste', 'sheets', or 'price' (currently {settings.optimize_for!r})"))
    if settings.effort not in ("fast", "balanced", "thorough"):
        errs.append(("effort", f"Effort must be 'fast', 'balanced', or 'thorough' (currently {settings.effort!r})"))
    return errs


def collect_input_errors(
    stocks: list[Stock],
    parts: list[Part],
    settings: Settings,
) -> list[str]:
    """Collect human-readable error strings for ALL invalid fields and rows.

    Unlike the old behaviour, partially filled rows are NOT skipped or dropped:
    every non-valid row is reported by its 1-based table row number.
    """
    errors: list[str] = []
    for f, msg in settings_field_errors(settings):
        errors.append(f"Settings ({f}): {msg}")

    if not stocks:
        errors.append("Lumber: enter at least one lumber row (Label, Length mm, Width mm, Qty, Price).")
    for i, s in enumerate(stocks, start=1):
        if not isinstance(s, Stock):
            errors.append(f"Lumber row {i}: expected a Stock item, got {type(s).__name__}")
            continue
        tag = s.label.strip() if isinstance(s.label, str) and s.label.strip() else "unnamed"
        for _field, msg in stock_field_errors(s):
            errors.append(f"Lumber row {i} ({tag}): {msg}")

    if not parts:
        errors.append("Parts: enter at least one part row (Label, Length mm, Width mm, Qty).")
    for i, p in enumerate(parts, start=1):
        if not isinstance(p, Part):
            errors.append(f"Parts row {i}: expected a Part item, got {type(p).__name__}")
            continue
        tag = p.label.strip() if isinstance(p.label, str) and p.label.strip() else "unnamed"
        for _field, msg in part_field_errors(p):
            errors.append(f"Parts row {i} ({tag}): {msg}")
    return errors


def validate_inputs(stocks: list[Stock], parts: list[Part], settings: Settings) -> None:
    """Assert that every lumber, part and settings field is present and valid.

    Never skips incomplete rows: any missing/invalid field raises
    ``FieldValidationError`` (which is both an ``AssertionError`` and a
    ``ValueError``).
    """
    assert isinstance(stocks, list) and isinstance(parts, list), "stocks and parts must be lists"
    errors = collect_input_errors(stocks, parts, settings)
    if errors:
        try:
            assert not errors, "\n".join(errors)
        except AssertionError as exc:
            raise FieldValidationError(errors) from exc
        raise FieldValidationError(errors)  # also guaranteed under python -O

    # Post-conditions on valid inputs — explicit invariants.
    assert len(stocks) > 0 and len(parts) > 0
    assert all(s.length > 0 and s.width > 0 and (s.unlimited or s.quantity >= 1) for s in stocks)
    assert all(math.isfinite(s.price) and s.price >= 0 for s in stocks)
    assert all(p.length > 0 and p.width > 0 and p.quantity >= 1 for p in parts)
