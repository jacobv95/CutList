"""2D cut list optimization with grain matching, kerf and edge trimming.

Two packing engines are provided:

* ``guillotine`` (default): every part placement is produced by straight,
  edge-to-edge cuts on rectangular workpieces (table saw / track saw friendly).
  A cut tree is maintained during packing so we can emit an exact, ordered list
  of cuts, each referencing a physical rectangular workpiece and an offset from
  its left or top edge.
* ``nest``: MaxRects free-rectangle packing for CNC / non-guillotine layouts.

Multiple heuristic configurations and seeded orderings are run in a
multi-start loop and the best solution according to the selected objective is
kept.
"""

from __future__ import annotations

import math
import random
import time
from collections import Counter
from dataclasses import dataclass

from cutlist.models import (
    Cut,
    CutStep,
    Grain,
    Leaf,
    Part,
    PlacedPart,
    Settings,
    SheetPlan,
    Solution,
    Stock,
    node_parts_count,
    validate_inputs,
)
from cutlist.units import MM, format_length

EPS = 1e-6


def stock_grain_axis(grain: Grain) -> str | None:
    if grain == Grain.LENGTH:
        return "X"
    if grain == Grain.WIDTH:
        return "Y"
    return None


def grain_allowed(part_grain: Grain, rotated: bool, stock_grain: Grain) -> bool:
    """Return True if a part's grain can align with the stock grain direction.

    Unrotated: part length runs along X, part width along Y.
    Rotated 90°: part length runs along Y, part width along X.
    """
    if part_grain == Grain.NONE or stock_grain == Grain.NONE:
        return True
    if not rotated:
        p_axis = "X" if part_grain == Grain.LENGTH else "Y"
    else:
        p_axis = "Y" if part_grain == Grain.LENGTH else "X"
    return p_axis == stock_grain_axis(stock_grain)


def orientations_for(part: Part, stock: Stock) -> list[tuple[float, float, bool]]:
    """Return allowed (placed_width, placed_height, rotated) tuples."""
    result: list[tuple[float, float, bool]] = []
    for rotated in (False, True):
        if grain_allowed(part.grain, rotated, stock.grain):
            w = part.width if rotated else part.length
            h = part.length if rotated else part.width
            result.append((w, h, rotated))
    return result


def _letter_id(n: int) -> str:
    """1 -> A, 26 -> Z, 27 -> AA ..."""
    s = ""
    while n > 0:
        n, rem = divmod(n - 1, 26)
        s = chr(ord("A") + rem) + s
    return s


def _split_leaf(
    leaf: Leaf,
    pw: float,
    ph: float,
    placement: PlacedPart,
    kerf: float,
    v_first: bool,
) -> tuple[object, list[tuple[Leaf, Cut, str]]]:
    """Replace a free leaf with a cut subtree + part leaf, returning new free leaves.

    Each returned free leaf is paired with ``(leaf, immediate_parent_cut, slot)``
    so parent pointers for future replacements stay exact.
    """
    x, y, w, h = leaf.x, leaf.y, leaf.w, leaf.h
    x_end, y_end = x + w, y + h
    rw = w - pw
    rh = h - ph
    need_v = rw > EPS
    need_h = rh > EPS

    part_leaf = Leaf(x, y, pw, ph, kind="part", placement=placement)
    new_free: list[tuple[Leaf, Cut, str]] = []

    def right_rem(right_of_x: float, ry: float, rh_height: float) -> Leaf:
        left = min(x_end, right_of_x + kerf)
        width = max(0.0, x_end - left)
        kind = "free" if (width > EPS and rh_height > EPS) else "waste"
        return Leaf(left, ry, width, rh_height, kind=kind)

    def below_rem(below_y: float, bx: float, bwidth: float) -> Leaf:
        top = min(y_end, below_y + kerf)
        height = max(0.0, y_end - top)
        kind = "free" if (height > EPS and bwidth > EPS) else "waste"
        return Leaf(bx, top, bwidth, height, kind=kind)

    if need_v and need_h:
        if v_first:
            below = below_rem(y + ph, x, pw)
            inner = Cut(x, y, pw, h, "H", ph, kerf, part_leaf, below)
            right = right_rem(x + pw, y, h)
            root = Cut(x, y, w, h, "V", pw, kerf, inner, right)
            if below.kind == "free":
                new_free.append((below, inner, "second"))
            if right.kind == "free":
                new_free.append((right, root, "second"))
        else:
            right = right_rem(x + pw, y, ph)
            inner = Cut(x, y, w, ph, "V", pw, kerf, part_leaf, right)
            below = below_rem(y + ph, x, w)
            root = Cut(x, y, w, h, "H", ph, kerf, inner, below)
            if right.kind == "free":
                new_free.append((right, inner, "second"))
            if below.kind == "free":
                new_free.append((below, root, "second"))
        return root, new_free

    if need_v:
        right = right_rem(x + pw, y, h)
        root = Cut(x, y, w, h, "V", pw, kerf, part_leaf, right)
        if right.kind == "free":
            new_free.append((right, root, "second"))
        return root, new_free

    if need_h:
        below = below_rem(y + ph, x, w)
        root = Cut(x, y, w, h, "H", ph, kerf, part_leaf, below)
        if below.kind == "free":
            new_free.append((below, root, "second"))
        return root, new_free

    return part_leaf, []


