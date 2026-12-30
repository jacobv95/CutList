import math
from collections import Counter

import pytest

from cutlist.models import Grain, Part, Settings, Stock
from cutlist.optimizer import EPS, grain_allowed, optimize, root_workpiece_id


def simulate_sheet_cuts(sheet, kerf: float):
    """Physically simulate every emitted cut on rectangular workpieces.

    Verifies:
    * Every cut references a workpiece that physically exists at that moment.
    * Workpiece dimensions reported match the physical piece.
    * Offsets are inside the workpiece and kerf geometry is respected.
    * At the end, remaining uncut workpieces in the map is empty and the exact
      set of produced part rectangles matches sheet.placements.
    """
    has_trim = any(
        step.kerf == 0 and (step.first_desc.startswith("Trim (") or step.second_desc.startswith("Trim ("))
        for step in sheet.cuts
    )
    pieces: dict[str, tuple[float, float, float, float]] = (
        {"Sheet": (0.0, 0.0, sheet.stock.length, sheet.stock.width)}
        if has_trim
        else {root_workpiece_id(sheet): (sheet.usable_x, sheet.usable_y, sheet.usable_w, sheet.usable_h)}
    )
    produced: list[tuple[float, float, float, float]] = []

    for step in sheet.cuts:
        assert step.workpiece_id in pieces, f"Cut {step.number} references missing workpiece {step.workpiece_id}"
        (x, y, w, h) = pieces.pop(step.workpiece_id)
        assert math.isclose(w, step.workpiece_w, abs_tol=1e-3), f"Cut {step.number} width mismatch: {w} vs {step.workpiece_w}"
        assert math.isclose(h, step.workpiece_h, abs_tol=1e-3), f"Cut {step.number} height mismatch: {h} vs {step.workpiece_h}"

        k = step.kerf
        if step.direction == "V":
            assert -EPS <= step.offset <= w + EPS, f"Cut {step.number} offset {step.offset} outside width {w}"
            r1 = (x, y, min(w, max(0.0, step.offset)), h)
            rx = min(x + w, x + step.offset + k)
            r2 = (rx, y, max(0.0, x + w - rx), h)
        else:
            assert -EPS <= step.offset <= h + EPS, f"Cut {step.number} offset {step.offset} outside height {h}"
            r1 = (x, y, w, min(h, max(0.0, step.offset)))
            by = min(y + h, y + step.offset + k)
            r2 = (x, by, w, max(0.0, y + h - by))

        for desc, rect, new_id in (
            (step.first_desc, r1, step.first_new_id),
            (step.second_desc, r2, step.second_new_id),
        ):
            if desc.startswith("PART "):
                assert new_id is None
                assert rect[2] > EPS and rect[3] > EPS, f"Part from cut {step.number} has zero size {rect}"
                produced.append(rect)
            elif new_id is not None:
                assert new_id not in pieces, f"Duplicate workpiece id {new_id}"
                pieces[new_id] = rect

    assert not pieces, f"Uncut workpieces left over after sequence: {pieces}"
    return sorted(produced)


