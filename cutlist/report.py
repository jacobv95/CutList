"""Human-readable formatting of cut plans and printable reports."""

from __future__ import annotations

from cutlist.models import Part, Settings, SheetPlan, Solution, Stock
from cutlist.optimizer import root_workpiece_id
from cutlist.units import MM, format_length, format_price, format_size, unit_label


def cut_row_cells(step, unit: str = MM) -> tuple[str, str, str, str]:
    """Return (workpiece, cut, result_1, result_2) strings for a cut step."""
    u = unit_label(unit)
    dims = f"{format_length(step.workpiece_w, unit)}×{format_length(step.workpiece_h, unit)}"
    wid = step.workpiece_id
    workpiece = f"{wid} ({dims})" if wid in ("Sheet", "Blank") else f"{wid} ({dims})"
    off = format_length(step.offset, unit)
    if step.direction == "V":
        cut_desc = f"Vertical cut at {off} from left"
    else:
        cut_desc = f"Horizontal cut at {off} from top"
    r1 = step.first_desc
    r2 = step.second_desc if step.second_desc != "Scrap / kerf" else "—"
    return workpiece, cut_desc, r1, r2


def _short_piece_desc(desc: str) -> str:
    return desc


def render_sheet_text(sheet: SheetPlan, settings: Settings) -> str:
    unit = MM
    u = unit_label(unit)
    lines: list[str] = []
    st = sheet.stock
    grain_txt = {"none": "none", "length": "along length (horizontal)", "width": "along width (vertical)"}[st.grain.value]
    lines.append(
        f"Sheet {sheet.index}: {st.label or 'Stock'} {format_size(st.length, st.width, unit)} {u}  |  Grain: {grain_txt}  |  Utilization: {sheet.utilization * 100:.1f}%"
    )
    if settings.trim > 0:
        lines.append(
            f"Edge trim: cut {format_length(settings.trim, unit)} {u} off all 4 edges first -> Blank is "
            f"{format_length(sheet.usable_w, unit)}×{format_length(sheet.usable_h, unit)} {u} (workpiece 'Blank' below)."
        )
    lines.append(f"Saw kerf: {format_length(settings.kerf, unit)} {u} (already accounted for in all offsets and remaining sizes)")
    lines.append("")

    # Cut sequence (guillotine) or placement list (nest)
    if settings.cut_mode == "guillotine" and sheet.cuts:
        lines.append("CUT SEQUENCE (top / left edges are as shown on the diagram; work downward):")
        for step in sheet.cuts:
            cut_row = cut_row_cells(step, unit)
            arrow_dir = "left piece" if step.direction == "V" else "top piece"
            other_dir = "right piece" if step.direction == "V" else "bottom piece"
            lines.append(
                f"  Cut {step.number:>2}: Take {step.workpiece_id} ({format_length(step.workpiece_w, unit)}×{format_length(step.workpiece_h, unit)} {u}). "
                f"{cut_row[1]} ->"
            )
            lines.append(f"           {arrow_dir}:  {step.first_desc}")
            if step.second_desc != "Scrap / kerf":
                lines.append(f"           {other_dir}:  {step.second_desc}")
            else:
                lines.append(f"           {other_dir}:  consumed by saw kerf")
        lines.append("")

    lines.append(f"PARTS ON THIS SHEET (positions from sheet top-left corner, dimensions W×H as placed):")
    lines.append(f"  {'#':>3}  {'Label':<20} {'Size (L×W placed)':<18} {'X (from left)':<14} {'Y (from top)':<14} {'Rotated':<8} Grain")
    for i, p in enumerate(sheet.placements, start=1):
        lbl = (p.part_label + (f" #{p.instance}" if p.instance > 1 else ""))[:20]
        size_s = format_size(p.w, p.h, unit)
        x_s = format_length(p.x, unit)
        y_s = format_length(p.y, unit)
        rot_s = "yes" if p.rotated else "no"
        g = p.grain_symbol() or "-"
        lines.append(f"  {i:>3}  {lbl:<20} {size_s:<18} {x_s:<14} {y_s:<14} {rot_s:<8} {g}")

    if settings.cut_mode == "guillotine":
        offcuts = sheet.large_offcuts(unit, limit=5)
        if offcuts:
            lines.append("")
            off_s = ", ".join(f"{format_length(w, unit)}×{format_length(h, unit)}" for (w, h) in offcuts)
            lines.append(f"Reusable offcuts available (after making cuts above): {off_s} {u}")
    return "\n".join(lines)