def _choose_split(
    fw: float,
    fh: float,
    pw: float,
    ph: float,
    kerf: float,
    split_rule: str,
) -> bool:
    """Return True for vertical-cut-first placement inside (fw, fh)."""
    rw = fw - pw
    rh = fh - ph
    if split_rule == "shorter_leftover":
        # Keep the larger leftover dimension as a full-span strip.
        return rw >= rh
    if split_rule == "longer_leftover":
        return rw < rh
    # max_free: pick split that preserves the largest contiguous free rectangle
    v_best = max(max(0.0, rw - kerf) * fh, pw * max(0.0, rh - kerf))
    h_best = max(fw * max(0.0, rh - kerf), max(0.0, rw - kerf) * ph)
    return v_best >= h_best


def _fit_key(leaf_x: float, leaf_y: float, fw: float, fh: float, pw: float, ph: float, kerf: float, fit_rule: str):
    rw = max(0.0, fw - pw - kerf)
    rh = max(0.0, fh - ph - kerf)
    short_side = min(rw, rh)
    long_side = max(rw, rh)
    leftover_area = fw * fh - pw * ph
    if fit_rule == "bssf":
        return (0, short_side, long_side, leftover_area, leaf_y + leaf_x)
    if fit_rule == "baf":
        return (0, leftover_area, short_side, long_side, leaf_y + leaf_x)
    # bottom-left compactness: pack tightly toward top-left corner
    return (1, leaf_y + ph, leaf_x + pw, short_side, leftover_area)


class _GuillotineSheet:
    def __init__(self, stock: Stock, kerf: float, trim: float):
        self.stock = stock
        self.kerf = kerf
        self.trim = trim
        ux = trim
        uy = trim
        uw = max(0.0, stock.length - 2 * trim)
        uh = max(0.0, stock.width - 2 * trim)
        self.usable_x, self.usable_y, self.usable_w, self.usable_h = ux, uy, uw, uh
        root = Leaf(ux, uy, uw, uh, kind="free") if uw > EPS and uh > EPS else None
        self.root: object = root
        self.free: list[Leaf] = [root] if root is not None else []
        self._parents: dict[int, tuple[Cut, str]] = {}
        self.placements: list[PlacedPart] = []

    def candidates(self, part: Part, color_index: int, instance: int, fit_rule: str, split_rule: str):
        kerf = self.kerf
        for leaf in self.free:
            for w, h, rotated in orientations_for(part, self.stock):
                if w <= leaf.w + EPS and h <= leaf.h + EPS:
                    for v_first in (True, False) if (leaf.w - w > EPS and leaf.h - h > EPS) else (True,):
                        key = _fit_key(leaf.x, leaf.y, leaf.w, leaf.h, w, h, kerf, fit_rule)
                        # Minor preference bonus for the rule's preferred split direction
                        pref_v = _choose_split(leaf.w, leaf.h, w, h, kerf, split_rule)
                        split_pen = 0 if v_first == pref_v else 1
                        full_key = (split_pen,) + key if fit_rule != "bl" else key + (split_pen,)
                        yield full_key, leaf, w, h, rotated, v_first

    def apply(self, leaf: Leaf, w: float, h: float, rotated: bool, v_first: bool, part: Part, color_index: int, instance: int) -> None:
        placement = PlacedPart(
            part_uid=part.uid,
            part_label=part.label.strip() or "Part",
            color_index=color_index,
            instance=instance,
            x=leaf.x,
            y=leaf.y,
            w=min(w, leaf.w),
            h=min(h, leaf.h),
            rotated=rotated,
            orig_length=part.length,
            orig_width=part.width,
            grain=part.grain,
        )
        node, new_free = _split_leaf(leaf, placement.w, placement.h, placement, self.kerf, v_first)

        parent_info = self._parents.pop(id(leaf), None)
        if parent_info is None:
            self.root = node
        else:
            parent, slot = parent_info
            setattr(parent, slot, node)

        self.free.remove(leaf)
        for fl, p_cut, p_slot in new_free:
            self._parents[id(fl)] = (p_cut, p_slot)
            self.free.append(fl)

        self.placements.append(placement)

    def free_rects(self) -> list[tuple[float, float, float, float]]:
        return [(l.x, l.y, l.w, l.h) for l in self.free if l.kind == "free"]