def assert_valid_solution(sol, stocks, parts, settings):
    tol = 1e-3
    # Check unplaced + placed quantities equal requested
    required = Counter()
    expected_sizes = {}
    for p in parts:
        required[p.uid] = p.quantity
        expected_sizes[p.uid] = p

    placed_counter = Counter()
    for sheet in sol.sheets:
        st = sheet.stock
        # Stock quantity respected
        # (checked across sheets below)
        # Parts inside usable bounds and no overlaps
        rects = []
        for p in sheet.placements:
            placed_counter[p.part_uid] += 1
            assert p.x >= sheet.usable_x - tol, f"Part {p.part_label} outside left trim: {p.x}"
            assert p.y >= sheet.usable_y - tol, f"Part {p.part_label} outside top trim: {p.y}"
            assert p.x + p.w <= sheet.usable_x + sheet.usable_w + tol
            assert p.y + p.h <= sheet.usable_y + sheet.usable_h + tol

            # Size matches definition (unrotated or rotated)
            orig = expected_sizes[p.part_uid]
            if not p.rotated:
                assert math.isclose(p.w, orig.length, abs_tol=tol)
                assert math.isclose(p.h, orig.width, abs_tol=tol)
            else:
                assert math.isclose(p.w, orig.width, abs_tol=tol)
                assert math.isclose(p.h, orig.length, abs_tol=tol)

            # Grain alignment check
            assert grain_allowed(p.grain, p.rotated, st.grain), (
                f"Grain violation for {p.part_label}: part grain {p.grain}, stock grain {st.grain}, rotated={p.rotated}"
            )
            rects.append(p)

        # Pairwise non-overlap with kerf
        for i in range(len(rects)):
            for j in range(i + 1, len(rects)):
                a, b = rects[i], rects[j]
                sep_x = (a.x + a.w <= b.x + tol) or (b.x + b.w <= a.x + tol)
                sep_y = (a.y + a.h <= b.y + tol) or (b.y + b.h <= a.y + tol)
                assert sep_x or sep_y, f"Parts overlap on sheet {sheet.index}: {a.part_label} & {b.part_label}"

                # If separated on X, gap must be >= kerf unless separated on Y also... actually kerf only needed
                # where two parts share a cut line; our model guarantees kerf gap on non-touching axes.
                overlap_y = min(a.y + a.h, b.y + b.h) - max(a.y, b.y)
                overlap_x = min(a.x + a.w, b.x + b.w) - max(a.x, b.x)
                if overlap_y > tol:
                    gap_x = max(b.x - (a.x + a.w), a.x - (b.x + b.w))
                    assert gap_x >= settings.kerf - tol, f"Kerf violated on X: gap={gap_x}"
                if overlap_x > tol:
                    gap_y = max(b.y - (a.y + a.h), a.y - (b.y + b.h))
                    assert gap_y >= settings.kerf - tol, f"Kerf violated on Y: gap={gap_y}"

        if sol.cut_mode == "guillotine":
            sim_rects = simulate_sheet_cuts(sheet, settings.kerf)
            expected_rects = sorted((p.x, p.y, p.w, p.h) for p in sheet.placements)
            assert len(sim_rects) == len(expected_rects)
            for sr, er in zip(sim_rects, expected_rects):
                for sv, ev in zip(sr, er):
                    assert math.isclose(sv, ev, abs_tol=tol), f"Simulated part rect {sr} != placement {er}"

    # Stock quantities respected
    used_per_stock = Counter(s.stock.uid for s in sol.sheets)
    for st in stocks:
        if not st.unlimited:
            assert used_per_stock[st.uid] <= st.quantity, f"Used too many sheets of {st.label}"

    for p in parts:
        unplaced_q = sum(q for (up, q) in sol.unplaced if up.uid == p.uid)
        assert placed_counter[p.uid] + unplaced_q == p.quantity


def test_grain_rules():
    # Stock grain along length (X)
    assert grain_allowed(Grain.LENGTH, False, Grain.LENGTH) is True
    assert grain_allowed(Grain.LENGTH, True, Grain.LENGTH) is False
    assert grain_allowed(Grain.WIDTH, True, Grain.LENGTH) is True
    assert grain_allowed(Grain.WIDTH, False, Grain.LENGTH) is False
    assert grain_allowed(Grain.NONE, True, Grain.LENGTH) is True
    # Stock grain along width (Y)
    assert grain_allowed(Grain.LENGTH, True, Grain.WIDTH) is True
    assert grain_allowed(Grain.LENGTH, False, Grain.WIDTH) is False


def test_simple_guillotine_single_sheet():
    stocks = [Stock("Plywood", 2440, 1220, 1, grain=Grain.LENGTH)]
    parts = [Part("Side", 600, 450, 8, grain=Grain.LENGTH)]
    settings = Settings(kerf=3, trim=0, unit="mm", cut_mode="guillotine")
    sol = optimize(stocks, parts, settings)
    assert sol.unplaced_count == 0
    assert len(sol.sheets) == 1
    assert_valid_solution(sol, stocks, parts, settings)
    assert sol.sheets[0].cuts  # non-empty cut sequence