def render_full_report(
    sol: Solution,
    settings: Settings,
    stocks: list[Stock],
    parts: list[Part],
) -> str:
    unit = MM
    u = unit_label(unit)
    bar = "=" * 92
    sub = "-" * 92
    out: list[str] = [bar, "CUT LIST OPTIMIZATION REPORT", bar]

    mode_txt = "Guillotine (edge-to-edge saw cuts)" if sol.cut_mode == "guillotine" else "Nesting (MaxRects, non-guillotine)"
    obj_txt = {"sheets": "Fewest sheets", "price": "Lowest price"}.get(sol.optimize_for, "Least waste")
    out.append(f"Cut mode: {mode_txt}   |   Optimized for: {obj_txt}")
    out.append(f"Kerf: {format_length(settings.kerf, unit)} {u}   |   Edge trim: {format_length(settings.trim, unit)} {u}   |   Units: {u}")
    out.append("")

    out.append(sub)
    out.append("SUMMARY")
    out.append(sub)
    out.append(f"Sheets used: {len(sol.sheets)}   |   Parts placed: {sol.placed_count}   |   Unplaced: {sol.unplaced_count}")
    out.append(f"Total lumber price: {format_price(sol.total_price)}")
    out.append(f"Overall material utilization: {sol.utilization * 100:.1f}%   (waste/kerf/trim: {(1 - sol.utilization) * 100:.1f}%)")
    if sol.cut_mode == "guillotine":
        out.append(f"Total saw cuts: {sol.total_cuts}")
    if sol.sheets_by_stock():
        out.append("Stock sheets required:")
        for (st, cnt) in sol.sheets_by_stock():
            g = {"none": "no grain", "length": "grain along length", "width": "grain along width"}[st.grain.value]
            avail = "unlimited" if st.unlimited else f"of {st.quantity} available"
            out.append(
                f"  - {st.label or 'Stock'} {format_size(st.length, st.width, unit)} {u}: {cnt} sheet(s) needed "
                f"({avail}, {g}, price {format_price(st.price)} each, subtotal {format_price(st.price * cnt)})"
            )
    out.append("")

    out.append(sub)
    out.append("INPUT PARTS")
    out.append(sub)
    for p in parts:
        g = {  # noqa: F841
            "none": "any grain",
            "length": "grain along length",
            "width": "grain along width",
        }[p.grain.value]
        out.append(f"  - {p.label or 'Part'}: {p.quantity} × {format_size(p.length, p.width, unit)} {u}  ({g})")
    out.append("")

    if sol.unplaced:
        out.append(sub)
        out.append("WARNING — UNPLACED PARTS (not enough suitable lumber)")
        out.append(sub)
        for (p, q) in sol.unplaced:
            out.append(f"  - {p.label or 'Part'} {format_size(p.length, p.width, unit)} {u}: {q} piece(s) unplaced")
        out.append("")

    for sheet in sol.sheets:
        out.append(bar)
        out.append(render_sheet_text(sheet, settings))
        out.append("")

    out.append(sub)
    out.append("HOW TO READ THIS PLAN")
    out.append(sub)
    out.append("* 'Vertical cut at X from left' = cut straight down parallel to the vertical sides, X from the left edge.")
    out.append("* 'Horizontal cut at X from top' = cut straight across parallel to the horizontal sides, X from the top edge.")
    out.append("* Every cut acts on the rectangular workpiece named (e.g. 'B (1673×1220)' means workpiece B made in an earlier cut).")
    out.append("* Kerf (saw blade thickness) is already subtracted from second-piece sizes and subsequent positions.")
    out.append("* Grain arrow on part: ↔ runs left-right, ↕ runs top-bottom on the sheet diagram.")
    return "\n".join(out) + "\n"