class _NestSheet:
    """MaxRects packer with kerf separation."""

    def __init__(self, stock: Stock, kerf: float, trim: float):
        self.stock = stock
        self.kerf = kerf
        self.trim = trim
        ux, uy = trim, trim
        uw = max(0.0, stock.length - 2 * trim)
        uh = max(0.0, stock.width - 2 * trim)
        self.usable_x, self.usable_y, self.usable_w, self.usable_h = ux, uy, uw, uh
        self.free_rects: list[tuple[float, float, float, float]] = (
            [(ux, uy, uw, uh)] if uw > EPS and uh > EPS else []
        )
        self.placements: list[PlacedPart] = []
        self.root = None

    def candidates(self, part: Part, color_index: int, instance: int, fit_rule: str, split_rule: str):
        for (fx, fy, fw, fh) in self.free_rects:
            for w, h, rotated in orientations_for(part, self.stock):
                if w <= fw + EPS and h <= fh + EPS:
                    key = _fit_key(fx, fy, fw, fh, w, h, self.kerf, "baf" if fit_rule == "bl" else fit_rule)
                    if fit_rule == "bl":
                        key = (0, fy + h, fx + w, 0, 0)
                    yield key, (fx, fy, fw, fh), w, h, rotated, False

    def apply(self, target_rect, w: float, h: float, rotated: bool, v_first: bool, part: Part, color_index: int, instance: int) -> None:
        tx, ty, tw, th = target_rect
        placement = PlacedPart(
            part_uid=part.uid,
            part_label=part.label.strip() or "Part",
            color_index=color_index,
            instance=instance,
            x=tx,
            y=ty,
            w=w,
            h=h,
            rotated=rotated,
            orig_length=part.length,
            orig_width=part.width,
            grain=part.grain,
        )
        ux_end = self.usable_x + self.usable_w
        uy_end = self.usable_y + self.usable_h
        used = (tx, ty, min(ux_end, tx + w + self.kerf) - tx, min(uy_end, ty + h + self.kerf) - ty)

        new_free: list[tuple[float, float, float, float]] = []
        for (fx, fy, fw, fh) in self.free_rects:
            if not _intersects((fx, fy, fw, fh), used):
                new_free.append((fx, fy, fw, fh))
                continue
            # Top strip
            if used[1] > fy + EPS:
                new_free.append((fx, fy, fw, used[1] - fy))
            # Bottom strip
            u_bottom = used[1] + used[3]
            if u_bottom < fy + fh - EPS:
                new_free.append((fx, u_bottom, fw, fy + fh - u_bottom))
            # Left strip
            if used[0] > fx + EPS:
                new_free.append((fx, fy, used[0] - fx, fh))
            # Right strip
            u_right = used[0] + used[2]
            if u_right < fx + fw - EPS:
                new_free.append((u_right, fy, fx + fw - u_right, fh))

        self.free_rects = _prune_free_rects(new_free)
        self.placements.append(placement)