def test_kerf_prevents_false_fit_on_2400_sheet():
    # 4 * 600 = 2400 exactly, but 3 cuts of 3mm kerf need 2409 -> 4 across cannot fit.
    # With grain locked along length, parts cannot rotate to fit differently.
    stocks = [Stock("Plywood", 2400, 1200, 1, grain=Grain.LENGTH)]
    parts = [Part("Side", 600, 450, 8, grain=Grain.LENGTH)]
    settings = Settings(kerf=3, trim=0, unit="mm", cut_mode="guillotine")
    sol = optimize(stocks, parts, settings)
    assert len(sol.sheets) == 1
    assert len(sol.sheets[0].placements) == 6
    assert sol.unplaced_count == 2
    assert_valid_solution(sol, stocks, parts, settings)


def test_multiple_stock_types_and_quantities():
    stocks = [
        Stock("Plywood 18mm", 2440, 1220, 3, grain=Grain.LENGTH),
        Stock("Offcut board", 1200, 600, 5, grain=Grain.WIDTH),
        Stock("Wide board", 1800, 900, 0, unlimited=True, grain=Grain.NONE),
    ]
    parts = [
        Part("Side", 720, 560, 6, grain=Grain.LENGTH),
        Part("Top", 800, 400, 4, grain=Grain.NONE),
        Part("Shelf", 720, 300, 8, grain=Grain.WIDTH),
        Part("Drawer front", 450, 180, 10, grain=Grain.NONE),
    ]
    for cut_mode in ("guillotine", "nest"):
        for obj in ("waste", "sheets"):
            settings = Settings(kerf=3.175, trim=10, cut_mode=cut_mode, optimize_for=obj, effort="balanced")
            sol = optimize(stocks, parts, settings)
            assert_valid_solution(sol, stocks, parts, settings)


@pytest.mark.parametrize("seed", [1, 7, 42, 99])
def test_randomized_stress(seed):
    import random

    rng = random.Random(seed)
    stocks = [
        Stock("Sheet A", rng.choice([2400, 2440, 2500]), rng.choice([1200, 1220, 1250]), 6, grain=rng.choice([Grain.LENGTH, Grain.NONE])),
        Stock("Sheet B", 1200, 800, 8, grain=rng.choice([Grain.WIDTH, Grain.NONE])),
    ]
    parts = []
    for i in range(8):
        parts.append(
            Part(
                f"P{i}",
                rng.randint(80, 900),
                rng.randint(60, 600),
                rng.randint(1, 6),
                grain=rng.choice([Grain.NONE, Grain.LENGTH, Grain.WIDTH]),
            )
        )
    settings = Settings(
        kerf=rng.choice([0, 3, 3.175, 4]),
        trim=rng.choice([0, 5, 12.5]),
        cut_mode="guillotine",
        optimize_for=rng.choice(["waste", "sheets"]),
        effort="balanced",
    )
    sol = optimize(stocks, parts, settings, seed=seed)
    assert_valid_solution(sol, stocks, parts, settings)


def test_finite_stock_shortage_reported():
    stocks = [Stock("Tiny", 500, 500, 1, grain=Grain.NONE)]
    parts = [Part("Big", 400, 400, 10, grain=Grain.NONE)]
    settings = Settings(kerf=3, cut_mode="guillotine", effort="fast")
    sol = optimize(stocks, parts, settings)
    assert_valid_solution(sol, stocks, parts, settings)
    assert sol.unplaced_count > 0
    assert len(sol.sheets) == 1


def test_kerf_exact_fit_boundary():
    # 3 pieces of 100mm in 306mm width with kerf 3: 100 + 3 + 100 + 3 + 100 = 306 exact
    stocks = [Stock("Exact", 306, 100, 1, grain=Grain.NONE)]
    parts = [Part("Strip", 100, 100, 3, grain=Grain.NONE)]
    settings = Settings(kerf=3, cut_mode="guillotine")
    sol = optimize(stocks, parts, settings)
    assert sol.unplaced_count == 0
    assert len(sol.sheets) == 1
    assert_valid_solution(sol, stocks, parts, settings)