def _intersects(a: tuple[float, float, float, float], b: tuple[float, float, float, float]) -> bool:
    return (
        a[0] < b[0] + b[2] - EPS
        and a[0] + a[2] > b[0] + EPS
        and a[1] < b[1] + b[3] - EPS
        and a[1] + a[3] > b[1] + EPS
    )


def _prune_free_rects(rects: list[tuple[float, float, float, float]]) -> list[tuple[float, float, float, float]]:
    clean = [r for r in rects if r[2] > EPS and r[3] > EPS]
    keep: list[tuple[float, float, float, float]] = []
    for i, a in enumerate(clean):
        contained = False
        for j, b in enumerate(clean):
            if i == j:
                continue
            if (
                a[0] >= b[0] - EPS
                and a[1] >= b[1] - EPS
                and a[0] + a[2] <= b[0] + b[2] + EPS
                and a[1] + a[3] <= b[1] + b[3] + EPS
            ):
                # Avoid dropping duplicates twice: drop i when j < i for identical rects
                if a != b or j < i:
                    contained = True
                    break
        if not contained:
            keep.append(a)
    return keep


@dataclass
class _Instance:
    part: Part
    color_index: int
    instance: int


def root_workpiece_id(sheet: SheetPlan) -> str:
    if sheet.usable_x > EPS or sheet.usable_y > EPS or sheet.usable_w < sheet.stock.length - EPS or sheet.usable_h < sheet.stock.width - EPS:
        return "Blank"
    return "Sheet"


def _edge_trim_steps(sheet: SheetPlan, unit: str = MM) -> list[CutStep]:
    """Explicit guillotine cuts that strip the trim band off all four sheet edges.

    Kerf is already inside each removed trim strip so the remaining Blank matches
    the usable area ``(usable_x, usable_y, usable_w, usable_h)`` exactly.
    """
    L, W = sheet.stock.length, sheet.stock.width
    ux, uy, uw, uh = sheet.usable_x, sheet.usable_y, sheet.usable_w, sheet.usable_h
    t_left, t_top = ux, uy
    t_right = max(0.0, L - (ux + uw))
    t_bottom = max(0.0, W - (uy + uh))
    if max(t_left, t_top, t_right, t_bottom) <= EPS:
        return []

    def fmt(v: float) -> str:
        return format_length(v, unit)

    root_label = root_workpiece_id(sheet)
    return [
        # 1. Top edge: horizontal cut at y = t_top across the full sheet width.
        CutStep(
            1, "Sheet", L, W, "H", t_top, 0.0,
            f"Trim ({fmt(L)}×{fmt(t_top)})",
            f"A ({fmt(L)}×{fmt(W - t_top)})",
            None, "A", 0.0, 0.0,
        ),
        # 2. Bottom edge: horizontal cut on A at local y = uh (global W - t_bottom).
        CutStep(
            2, "A", L, W - t_top, "H", uh, 0.0,
            f"B ({fmt(L)}×{fmt(uh)})",
            f"Trim ({fmt(L)}×{fmt(t_bottom)})",
            "B", None, 0.0, t_top,
        ),
        # 3. Left edge: vertical cut on B at local x = t_left (left of leftmost panels).
        CutStep(
            3, "B", L, uh, "V", t_left, 0.0,
            f"Trim ({fmt(t_left)}×{fmt(uh)})",
            f"C ({fmt(L - t_left)}×{fmt(uh)})",
            None, "C", 0.0, t_top,
        ),
        # 4. Right edge: vertical cut on C at local x = uw (global L - t_right).
        CutStep(
            4, "C", L - t_left, uh, "V", uw, 0.0,
            f"{root_label} ({fmt(uw)}×{fmt(uh)})",
            f"Trim ({fmt(t_right)}×{fmt(uh)})",
            root_label, None, t_left, t_top,
        ),
    ]


def build_cut_steps(sheet: SheetPlan, kerf: float, unit: str = MM) -> list[CutStep]:
    """Convert a guillotine cut tree into an ordered, executable cut list."""
    steps: list[CutStep] = _edge_trim_steps(sheet, unit)
    counter = 3 if steps else 0
    root_label = root_workpiece_id(sheet)

    def fmt(v: float) -> str:
        return format_length(v, unit)

    def visit(node: object, wid: str) -> None:
        nonlocal counter
        if not isinstance(node, Cut):
            return
        if node_parts_count(node) == 0:
            return

        # Describe first child
        first_new: str | None = None
        first_node = node.first
        if isinstance(first_node, Leaf) and first_node.kind == "part" and first_node.placement:
            p = first_node.placement
            first_desc = f"PART {p.part_label} ({fmt(p.w)}×{fmt(p.h)})"
        elif node_parts_count(first_node) > 0:
            counter += 1
            first_new = _letter_id(counter)
            first_desc = f"{first_new} ({fmt(first_node.w)}×{fmt(first_node.h)})"
        else:
            if first_node.w > EPS and first_node.h > EPS:
                first_desc = f"Offcut ({fmt(first_node.w)}×{fmt(first_node.h)})"
            else:
                first_desc = "Scrap / kerf"

        # Describe second child
        second_new: str | None = None
        second_node = node.second
        if isinstance(second_node, Leaf) and second_node.kind == "part" and second_node.placement:
            p = second_node.placement
            second_desc = f"PART {p.part_label} ({fmt(p.w)}×{fmt(p.h)})"
        elif node_parts_count(second_node) > 0:
            counter += 1
            second_new = _letter_id(counter)
            second_desc = f"{second_new} ({fmt(second_node.w)}×{fmt(second_node.h)})"
        else:
            if second_node.w > EPS and second_node.h > EPS:
                second_desc = f"Offcut ({fmt(second_node.w)}×{fmt(second_node.h)})"
            else:
                second_desc = "Scrap / kerf"

        steps.append(
            CutStep(
                number=len(steps) + 1,
                workpiece_id=wid,
                workpiece_w=node.w,
                workpiece_h=node.h,
                direction=node.direction,
                offset=node.offset,
                kerf=kerf,
                first_desc=first_desc,
                second_desc=second_desc,
                first_new_id=first_new,
                second_new_id=second_new,
                workpiece_x=node.x,
                workpiece_y=node.y,
            )
        )

        if first_new is not None:
            visit(first_node, first_new)
        if second_new is not None:
            visit(second_node, second_new)

    visit(sheet.root, root_label)
    return steps


def _largest_offcut_area(sheets: list[SheetPlan]) -> float:
    best = 0.0
    for s in sheets:
        for (_, _, w, h) in s.free_rects:
            best = max(best, w * h)
    return best


def _score_solution(
    sheets: list[SheetPlan],
    unplaced_count: int,
    optimize_for: str,
) -> tuple:
    total_stock_area = sum(s.stock_area for s in sheets)
    total_cuts = sum(
        _count_cuts(s.root) if s.root is not None else 0 for s in sheets
    )
    if optimize_for == "sheets":
        return (unplaced_count, len(sheets), total_stock_area, -_largest_offcut_area(sheets), total_cuts)
    if optimize_for == "price":
        total_price = round(sum(float(s.stock.price) for s in sheets), 6)
        return (unplaced_count, total_price, total_stock_area, len(sheets), -_largest_offcut_area(sheets), total_cuts)
    return (unplaced_count, total_stock_area, len(sheets), -_largest_offcut_area(sheets), total_cuts)


def _count_cuts(node: object) -> int:
    if not isinstance(node, Cut):
        return 0
    if node_parts_count(node) == 0:
        return 0
    return 1 + _count_cuts(node.first) + _count_cuts(node.second)


def _sort_instances(instances: list[_Instance], sort_idx: int, rng: random.Random) -> list[_Instance]:
    items = list(instances)
    if sort_idx == 0:
        items.sort(key=lambda it: it.part.length * it.part.width, reverse=True)
    elif sort_idx == 1:
        items.sort(key=lambda it: (max(it.part.length, it.part.width), it.part.length * it.part.width), reverse=True)
    elif sort_idx == 2:
        items.sort(key=lambda it: (min(it.part.length, it.part.width), it.part.length * it.part.width), reverse=True)
    elif sort_idx == 3:
        items.sort(key=lambda it: 2 * (it.part.length + it.part.width), reverse=True)
    elif sort_idx == 4:
        items.sort(
            key=lambda it: (
                0 if it.part.grain != Grain.NONE else 1,
                -(it.part.length * it.part.width),
            )
        )
    elif sort_idx == 5:
        items.sort(key=lambda it: it.part.width, reverse=True)
    else:
        # Seeded perturbed area ordering
        items.sort(key=lambda it: it.part.length * it.part.width * rng.uniform(0.75, 1.25), reverse=True)
    return items