def test_deterministic():
    stocks = [Stock("Ply", 2400, 1200, 10, grain=Grain.LENGTH)]
    parts = [
        Part("A", 600, 450, 5, grain=Grain.LENGTH),
        Part("B", 300, 900, 3, grain=Grain.NONE),
    ]
    settings = Settings(kerf=3, cut_mode="guillotine", effort="fast")
    s1 = optimize(stocks, parts, settings)
    s2 = optimize(stocks, parts, settings)
    assert len(s1.sheets) == len(s2.sheets)
    assert [len(s.cuts) for s in s1.sheets] == [len(s.cuts) for s in s2.sheets]


def test_optimize_for_price_minimizes_total_price_not_area():
    from cutlist.report import render_full_report

    stocks = [
        Stock("Square board", 1100, 1100, 5, price=50.0),
        Stock("Small board", 600, 600, 10, price=10.0),
    ]
    parts = [Part("Panel", 550, 550, 4)]

    waste_sol = optimize(stocks, parts, Settings(kerf=0, trim=0, optimize_for="waste", effort="fast"))
    price_sol = optimize(stocks, parts, Settings(kerf=0, trim=0, optimize_for="price", effort="fast"))

    assert waste_sol.total_price == pytest.approx(50.0)
    assert waste_sol.total_stock_area == pytest.approx(1100 * 1100)
    assert price_sol.total_price == pytest.approx(40.0)
    assert price_sol.total_price < waste_sol.total_price
    assert all(sp.stock.label == "Small board" for sp in price_sol.sheets)
    assert price_sol.unplaced_count == 0
    assert price_sol.total_price == pytest.approx(sum(sp.stock.price for sp in price_sol.sheets))

    rep = render_full_report(price_sol, Settings(kerf=0, trim=0, optimize_for="price"), stocks, parts)
    assert "Lowest price" in rep
    assert "Total lumber price: 40" in rep
    assert "$" not in rep


def test_price_tiebreak_and_zero_price_valid():
    # Blank/default price 0 is valid; goal still places every part.
    stocks = [Stock("Free sheet", 1200, 800, 2)]
    parts = [Part("P", 500, 300, 4)]
    sol = optimize(stocks, parts, Settings(kerf=3, optimize_for="price", effort="fast"))
    assert sol.unplaced_count == 0
    assert sol.total_price == 0.0


def test_edge_trim_cuts_include_top_bottom_left_right():
    """Every trimmed edge (including top and left) has an explicit cut step."""
    stocks = [Stock("Ply", 1000, 600, 1)]
    parts = [Part("A", 300, 200, 4)]
    trim = 20.0
    sol = optimize(stocks, parts, Settings(kerf=3.0, trim=trim, effort="fast"))
    sp = sol.sheets[0]
    cuts = sp.cuts
    assert len(cuts) >= 4

    # First four steps remove top, bottom, left, right trim bands.
    top, bottom, left, right = cuts[:4]
    assert top.direction == "H" and top.cut_position_global() == pytest.approx(trim)
    assert top.first_desc.startswith("Trim (") and top.second_new_id == "A"

    assert bottom.direction == "H" and bottom.cut_position_global() == pytest.approx(600 - trim)
    assert bottom.second_desc.startswith("Trim (") and bottom.first_new_id == "B"

    assert left.direction == "V" and left.cut_position_global() == pytest.approx(trim)
    assert left.first_desc.startswith("Trim (") and left.second_new_id == "C"

    assert right.direction == "V" and right.cut_position_global() == pytest.approx(1000 - trim)
    assert right.second_desc.startswith("Trim (") and right.first_new_id == root_workpiece_id(sp)

    # Remaining cuts operate on the trimmed blank.
    assert cuts[4].workpiece_id == root_workpiece_id(sp)
    assert cuts[4].workpiece_x == pytest.approx(trim)
    assert cuts[4].workpiece_y == pytest.approx(trim)
    assert cuts[4].workpiece_w == pytest.approx(1000 - 2 * trim)
    assert cuts[4].workpiece_h == pytest.approx(600 - 2 * trim)

    # No trim cuts when trim is zero.
    clean = optimize(stocks, parts, Settings(kerf=3.0, trim=0.0, effort="fast"))
    assert not any("Trim (" in c.first_desc or "Trim (" in c.second_desc for c in clean.sheets[0].cuts)