def _pack_once(
    stocks: list[Stock],
    instances: list[_Instance],
    settings: Settings,
    part_order: list[_Instance],
    fit_rule: str,
    split_rule: str,
    new_sheet_rule: str,
) -> Solution:
    sheet_cls = _GuillotineSheet if settings.cut_mode == "guillotine" else _NestSheet
    open_sheets: list = []
    used_stock_qty: Counter[str] = Counter()
    kerf = settings.kerf
    trim = settings.trim

    for inst in part_order:
        part = inst.part
        # 1. Try open sheets first
        best_open = None
        best_open_key = None
        for si, sheet in enumerate(open_sheets):
            for cand in sheet.candidates(part, inst.color_index, inst.instance, fit_rule, split_rule):
                key, target, w, h, rotated, v_first = cand
                # Prefer earlier sheets slightly when fit scores are close
                composite = (key, si)
                if best_open_key is None or composite < best_open_key:
                    best_open_key = composite
                    best_open = (sheet, target, w, h, rotated, v_first)
        if best_open is not None:
            sheet, target, w, h, rotated, v_first = best_open
            sheet.apply(target, w, h, rotated, v_first, part, inst.color_index, inst.instance)
            continue

        # 2. Need to open a new sheet: choose best stock type
        best_new = None
        best_new_score = None
        for st in stocks:
            if not st.unlimited and used_stock_qty[st.uid] >= st.quantity:
                continue
            uw = st.length - 2 * trim
            uh = st.width - 2 * trim
            if uw <= EPS or uh <= EPS:
                continue
            # Check whether part fits in this stock at all
            fitting_orients = [
                (w, h, r) for (w, h, r) in orientations_for(part, st)
                if w <= uw + EPS and h <= uh + EPS
            ]
            if not fitting_orients:
                continue
            # Evaluate orientation options for initial placement
            for (w, h, r) in fitting_orients:
                rw = max(0.0, uw - w - kerf)
                rh = max(0.0, uh - h - kerf)
                leftover_area = uw * uh - w * h
                short_left = min(rw, rh)
                if new_sheet_rule == "cheapest":
                    # Lowest board price first, then least wasted area and best price/area density.
                    score = (st.price, leftover_area, st.price / max(1.0, uw * uh), short_left)
                elif new_sheet_rule == "largest":
                    score = (-uw * uh, leftover_area, short_left)
                elif new_sheet_rule == "smallest":
                    score = (uw * uh, leftover_area, short_left)
                else:  # min_waste / best fit
                    score = (leftover_area, -uw * uh, short_left)
                # Fit rule variation in tie-break
                if fit_rule == "bssf":
                    score = score + (short_left,)
                if best_new_score is None or score < best_new_score:
                    best_new_score = score
                    best_new = (st, w, h, r)

        if best_new is None:
            # Cannot place this part with available stock right now; keep unplaced.
            continue

        st, w, h, r = best_new
        new_sheet = sheet_cls(st, kerf, trim)
        # Place into root / first free rect
        cand = next(new_sheet.candidates(part, inst.color_index, inst.instance, fit_rule, split_rule), None)
        if cand is None:
            # Shouldn't happen because we checked fit, but guard anyway
            continue
        _, target, cw, ch, crot, cv = cand
        new_sheet.apply(target, cw, ch, crot, cv, part, inst.color_index, inst.instance)
        open_sheets.append(new_sheet)
        used_stock_qty[st.uid] += 1

    # Build unplaced summary by comparing required vs placed part_uids
    required = Counter(inst.part.uid for inst in instances)
    placed = Counter()
    for sh in open_sheets:
        for p in sh.placements:
            placed[p.part_uid] += 1

    unplaced: list[tuple[Part, int]] = []
    for part in {inst.part.uid: inst.part for inst in instances}.values():
        missing = required[part.uid] - placed[part.uid]
        if missing > 0:
            unplaced.append((part, missing))
    # Preserve original part order for unplaced listing
    order_index = {inst.part.uid: i for i, inst in enumerate(instances)}
    unplaced.sort(key=lambda t: order_index.get(t[0].uid, 0))

    sheets_out: list[SheetPlan] = []
    for idx, sh in enumerate(open_sheets, start=1):
        sp = SheetPlan(
            index=idx,
            stock=sh.stock,
            placements=sh.placements,
            usable_x=sh.usable_x,
            usable_y=sh.usable_y,
            usable_w=sh.usable_w,
            usable_h=sh.usable_h,
            root=sh.root if settings.cut_mode == "guillotine" else None,
            free_rects=sh.free_rects() if settings.cut_mode == "guillotine" else [],
        )
        if settings.cut_mode == "guillotine":
            sp.cuts = build_cut_steps(sp, kerf, settings.unit)
        sheets_out.append(sp)

    return Solution(
        sheets=sheets_out,
        unplaced=unplaced,
        cut_mode=settings.cut_mode,
        optimize_for=settings.optimize_for,
    )


def optimize(
    stocks: list[Stock],
    parts: list[Part],
    settings: Settings,
    seed: int = 12345,
) -> Solution:
    """Optimize the cut list. Deterministic for a given input + seed.

    Every lumber and part field is validated strictly first: incomplete or invalid
    rows are never skipped — they raise ``FieldValidationError`` (both an
    ``AssertionError`` and a ``ValueError``) via explicit assertions.
    """
    start_time = time.perf_counter()

    validate_inputs(stocks, parts, settings)

    clean_stocks = list(stocks)
    instances: list[_Instance] = []
    for ci, part in enumerate(parts):
        assert part.quantity >= 1 and part.length > 0 and part.width > 0
        for k in range(1, part.quantity + 1):
            instances.append(_Instance(part=part, color_index=ci, instance=k))

    assert clean_stocks and instances, "validated inputs must contain stock and part instances"

    base_runs = {"fast": 14, "balanced": 48, "thorough": 160}.get(settings.effort, 48)
    n_parts = len(instances)
    if n_parts > 120:
        base_runs = max(8, int(base_runs * 120 / n_parts))

    sort_orders = [0, 1, 2, 3, 4, 5] + list(range(6, 18))
    fit_rules = ["bssf", "baf", "bl"]
    split_rules = ["shorter_leftover", "longer_leftover", "max_free"]
    if settings.optimize_for == "price":
        new_sheet_rules = ["cheapest", "smallest", "min_waste"]
    elif settings.optimize_for == "waste":
        new_sheet_rules = ["min_waste", "largest", "smallest"]
    else:
        new_sheet_rules = ["largest", "min_waste"]

    rng = random.Random(seed)
    best_sol: Solution | None = None
    best_score: tuple | None = None
    runs_done = 0

    for r in range(base_runs):
        sort_idx = sort_orders[r % len(sort_orders)] if r < len(sort_orders) * 2 else rng.choice(sort_orders)
        fit_rule = fit_rules[r % len(fit_rules)] if r < len(fit_rules) * 6 else rng.choice(fit_rules)
        split_rule = split_rules[(r // 3) % len(split_rules)] if r < 36 else rng.choice(split_rules)
        new_sheet_rule = new_sheet_rules[(r // 2) % len(new_sheet_rules)] if r < 36 else rng.choice(new_sheet_rules)

        ordered = _sort_instances(instances, sort_idx, rng)
        sol = _pack_once(clean_stocks, instances, settings, ordered, fit_rule, split_rule, new_sheet_rule)
        runs_done += 1
        score = _score_solution(sol.sheets, sol.unplaced_count, settings.optimize_for)
        if best_score is None or score < best_score:
            best_score = score
            best_sol = sol

    assert best_sol is not None
    best_sol.runs = runs_done
    best_sol.elapsed_ms = (time.perf_counter() - start_time) * 1000
    # Rebuild cut step strings with display unit for rendering
    if settings.cut_mode == "guillotine":
        for sp in best_sol.sheets:
            sp.cuts = build_cut_steps(sp, settings.kerf, settings.unit)
    return best_sol
