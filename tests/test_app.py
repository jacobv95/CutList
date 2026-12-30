"""End-to-end UI tests for the Textual application using Pilot."""

from __future__ import annotations

import asyncio
import csv
import json
from pathlib import Path

import pytest
from textual.coordinate import Coordinate
from textual.widgets import Button, DataTable, Input, OptionList, Select, Static

from cutlist.app import CutListApp, FileExplorerScreen, HelpScreen
from cutlist.canvas import BG, PART_COLORS, CutDiagram
from cutlist.editable_table import EditableTable
from cutlist.models import Grain, Part, Stock
from cutlist.units import MM


async def wait_for_idle(app: CutListApp, timeout: float = 10.0) -> None:
    """Wait until any running optimization worker has delivered its solution."""
    for _ in range(int(timeout / 0.05)):
        if app.solution is not None and not app.query_one("#optimize-btn", Button).disabled:
            await asyncio.sleep(0.08)
            return
        await asyncio.sleep(0.05)
    raise AssertionError("Optimizer did not finish within timeout")


async def click_cell(pilot, table: DataTable, row: int, col: int) -> None:
    cr = table._get_cell_region(Coordinate(row, col))
    sx = table.content_region.x + cr.x - table.scroll_offset.x
    sy = table.content_region.y + cr.y - table.scroll_offset.y
    offset = (int(sx + cr.width // 2) - table.region.x, int(sy) - table.region.y)
    await pilot.click(table, offset=offset)
    await pilot.pause(0.08)


def visible_overlay(table: EditableTable) -> Input | None:
    ed = table._editor
    if ed is not None and ed.display and table._editing_coord is not None:
        return ed
    return None


@pytest.mark.asyncio
async def test_empty_start_warns_instead_of_crashing():
    app = CutListApp(use_autosave=False)
    async with app.run_test(size=(140, 44)) as pilot:
        await pilot.pause()
        assert app.solution is None
        summary = app.query_one("#summary-bar", Static).render().plain
        assert "Ready" in summary

        await pilot.press("f5")
        await pilot.pause(0.1)
        assert app.solution is None
        assert not app.query_one("#optimize-btn", Button).disabled


@pytest.mark.asyncio
async def test_mm_only_no_unit_selector_and_unit_locked_on_load(tmp_path: Path):
    app = CutListApp(use_autosave=False)
    async with app.run_test(size=(140, 44)) as pilot:
        await pilot.pause()
        assert len(app.query("#unit-select")) == 0
        assert app.settings.unit == MM
        assert "mm" in str(app.query_one("#stock-caption", Static).render())

        # Old saved project requesting inches is forced back to mm
        proj = {
            "stocks": [Stock("Ply", 1200, 800, 2).to_dict()],
            "parts": [Part("Shelf", 500, 300, 2).to_dict()],
            "settings": {"kerf": 3.0, "unit": "in"},
        }
        p = tmp_path / "old.json"
        p.write_text(json.dumps(proj), encoding="utf-8")
        app._load_project_from_path(p)
        await wait_for_idle(app)
        assert app.settings.unit == MM
        assert app.query_one("#stock-table", EditableTable).get_row_at(0)[1] == "1200"
        assert "mm" in app.query_one("#sheet-header", Static).render().plain


@pytest.mark.asyncio
async def test_stock_inline_bottom_row_promotion_and_keyboard_flow():
    app = CutListApp(use_autosave=False)
    async with app.run_test(size=(150, 46)) as pilot:
        await pilot.pause()
        st_tbl = app.query_one("#stock-table", EditableTable)
        assert app.focused is st_tbl
        assert st_tbl.row_count == 1  # just the blank row

        # First keystroke in Label immediately creates a real row + fresh blank row
        await pilot.press("O", "a", "k")
        await pilot.pause(0.1)
        assert len(app.stocks) == 1
        assert app.stocks[0].label == "Oak"
        assert st_tbl.row_count == 2
        assert st_tbl.get_row_at(1)[0] == ""  # new blank bottom row

        # Enter -> Length editor opens; typing numbers flows across via Enter
        await pilot.press("enter")
        await pilot.pause(0.05)
        assert visible_overlay(st_tbl) is not None
        assert st_tbl._editing_coord == Coordinate(0, 1)
        await pilot.press("2", "4", "4", "0")
        await pilot.press("enter")
        await pilot.pause(0.05)
        assert st_tbl._editing_coord == Coordinate(0, 2)
        await pilot.press("1", "2", "2", "0")
        await pilot.press("enter")
        await pilot.pause(0.05)
        assert st_tbl._editing_coord == Coordinate(0, 3)
        await pilot.press("2")
        await pilot.press("enter")
        await pilot.pause(0.1)

        # Price is column 4 on Lumber tables (plain number, no units), Grain is column 5.
        assert st_tbl._editing_coord == Coordinate(0, 4)
        await pilot.press("1", "2", ".", "5")
        await pilot.press("enter")
        await pilot.pause(0.05)

        assert st_tbl._editing_coord is None  # grain cell is table-focused
        assert st_tbl.cursor_coordinate == Coordinate(0, st_tbl.grain_col)
        assert st_tbl.grain_col == 5
        st = app.stocks[0]
        assert (st.length, st.width, st.quantity) == (2440.0, 1220.0, 2)
        assert st.price == 12.5

        # Set grain via 'l' shortcut on grain cell
        await pilot.press("l")
        await pilot.pause(0.05)
        assert st.grain is Grain.LENGTH

        # Enter on grain jumps to next blank row Label editor; typing 'q' never quits app
        await pilot.press("enter")
        await pilot.pause(0.05)
        assert st_tbl._editing_coord == Coordinate(1, 0)
        await pilot.press("q")
        await pilot.pause(0.05)
        assert len(app.stocks) == 2
        assert app.stocks[1].label == "q"
        # Esc cancels edit and removes the leftover empty item
        await pilot.press("escape")
        await pilot.pause(0.08)
        assert len(app.stocks) == 1
        assert app.stocks[0].label == "Oak"


@pytest.mark.asyncio
async def test_inline_edit_existing_cells_clear_delete_unlimited_and_grain_click():
    app = CutListApp(demo=True, use_autosave=False)
    async with app.run_test(size=(150, 46)) as pilot:
        await wait_for_idle(app)
        st_tbl = app.query_one("#stock-table", EditableTable)
        pt_tbl = app.query_one("#part-table", EditableTable)

        # Focus stock table, move to width cell of row 0 and overwrite by typing
        st_tbl.focus()
        st_tbl.move_cursor(row=0, column=1, animate=False)
        await pilot.pause(0.05)
        await pilot.press("3", "0", "0", "0")
        await pilot.pause(0.05)
        assert app.stocks[0].length == 3000
        await pilot.press("escape")
        await pilot.pause(0.05)
        assert app.stocks[0].length == 2440  # Esc restores original

        # Clear length cell via Delete
        await pilot.press("delete")
        await pilot.pause(0.05)
        assert app.stocks[0].length == 0.0

        # `u` toggles unlimited on stock Qty
        st_tbl.move_cursor(row=0, column=3, animate=False)
        await pilot.press("u")
        await pilot.pause(0.05)
        assert app.stocks[0].unlimited is True
        assert st_tbl.get_row_at(0)[3] == "∞"

        # Click grain cell on row 1 cycles grain NONE -> LENGTH -> WIDTH
        initial_g = app.stocks[1].grain
        await click_cell(pilot, st_tbl, 1, st_tbl.grain_col)
        assert app.stocks[1].grain != initial_g or initial_g == Grain.WIDTH
        # Second click advances further
        g1 = app.stocks[1].grain
        await click_cell(pilot, st_tbl, 1, st_tbl.grain_col)
        assert app.stocks[1].grain != g1 or g1 == Grain.WIDTH

        # Ctrl+X deletes highlighted row from parts
        before = len(app.parts)
        pt_tbl.focus()
        pt_tbl.move_cursor(row=0, column=0, animate=False)
        await pilot.pause(0.05)
        await pilot.press("ctrl+x")
        await pilot.pause(0.08)
        assert len(app.parts) == before - 1
        assert pt_tbl.row_count == len(app.parts) + 1  # +1 blank row

        # Click on part label cell twice opens prefilled editor, type new label live
        await click_cell(pilot, pt_tbl, 0, 0)
        await click_cell(pilot, pt_tbl, 0, 0)
        await pilot.pause(0.05)
        assert visible_overlay(pt_tbl) is not None
        for _ in range(30):
            await pilot.press("backspace")
        await pilot.press("S", "h", "e", "l", "f", "2")
        await pilot.pause(0.05)
        assert app.parts[0].label == "Shelf2"


@pytest.mark.asyncio
async def test_optimize_sheet_navigation_and_grain_matching():
    app = CutListApp(use_autosave=False)
    async with app.run_test(size=(150, 46)) as pilot:
        app.stocks = [Stock("Ply", 1200, 800, 4, grain=Grain.LENGTH)]
        app.parts = [
            Part("Face", 500, 300, 4, grain=Grain.WIDTH),
            Part("Free", 200, 150, 4, grain=Grain.NONE),
        ]
        app.settings.kerf = 3.0
        app.settings.unit = MM
        app._sync_settings_widgets()
        app._refresh_input_tables()

        await pilot.press("f5")
        await wait_for_idle(app)
        sol = app.solution
        assert sol is not None and sol.unplaced_count == 0

        for sp in sol.sheets:
            for pl in sp.placements:
                if pl.part_label == "Face":
                    assert pl.rotated is True
                    assert pl.w == 300 and pl.h == 500
                    assert pl.grain_symbol() == "↔"

        sh_tbl = app.query_one("#sheet-table", DataTable)
        assert sh_tbl.row_count == len(sol.sheets)
        cut_opts = app.query_one("#cut-list", OptionList).options
        cut_txt1 = "\n".join(o.prompt.plain if hasattr(o.prompt, "plain") else str(o.prompt) for o in cut_opts)
        assert "Vert @" in cut_txt1 or "Horiz @" in cut_txt1
        assert "★" in cut_txt1

        pl_tbl = app.query_one("#placed-table", DataTable)
        assert pl_tbl.row_count == len(sol.sheets[0].placements)

        st_row0 = [str(c) for c in app.query_one("#stock-table", EditableTable).get_row_at(0)]
        assert st_row0[1] == "1200" and st_row0[2] == "800"

        sh_tbl.focus()
        if sh_tbl.row_count > 1:
            await pilot.press("down")
            await pilot.pause(0.15)
            assert app.selected_sheet_pos == 1


@pytest.mark.asyncio
async def test_partially_filled_rows_error_on_optimize():
    from cutlist.models import FieldValidationError, Settings, validate_inputs
    from cutlist.optimizer import optimize

    app = CutListApp(use_autosave=False)
    async with app.run_test(size=(140, 44)) as pilot:
        await pilot.pause()
        app.stocks = [
            Stock("Good sheet", 2440, 1220, 2, grain=Grain.LENGTH),
            Stock("Half typed", 0, 0, 1),  # only a label typed so far
        ]
        app.parts = [
            Part("Side", 700, 280, 4, grain=Grain.LENGTH),
            Part("No dims yet", 0, 0, 1),
        ]
        app._refresh_input_tables()
        st_tbl = app.query_one("#stock-table", EditableTable)
        st_tbl.focus()
        await pilot.pause(0.05)
        focused_before = app.focused

        app.action_optimize()
        await pilot.pause(0.2)
        # Never silently skip: no solution is produced, errors are reported, focus stays.
        assert app.solution is None
        assert app.last_validation_errors
        assert any("Half typed" in e for e in app.last_validation_errors)
        assert any("No dims yet" in e for e in app.last_validation_errors)
        assert not app.query_one("#optimize-btn", Button).disabled
        assert app.focused is focused_before

        # optimize() / validate_inputs() assert via FieldValidationError (both ValueError and AssertionError)
        for fn in (
            lambda: optimize(app.stocks, app.parts, app.settings),
            lambda: validate_inputs(app.stocks, app.parts, app.settings),
        ):
            with pytest.raises((ValueError, AssertionError)) as exc_info:
                fn()
            assert isinstance(exc_info.value, FieldValidationError)
            assert isinstance(exc_info.value, ValueError)
            assert isinstance(exc_info.value, AssertionError)

        # Direct model-level invalid fields each raise too (never skipped).
        bad_cases = [
            ([Stock("", 1200, 800, 1)], [Part("A", 100, 100, 1)]),  # missing label
            ([Stock("S", 0, 800, 1)], [Part("A", 100, 100, 1)]),  # zero length
            ([Stock("S", 1200, 0, 1)], [Part("A", 100, 100, 1)]),  # zero width
            ([Stock("S", 1200, 800, 0)], [Part("A", 100, 100, 1)]),  # zero qty
            ([Stock("S", 1200, 800, 1, price=-1.0)], [Part("A", 100, 100, 1)]),  # negative price
            ([Stock("S", 1200, 800, 1, price=float("nan"))], [Part("A", 100, 100, 1)]),  # NaN price
            ([Stock("S", 1200, 800, 1)], [Part("", 100, 100, 1)]),  # part missing label
            ([Stock("S", 1200, 800, 1)], [Part("P", 100, 100, 0)]),  # part zero qty
            ([], [Part("A", 100, 100, 1)]),  # no lumber rows
            ([Stock("S", 1200, 800, 1)], []),  # no part rows
        ]
        for st, pt in bad_cases:
            with pytest.raises(FieldValidationError):
                optimize(st, pt, Settings(kerf=3, unit=MM))


@pytest.mark.asyncio
async def test_trim_and_nest_mode_and_unplaced_warning():
    app = CutListApp(use_autosave=False)
    async with app.run_test(size=(140, 44)) as pilot:
        app.stocks = [Stock("Small board", 1000, 300, 1, grain=Grain.LENGTH)]
        app.parts = [Part("Big piece", 900, 200, 5, grain=Grain.LENGTH)]
        app.settings.trim = 10.0
        app.settings.kerf = 4.0
        app._sync_settings_widgets()
        app._refresh_input_tables()

        app.action_optimize()
        await wait_for_idle(app)
        assert app.solution.unplaced_count > 0
        summary = app.query_one("#summary-bar", Static).render().plain
        assert "UNPLACED" in summary
        cut_txt = app.query_one("#cut-prep", Static).render().plain
        assert "Prep:" in cut_txt and "Blank" in cut_txt

        app.query_one("#mode-select", Select).value = "nest"
        await pilot.pause(0.05)
        app.action_optimize()
        await wait_for_idle(app)
        assert app.solution.cut_mode == "nest"
        cut_txt = app.query_one("#cut-prep", Static).render().plain
        assert "Nesting (CNC) mode" in cut_txt


@pytest.mark.asyncio
async def test_diagram_has_no_borders_and_neighbours_contrast():
    from cutlist.models import Settings
    from cutlist.optimizer import optimize

    # kerf = 0 so pieces touch directly: colors alone must separate them
    stocks = [Stock("Board", 1200, 600, 1, grain=Grain.LENGTH)]
    parts = [Part("A", 600, 600, 2, grain=Grain.NONE), Part("B", 600, 300, 2, grain=Grain.NONE)]
    sol = optimize(stocks, parts, Settings(kerf=0, trim=0, unit=MM, effort="fast"))
    sp = sol.sheets[0]

    app = CutListApp(use_autosave=False)
    async with app.run_test(size=(120, 40)) as pilot:
        d = app.query_one("#diagram", CutDiagram)
        app.solution = sol
        app._update_sheet_views()
        await pilot.pause(0.2)

        lines = d.render().split("\n")
        # Collect pixel colors for each placement and confirm solid fills with no dark border
        # by inspecting rendered segment background colors in placement interiors.
        assert d._pl_colors and len(d._pl_colors) == len(sp.placements)
        # Neighbouring placements that touch share no color
        ps = sp.placements
        for i, a in enumerate(ps):
            for j, b in enumerate(ps):
                if i >= j:
                    continue
                touch_x = abs((a.x + a.w) - b.x) < 1 or abs((b.x + b.w) - a.x) < 1
                over_y = min(a.y + a.h, b.y + b.h) - max(a.y, b.y) > 10
                touch_y = abs((a.y + a.h) - b.y) < 1 or abs((b.y + b.h) - a.y) < 1
                over_x = min(a.x + a.w, b.x + b.w) - max(a.x, b.x) > 10
                if (touch_x and over_y) or (touch_y and over_x):
                    assert d._pl_colors[i] != d._pl_colors[j]

        # Check strips for dark border pixels: palette has no #10131a anywhere in fills
        strips = app.screen._compositor.render_strips()
        region = d.region
        found_palette_colors = set()
        for y in range(region.y, min(region.bottom, len(strips))):
            strip = strips[y]
            # walk character cells in strip.crop or segment positions
            cx = 0
            for seg in strip:
                seg_w = seg.cell_length
                if region.x <= cx < region.right:
                    bg = seg.style.bgcolor.triplet.hex if (seg.style and seg.style.bgcolor) else None
                    if bg in PART_COLORS:
                        found_palette_colors.add(bg)
                    assert bg != "#10131a"  # old black border color is gone
                cx += seg_w
        assert len(found_palette_colors) >= 2  # different colors visible on screen


@pytest.mark.asyncio
async def test_narrow_terminal_pane_switching_and_diagram_stretch():
    app = CutListApp(demo=True, use_autosave=False)
    async with app.run_test(size=(100, 34)) as pilot:
        await wait_for_idle(app)
        # Startup optimization must not hide the input pane or steal focus.
        assert app.has_class("hide-results")
        assert not app.has_class("hide-input")
        assert app.focused is app.query_one("#stock-table", EditableTable)

        await pilot.press("f2")
        await pilot.pause(0.15)
        assert app.has_class("hide-input")
        assert not app.has_class("hide-results")
        assert app.query_one("#results-panel").region.width >= 98

        await pilot.press("f2")
        await pilot.pause(0.15)
        assert app.has_class("hide-results")
        assert not app.has_class("hide-input")

        # Optimizing from settings on a narrow screen keeps focus and input view.
        kerf = app.query_one("#kerf-input", Input)
        kerf.focus()
        await pilot.pause(0.05)
        kerf.value = "4"
        await pilot.press("enter")
        await wait_for_idle(app)
        assert app.focused is kerf
        assert app.has_class("hide-results")
        assert not app.has_class("hide-input")

        d = app.query_one("#diagram", CutDiagram)
        before = d.stretch
        d.toggle_stretch()
        assert d.stretch != before


@pytest.mark.asyncio
async def test_help_modal_save_load_and_export(tmp_path: Path):
    app = CutListApp(demo=True, use_autosave=False)
    async with app.run_test(size=(140, 44)) as pilot:
        await wait_for_idle(app)

        await pilot.press("f1")
        await pilot.pause(0.1)
        assert isinstance(app.screen, HelpScreen)
        await pilot.press("escape")
        await pilot.pause(0.1)
        assert not isinstance(app.screen, HelpScreen)

        proj_path = tmp_path / "proj.json"
        await pilot.press("ctrl+s")
        await pilot.pause(0.2)
        assert isinstance(app.screen, FileExplorerScreen)
        # First save defaults to cutlist-project.json in cwd.
        assert app.screen.query_one("#file-name-input", Input).value == "cutlist-project.json"
        inp = app.screen.query_one("#file-name-input", Input)
        inp.value = str(proj_path)
        inp.focus()
        await pilot.press("enter")
        await pilot.pause(0.3)
        assert proj_path.exists()
        assert app.project_path == proj_path.resolve()
        assert str(proj_path) in app.query_one("#open-file-bar", Static).render().plain
        data = json.loads(proj_path.read_text(encoding="utf-8"))
        assert len(data["stocks"]) == 2 and len(data["parts"]) == 8
        assert data["settings"]["unit"] == "mm"

        app.stocks.clear()
        app.parts.clear()
        await pilot.press("ctrl+o")
        await pilot.pause(0.2)
        assert isinstance(app.screen, FileExplorerScreen)
        # Save path has become the Load default (open file's dir + name).
        assert app.screen.current_dir == tmp_path.resolve()
        assert app.screen.query_one("#file-name-input", Input).value == "proj.json"
        inp = app.screen.query_one("#file-name-input", Input)
        inp.value = str(proj_path)
        inp.focus()
        await pilot.press("enter")
        await pilot.pause(0.2)
        await wait_for_idle(app)
        assert len(app.stocks) == 2 and len(app.parts) == 8
        assert app.query_one("#stock-table", EditableTable).row_count == 3
        assert app.project_path == proj_path.resolve()

        # After loading, Save again defaults to that same loaded file (overwrite).
        await pilot.press("ctrl+s")
        await pilot.pause(0.2)
        assert isinstance(app.screen, FileExplorerScreen)
        assert app.screen.current_dir == tmp_path.resolve()
        assert app.screen.query_one("#file-name-input", Input).value == "proj.json"
        await pilot.press("escape")
        await pilot.pause(0.1)

        txt_path = tmp_path / "plan.txt"
        await pilot.press("ctrl+e")
        await pilot.pause(0.2)
        assert isinstance(app.screen, FileExplorerScreen)
        assert app.screen.query_one("#file-name-input", Input).value == "proj.txt"
        inp = app.screen.query_one("#file-name-input", Input)
        inp.value = str(txt_path)
        inp.focus()
        await pilot.press("enter")
        await pilot.pause(0.2)
        txt = txt_path.read_text(encoding="utf-8")
        assert "CUT LIST OPTIMIZATION REPORT" in txt
        assert "CUT SEQUENCE" in txt
        assert "mm" in txt
        assert "Birch ply 18mm" in txt

        csv_path = tmp_path / "plan.csv"
        app._export_cb(str(csv_path))
        await pilot.pause(0.1)
        rows = list(csv.reader(csv_path.open(encoding="utf-8")))
        assert rows[0][0] == "sheet_index"
        assert len(rows) - 1 == app.solution.placed_count


def test_parse_mm_strict_and_formats():
    from cutlist.editable_table import parse_mm

    assert parse_mm("") == 0.0
    assert parse_mm(" 2440 ") == 2440.0
    assert parse_mm("2440mm") == 2440.0
    assert parse_mm("1,220") == 1220.0  # thousands separator
    assert parse_mm("3,5") == 3.5  # decimal comma
    assert parse_mm("3.5") == 3.5
    for bad in ("24in", '12"', "6'2\"", "60cm", "abc", "1/2", "-50"):
        with pytest.raises(ValueError):
            parse_mm(bad)


@pytest.mark.asyncio
async def test_clearing_all_fields_removes_row_so_only_bottom_is_blank():
    app = CutListApp(demo=True, use_autosave=False)
    async with app.run_test(size=(150, 46)) as pilot:
        await wait_for_idle(app)
        st_tbl = app.query_one("#stock-table", EditableTable)
        st_tbl.focus()
        first_uid = app.stocks[0].uid
        for col in (0, 1, 2):
            st_tbl.move_cursor(row=0, column=col, animate=False)
            await pilot.pause(0.03)
            await pilot.press("delete")
            await pilot.pause(0.05)
        assert all(s.uid != first_uid for s in app.stocks)
        # Every non-bottom row has content
        for r in range(st_tbl.row_count - 1):
            row_vals = [str(v) for v in st_tbl.get_row_at(r)]
            assert any(v for v in row_vals[:4])
        # Last row is blank draft
        last_vals = [str(v) for v in st_tbl.get_row_at(st_tbl.row_count - 1)]
        assert last_vals[:4] == ["", "", "", ""]


@pytest.mark.asyncio
async def test_paste_tsv_block_into_tables():
    from textual import events

    app = CutListApp(use_autosave=False)
    async with app.run_test(size=(150, 46)) as pilot:
        await pilot.pause()
        st_tbl = app.query_one("#stock-table", EditableTable)
        st_tbl.focus()
        st_tbl.move_cursor(row=0, column=0, animate=False)
        await pilot.pause(0.05)
        # Pasting into table (without bracketed-paste CSI, simulate via post_message)
        st_tbl.post_message(events.Paste("Ply\t2440\t1220\t2\t25.5\tl\nPine\t2400\t300\t6\t10\tl\n"))
        await pilot.pause(0.2)
        assert len(app.stocks) == 2
        assert app.stocks[0].label == "Ply" and app.stocks[0].length == 2440 and app.stocks[0].quantity == 2
        assert app.stocks[0].price == 25.5 and app.stocks[1].price == 10.0
        assert app.stocks[0].grain is Grain.LENGTH
        assert app.stocks[1].label == "Pine" and app.stocks[1].width == 300
        assert st_tbl.row_count == 3  # 2 items + blank bottom row

        # Single value paste opens editor on current cell
        st_tbl.move_cursor(row=0, column=1, animate=False)
        await pilot.pause(0.05)
        st_tbl.post_message(events.Paste("1800"))
        await pilot.pause(0.15)
        assert app.stocks[0].length == 1800


@pytest.mark.parametrize("kerf", [0.0, 1.0, 3.0])
def test_kerfs_rendered_uniformly_and_never_swallowed(kerf: float):
    from cutlist.app import make_demo
    from cutlist.canvas import KERF_COLOR
    from cutlist.models import Settings
    from cutlist.optimizer import optimize

    stocks, parts, base_settings = make_demo()
    settings = Settings(kerf=kerf, trim=0.0, unit=MM, effort="fast")
    sol = optimize(stocks, parts, settings)
    assert sol.sheets

    d = CutDiagram()
    for sp in sol.sheets:
        for sw_px, sh_px in [(120, 60), (58, 42), (200, 100)]:
            sx = sw_px / sp.stock.length
            sy = sh_px / sp.stock.width
            d.set_sheet(sp, MM)
            pbuf, part_rects, _ = d._rasterize_pixels(sp.stock.length, sp.stock.width, sw_px, sh_px, sx, sy)
            expected_k_px = 1 if kerf > 0 else 0

            # All part pixel rects non-overlapping
            items = sorted(part_rects.items())
            for i, (ia, (ax0, ay0, ax1, ay1)) in enumerate(items):
                assert ax1 > ax0 and ay1 > ay0
                for ib, (bx0, by0, bx1, by1) in items[i + 1 :]:
                    ovx = min(ax1, bx1) - max(ax0, bx0)
                    ovy = min(ay1, by1) - max(ay0, by0)
                    assert not (ovx > 0 and ovy > 0), f"pixel overlap between {ia} and {ib}"

            # Every pair physically separated by exactly kerf gets exactly expected_k_px kerf channel
            ps = sp.placements
            checked = 0
            for i, a in enumerate(ps):
                for j, b in enumerate(ps):
                    if i == j:
                        continue
                    ra = part_rects[i]
                    rb = part_rects[j]
                    gx = b.x - (a.x + a.w)
                    ovy = min(a.y + a.h, b.y + b.h) - max(a.y, b.y)
                    if abs(gx - kerf) < 1e-6 and ovy > 1.0:
                        sep = rb[0] - ra[2]
                        assert sep == expected_k_px, (
                            f"kerf={kerf}: V joint {a.part_label}->{b.part_label} got pixel sep {sep}"
                        )
                        # Pixels strictly between them (if 1px) are pure black kerf
                        if sep == 1:
                            col_px = ra[2]
                            for yy in range(max(ra[1], rb[1]), min(ra[3], rb[3])):
                                assert pbuf[yy][col_px] == KERF_COLOR
                        checked += 1
                    gy = b.y - (a.y + a.h)
                    ovx = min(a.x + a.w, b.x + b.w) - max(a.x, b.x)
                    if abs(gy - kerf) < 1e-6 and ovx > 1.0:
                        sep = rb[1] - ra[3]
                        assert sep == expected_k_px, (
                            f"kerf={kerf}: H joint {a.part_label}->{b.part_label} got pixel sep {sep}"
                        )
                        checked += 1
            assert checked > 0


@pytest.mark.asyncio
async def test_tab_never_stuck_on_blank_rows():
    app = CutListApp(use_autosave=False)
    async with app.run_test(size=(150, 46)) as pilot:
        await pilot.pause()
        st_tbl = app.query_one("#stock-table", EditableTable)
        pt_tbl = app.query_one("#part-table", EditableTable)
        assert app.focused is st_tbl

        # Tab on stock blank row leaves stock-table -> part-table
        await pilot.press("tab")
        await pilot.pause(0.05)
        assert app.focused is pt_tbl

        # Tab on part blank row leaves part-table -> some other widget (never part-table)
        await pilot.press("tab")
        await pilot.pause(0.05)
        assert app.focused is not pt_tbl
        assert app.focused is not st_tbl

        # Fill a stock row via keyboard, Tab steps across real row cells
        st_tbl.focus()
        st_tbl.move_cursor(row=0, column=0, animate=False)
        await pilot.pause(0.05)
        await pilot.press("O", "a", "k")
        await pilot.press("tab")
        await pilot.pause(0.05)
        assert len(app.stocks) == 1
        assert app.stocks[0].label == "Oak"
        assert st_tbl._editing_coord is not None and st_tbl._editing_coord.column == 1
        await pilot.press("2", "4", "4", "0")
        await pilot.press("tab")
        await pilot.pause(0.05)
        assert st_tbl._editing_coord is not None and st_tbl._editing_coord.column == 2
        await pilot.press("escape")
        await pilot.pause(0.05)
        assert app.focused is st_tbl

        # Move to blank row and Tab out of the table again
        st_tbl.move_cursor(row=len(app.stocks), column=0, animate=False)
        await pilot.pause(0.05)
        await pilot.press("tab")
        await pilot.pause(0.05)
        assert app.focused is not st_tbl

        # Shift+Tab from blank row also moves focus out, not trapped
        st_tbl.focus()
        st_tbl.move_cursor(row=len(app.stocks), column=0, animate=False)
        await pilot.pause(0.05)
        await pilot.press("shift+tab")
        await pilot.pause(0.05)
        assert app.focused is not st_tbl


@pytest.mark.asyncio
async def test_autosave_roundtrip(monkeypatch, tmp_path: Path):
    import cutlist.app as app_mod

    auto_dir = tmp_path / "autosaves"
    auto_dir.mkdir()
    monkeypatch.setattr(app_mod, "AUTOSAVE_DIR", auto_dir)

    file_a = tmp_path / "alpha.json"
    file_b = tmp_path / "beta.json"
    base = {
        "version": 1,
        "stocks": [{"label": "BaseStock", "length": 900, "width": 450, "qty": 2, "price": 10, "grain": "length"}],
        "parts": [{"label": "BasePart", "length": 300, "width": 200, "qty": 1, "grain": "none"}],
        "settings": {"unit": "mm", "kerf": 3, "trim": 0, "cut_mode": "guillotine",
                     "optimize_for": "waste", "effort": "balanced"},
    }
    file_a.write_text(json.dumps(base), encoding="utf-8")
    file_b.write_text(json.dumps(base), encoding="utf-8")
    hash_a = app_mod.autosave_path_for(file_a)
    hash_b = app_mod.autosave_path_for(file_b)
    assert hash_a.parent == auto_dir and hash_a.name.endswith(".json")
    assert hash_a != hash_b

    # Default startup is blank and writes no autosave without an open file.
    blank = CutListApp(use_autosave=True)
    async with blank.run_test(size=(120, 40)) as pilot:
        await pilot.pause(0.15)
        assert not blank.stocks and not blank.parts
        blank.stocks = [Stock("Temp", 900, 450, 1)]
        blank._mark_dirty()
        assert list(auto_dir.iterdir()) == []

    # Open file A, change it -> only A's hash-named autosave is written.
    app1 = CutListApp(initial_project=str(file_a), use_autosave=True)
    async with app1.run_test(size=(120, 40)) as pilot:
        await wait_for_idle(app1)
        app1.stocks = [Stock("AlphaEdited", 900, 450, 2, grain=Grain.WIDTH)]
        app1.parts = [Part("AlphaPart", 300, 200, 5, grain=Grain.LENGTH)]
        app1._mark_dirty()
        assert hash_a.exists()
        assert not hash_b.exists()
        data = json.loads(hash_a.read_text(encoding="utf-8"))
        assert data["stocks"][0]["label"] == "AlphaEdited"

    # Open file B -> clean (no autosave for B), no cross-contamination from A.
    app_b = CutListApp(initial_project=str(file_b), use_autosave=True)
    async with app_b.run_test(size=(120, 40)) as pilot:
        await wait_for_idle(app_b)
        assert app_b.stocks[0].label == "BaseStock"
        assert "unsaved changes" not in app_b.query_one("#open-file-bar", Static).render().plain

    # Reopen file A -> its per-file autosave is restored with dirty marker.
    app2 = CutListApp(initial_project=str(file_a), use_autosave=True)
    async with app2.run_test(size=(120, 40)) as pilot:
        await wait_for_idle(app2)
        assert len(app2.stocks) == 1 and app2.stocks[0].label == "AlphaEdited"
        assert app2.stocks[0].grain is Grain.WIDTH
        assert len(app2.parts) == 1 and app2.parts[0].grain is Grain.LENGTH
        assert "unsaved changes" in app2.query_one("#open-file-bar", Static).render().plain
        assert app2.solution is not None and app2.solution.unplaced_count == 0

        # Saving clears A's autosave so a later open loads the saved file cleanly.
        app2._save_project_cb(str(file_a))
        await pilot.pause(0.1)
        assert not hash_a.exists()
        assert "unsaved changes" not in app2.query_one("#open-file-bar", Static).render().plain

    # --no-autosave prevents writing even for an open file.
    app3 = CutListApp(initial_project=str(file_a), use_autosave=False)
    async with app3.run_test(size=(120, 40)) as pilot:
        await wait_for_idle(app3)
        app3.stocks = [Stock("NoAuto", 900, 450, 1)]
        app3._mark_dirty()
        assert not hash_a.exists()


@pytest.mark.parametrize("mode", ["guillotine", "nest"])
@pytest.mark.parametrize("trim_mm", [5.0, 25.0, 120.0])
def test_trim_band_rendered_and_parts_inside_usable_area(mode: str, trim_mm: float):
    from cutlist.app import make_demo
    from cutlist.canvas import KERF_COLOR, TRIM_COLOR
    from cutlist.models import Settings
    from cutlist.optimizer import optimize

    assert KERF_COLOR == "#000000" and TRIM_COLOR == "#000000"

    stocks, parts, _ = make_demo()
    settings = Settings(kerf=3.0, trim=trim_mm, unit=MM, cut_mode=mode, optimize_for="waste", effort="fast")
    sol = optimize(stocks, parts, settings)
    assert sol.sheets

    d = CutDiagram()
    for sp in sol.sheets[:2]:
        for sw_px, sh_px in [(140, 70), (64, 32), (90, 90)]:
            sx = sw_px / sp.stock.length
            sy = sh_px / sp.stock.width
            d.set_sheet(sp, MM, kerf=3.0, trim=trim_mm)
            tx0, ty0, tx1, ty1 = d._usable_pixel_bounds(sp.stock.length, sp.stock.width, sw_px, sh_px, sx, sy)
            # Positive trim must occupy at least 1 visible pixel on every edge
            assert tx0 >= 1 and ty0 >= 1 and tx1 <= sw_px - 1 and ty1 <= sh_px - 1

            pbuf, part_rects, _ = d._rasterize_pixels(sp.stock.length, sp.stock.width, sw_px, sh_px, sx, sy)
            # Every pixel outside usable rect is pure black trim (same color as kerfs)
            for py in range(sh_px):
                for px in range(sw_px):
                    if not (tx0 <= px < tx1 and ty0 <= py < ty1):
                        assert pbuf[py][px] == KERF_COLOR, (
                            f"non-black pixel in trim band at ({px},{py}): {pbuf[py][px]}"
                        )
            # Every part pixel rect lies strictly inside usable area
            for idx, (x0, y0, x1, y1) in part_rects.items():
                assert x0 >= tx0 and y0 >= ty0 and x1 <= tx1 and y1 <= ty1
                assert pbuf[y0][x0] != KERF_COLOR


@pytest.mark.asyncio
async def test_settings_pane_and_focus_hotkeys():
    from textual.geometry import Region

    app = CutListApp(demo=True, use_autosave=False)
    async with app.run_test(size=(150, 46)) as pilot:
        await wait_for_idle(app)
        sp = app.query_one("#settings-pane")
        assert sp.display and sp.visible
        assert len(app.query("#settings-bar")) == 0
        assert len(app.query("#mm-note")) == 0  # "mm only" label removed
        assert len(app.query("#sheet-legend")) == 0  # bottom diagram legend removed

        # Only Alt+ hotkeys exist for pane focus (no F6-F9 bindings at all).
        bound_keys = {b.key for b in app.BINDINGS}
        assert bound_keys.isdisjoint({"f6", "f7", "f8", "f9"})

        # Bright, non-truncating border titles with the Alt hotkey.
        # The outer Diagram pane frame includes the sheets list, canvas, tabs and lists below.
        pane = app.query_one("#diagram-pane")
        diag = app.query_one("#diagram", CutDiagram)
        assert "Diagram" in pane.border_title and "Alt+3" in pane.border_title
        assert "F8" not in pane.border_title and "click" not in pane.border_title.lower()
        assert pane.styles.border_title_color.a > 0
        assert pane in app.query_one("#sheet-table").ancestors
        assert pane in diag.ancestors
        assert pane in app.query_one("#detail-tabs").ancestors
        assert pane in app.query_one("#cut-list").ancestors
        assert pane in app.query_one("#placed-table").ancestors
        # Diagram canvas itself can never take focus.
        assert not diag.can_focus and not diag.focusable
        assert "Settings" in sp.border_title and "Alt+4" in sp.border_title and "F9" not in sp.border_title

        # Dropdowns have breathing room: blank rows above/below and clear of other controls.
        selects = list(sp.query(Select))
        assert len(selects) == 3
        controls = list(sp.query(Input)) + selects + list(sp.query(Button))
        for s in selects:
            r = s.region
            padded = Region(r.x, r.y - 1, r.width, r.height + 2)
            assert r.y - 1 >= sp.region.y + 1
            assert r.bottom < sp.region.bottom - 1
            for other in controls:
                if other is not s:
                    assert not padded.overlaps(other.region), f"{s.id} has no vertical margin from {other.id}"

        for wid in ("#kerf-input", "#trim-input", "#mode-select", "#opt-select", "#effort-select", "#optimize-btn"):
            assert sp in app.query_one(wid).ancestors

        st_tbl = app.query_one("#stock-table", EditableTable)
        pt_tbl = app.query_one("#part-table", EditableTable)
        kerf_in = app.query_one("#kerf-input", Input)

        # Alt+1 -> lumber first cell
        await pilot.press("alt+1")
        await pilot.pause(0.05)
        assert app.focused is st_tbl
        assert (st_tbl.cursor_row, st_tbl.cursor_column) == (0, 0)

        # Alt+2 -> parts first cell
        await pilot.press("alt+2")
        await pilot.pause(0.05)
        assert app.focused is pt_tbl
        assert (pt_tbl.cursor_row, pt_tbl.cursor_column) == (0, 0)

        # Alt+3 -> Diagram pane (sheets list), never the canvas
        await pilot.press("alt+3")
        await pilot.pause(0.05)
        assert app.focused is app.query_one("#sheet-table", DataTable)
        assert app.focused is not diag

        # Alt+4 -> settings first field (kerf), text selected for quick replacement
        await pilot.press("alt+4")
        await pilot.pause(0.05)
        assert app.focused is kerf_in
        assert kerf_in.selection.start == 0 and kerf_in.selection.end == len(kerf_in.value)

        # F6..F9 do nothing anymore
        await pilot.press("f7")
        await pilot.pause(0.05)
        assert app.focused is kerf_in

        # Hotkeys work even while a cell editor Input is focused, and don't type digits into it
        st_tbl.focus()
        st_tbl.move_cursor(row=0, column=0, animate=False)
        await pilot.press("O", "a", "k")
        await pilot.pause(0.05)
        assert st_tbl._editing_coord is not None

        await pilot.press("alt+2")
        await pilot.pause(0.05)
        assert app.focused is pt_tbl
        # "Oak" edit finished cleanly without stray characters
        assert any(s.label == "Oak" for s in app.stocks)

        # Legacy ESC+digit key names (\x1b1 -> inverted_exclamation_mark, etc.) work too
        # and never insert ¡ / ™ / £ / ¢ / ∞ into focused inputs.
        kerf_in.focus()
        kerf_before = kerf_in.value
        await pilot.pause(0.05)
        for legacy_key, target in [
            ("inverted_exclamation_mark", st_tbl),
            ("trade_mark_sign", pt_tbl),
            ("pound_sign", app.query_one("#sheet-table", DataTable)),
            ("cent_sign", kerf_in),
        ]:
            await pilot.press(legacy_key)
            await pilot.pause(0.05)
            assert app.focused is target, f"{legacy_key} did not focus {target.id}"
            assert kerf_in.value == kerf_before

        # Alt+5 (and legacy infinity alias) toggles aspect/stretch without changing focus.
        await pilot.press("alt+4")
        await pilot.pause(0.05)
        s0 = diag.stretch
        await pilot.press("alt+5")
        await pilot.pause(0.05)
        assert diag.stretch != s0
        assert app.focused is kerf_in
        await pilot.press("infinity")
        await pilot.pause(0.05)
        assert diag.stretch == s0

        # Clicking the diagram must NOT toggle aspect/stretch anymore.
        await pilot.click(diag)
        await pilot.pause(0.05)
        assert diag.stretch == s0

        # Hotkeys unhide panes hidden by pane switching
        app._pane_state = "results"
        app._apply_pane_state()
        assert app.has_class("hide-input")
        await pilot.press("alt+1")
        await pilot.pause(0.1)
        assert not app.has_class("hide-input")
        assert app.focused is st_tbl

        app._pane_state = "input"
        app._apply_pane_state()
        assert app.has_class("hide-results")
        await pilot.press("alt+3")
        await pilot.pause(0.1)
        assert not app.has_class("hide-results")
        assert app.focused is app.query_one("#sheet-table", DataTable)
        await pilot.press("alt+5")
        await pilot.pause(0.05)
        assert diag.stretch != s0


@pytest.mark.asyncio
async def test_partial_rulers_and_aspect_ratio_origin_alignment():
    from cutlist.canvas import LUMBER_BG, RULER_BG

    app = CutListApp(demo=True, use_autosave=False)
    async with app.run_test(size=(150, 46)) as pilot:
        await pilot.pause()
        await wait_for_idle(app)
        app.settings.trim = 20.0
        app.settings.kerf = 3.0
        app.query_one("#trim-input", Input).value = "20"
        app.query_one("#kerf-input", Input).value = "3"
        app.action_optimize()
        await pilot.pause(0.2)
        await wait_for_idle(app)

        diag = app.query_one("#diagram", CutDiagram)
        txt = diag._lines_to_text()
        plain_lines = txt.plain.split("\n")
        # Row 0 holds top length labels and X origin "0"; row 1 is the top axis line.
        top_row = plain_lines[0]
        assert "0" in top_row and "1220" in top_row and "2440" in top_row
        assert "┌" in plain_lines[1] and "┐" in plain_lines[1] and "┬" in plain_lines[1]
        # Left ruler contains partial widths (305, 915 for 1220mm stock)
        left_labels = [ln[:6].strip() for ln in plain_lines[2:]]
        assert "305" in left_labels and "915" in left_labels, left_labels

        # Pure origin alignment: axis frame touches the sheet with zero offset.
        w, h = diag.size.width, diag.size.height
        grid = diag._build_grid(w, h)
        left_pad, top_pad = 8, 2
        assert grid[top_pad - 1][left_pad - 1][0] == "┌"
        axis_bottom = next(r for r in range(top_pad, h) if grid[r][left_pad - 1][0] == "└")
        # Left spine touches sheet's first column on every sheet row; ticks are ┤.
        for r in range(top_pad, axis_bottom):
            ch = grid[r][left_pad - 1][0]
            assert ch in ("│", "┤"), f"row {r}: expected spine next to sheet, got {ch!r}"

        # Exact sheet placement: even pixel height -> every character row full.
        from cutlist.optimizer import optimize
        from cutlist.models import Settings
        st = [Stock("Big", 3000, 1500, 1)]
        pt = [Part("Tiny", 100, 100, 1)]
        s = Settings(kerf=0, trim=0, unit=MM, effort="fast")
        sol = optimize(st, pt, s)
        assert sol.sheets[0].utilization < 0.01
        d = CutDiagram()
        d.set_sheet(sol.sheets[0], MM)
        px_w, px_h = 80 - 8 - 3, (30 - 2 - 2) * 2
        spw, sph, sx, sy = d._sheet_pixel_size(px_w, px_h, 3000, 1500)
        assert spw == px_w and sph % 2 == 0
        assert abs(spw / sph - 2.0) < 0.12  # 2:1 true aspect, letterboxed not stretched
        sheet_rows = sph // 2
        grid = d._build_grid(80, 30)

        # Origin corner ┌ at (top_pad-1, left_pad-1), sheet starts immediately inside it.
        assert grid[top_pad - 1][left_pad - 1][0] == "┌"
        assert grid[top_pad - 1][left_pad][0] == "─"
        assert grid[top_pad][left_pad - 1][0] == "│"
        # Bottom axis sits immediately below the last full sheet row.
        bottom_axis_row = top_pad + sheet_rows
        assert grid[bottom_axis_row][left_pad - 1][0] == "└"
        assert grid[bottom_axis_row][left_pad][0] == "─"
        # Every cell inside the sheet interior has non-ruler background (no gaps/shift).
        for r in range(top_pad, bottom_axis_row):
            for c in range(left_pad, left_pad + spw):
                assert grid[r][c][2] != RULER_BG, f"gap in sheet at ({r},{c})"
        # Offcut background uses the lumber color.
        assert grid[top_pad + 1][left_pad + spw // 2][2] == LUMBER_BG

        # Tick positions match exact fractional positions along the sheet.
        top_ticks = [c for c in range(left_pad, left_pad + spw) if grid[top_pad - 1][c][0] == "┬"]
        expected_x = [int(left_pad + frac * spw) for frac in (0.25, 0.5, 0.75)]
        assert top_ticks == expected_x, (top_ticks, expected_x)
        left_ticks = [r for r in range(top_pad, bottom_axis_row) if grid[r][left_pad - 1][0] == "┤"]
        expected_y = sorted({min(top_pad + sheet_rows - 1, max(top_pad, int(top_pad + frac * sheet_rows))) for frac in (0.25, 0.5, 0.75)})
        assert left_ticks == expected_y, (left_ticks, expected_y)


@pytest.mark.asyncio
async def test_offcuts_use_lumber_color_in_guillotine_and_nest():
    from cutlist.canvas import LUMBER_BG, OFFCUT_FG, PART_COLORS

    for mode in ("guillotine", "nest"):
        app = CutListApp(use_autosave=False)
        async with app.run_test(size=(150, 46)) as pilot:
            await pilot.pause()
            app.stocks = [Stock("Ply", 2440, 1220, 1)]
            app.parts = [Part("Box", 600, 400, 2)]
            app.settings.cut_mode = mode
            app.settings.kerf = 3.0
            app.settings.trim = 10.0
            app._sync_settings_widgets()
            app.action_optimize()
            await wait_for_idle(app)

            d = app.query_one("#diagram", CutDiagram)
            w, h = d.size.width, d.size.height
            grid = d._build_grid(w, h)
            flat_bg = {grid[r][c][2] for r in range(h) for c in range(w)}
            assert LUMBER_BG in flat_bg, f"{mode}: no lumber-colored offcut background"

            # Offcut dimension labels (if any) sit on lumber background with readable fg.
            offcut_chars = [
                grid[r][c] for r in range(h) for c in range(w)
                if grid[r][c][2] == LUMBER_BG and grid[r][c][0].isdigit()
            ]
            assert offcut_chars, f"{mode}: expected offcut size label on lumber background"
            assert all(fg == OFFCUT_FG for (_, fg, _) in offcut_chars)


@pytest.mark.asyncio
async def test_ctrl_z_undo_and_redo_everywhere():
    app = CutListApp(demo=True, use_autosave=False)
    async with app.run_test(size=(150, 46)) as pilot:
        await wait_for_idle(app)
        st_tbl = app.query_one("#stock-table", EditableTable)
        pt_tbl = app.query_one("#part-table", EditableTable)
        kerf_in = app.query_one("#kerf-input", Input)

        # 1. Single cell edit on an existing stock (multi-keystroke coalesced into one undo).
        st_tbl.focus()
        st_tbl.move_cursor(row=0, column=1, animate=False)
        orig_len = app.stocks[0].length
        await pilot.press("3", "0", "0", "0")
        await pilot.pause(0.05)
        assert app.stocks[0].length == 3000.0
        await pilot.press("ctrl+z")
        await pilot.pause(0.05)
        assert app.stocks[0].length == orig_len
        assert app.is_running  # Ctrl+Z must never suspend or quit

        # Redo restores the edit.
        await pilot.press("ctrl+y")
        await pilot.pause(0.05)
        assert app.stocks[0].length == 3000.0
        await pilot.press("ctrl+z")
        await pilot.pause(0.05)
        assert app.stocks[0].length == orig_len

        # 2. Typing a new row into the blank bottom row undoes in one Ctrl+Z.
        n_parts = len(app.parts)
        pt_tbl.focus()
        pt_tbl.move_cursor(row=n_parts, column=0, animate=False)
        await pilot.press("N", "e", "w")
        await pilot.pause(0.05)
        assert len(app.parts) == n_parts + 1 and app.parts[-1].label == "New"
        await pilot.press("ctrl+z")
        await pilot.pause(0.05)
        assert len(app.parts) == n_parts
        assert pt_tbl.row_count == n_parts + 1  # +1 trailing blank row

        # 3. Ctrl+X row deletion undone by Ctrl+Z.
        deleted_label = app.parts[0].label
        pt_tbl.focus()
        pt_tbl.move_cursor(row=0, column=0, animate=False)
        await pilot.press("ctrl+x")
        await pilot.pause(0.05)
        assert len(app.parts) == n_parts - 1
        await pilot.press("ctrl+z")
        await pilot.pause(0.05)
        assert len(app.parts) == n_parts
        assert app.parts[0].label == deleted_label

        # 4. Kerf Input edit undone by Ctrl+Z without typing anything into the field.
        await pilot.press("alt+4")
        await pilot.pause(0.05)
        assert app.focused is kerf_in
        orig_kerf = app.settings.kerf
        await pilot.press("9")
        await pilot.pause(0.05)
        assert kerf_in.value != format_kerf_expected(orig_kerf)
        await pilot.press("ctrl+z")
        await pilot.pause(0.05)
        assert kerf_in.value == format_kerf_expected(orig_kerf)
        assert app.settings.kerf == orig_kerf

        # 5. Dropdown change undone by Ctrl+Z.
        mode_sel = app.query_one("#mode-select", Select)
        orig_mode = app.settings.cut_mode
        mode_sel.focus()
        mode_sel.value = "nest"
        await pilot.pause(0.05)
        assert app.settings.cut_mode == "nest"
        await pilot.press("ctrl+z")
        await pilot.pause(0.05)
        assert app.settings.cut_mode == orig_mode
        assert mode_sel.value == orig_mode


def format_kerf_expected(val: float) -> str:
    from cutlist.units import format_length
    return format_length(val, MM)


def _red_pixels_in_grid(grid: list) -> list[tuple[int, int]]:
    """Return (py, px) sheet-pixel coordinates of all bright red (#ff0000) half-pixels."""
    from cutlist.canvas import CUT_LINE_COLOR

    red: list[tuple[int, int]] = []
    left_pad, top_pad = 8, 2
    for gr in range(top_pad, len(grid)):
        for gc in range(left_pad, len(grid[gr])):
            ch, fg, bg = grid[gr][gc]
            if ch == "▀":
                if fg == CUT_LINE_COLOR:
                    red.append(((gr - top_pad) * 2, gc - left_pad))
                if bg == CUT_LINE_COLOR:
                    red.append(((gr - top_pad) * 2 + 1, gc - left_pad))
            elif ch == " " and bg == CUT_LINE_COLOR:
                red.append(((gr - top_pad) * 2, gc - left_pad))
                red.append(((gr - top_pad) * 2 + 1, gc - left_pad))
    return red


@pytest.mark.asyncio
async def test_cut_sequence_red_line_navigation():
    from cutlist.canvas import CUT_LINE_COLOR

    assert CUT_LINE_COLOR == "#ff0000"
    app = CutListApp(demo=True, use_autosave=False)
    async with app.run_test(size=(150, 46)) as pilot:
        await wait_for_idle(app)
        diag = app.query_one("#diagram", CutDiagram)
        cut_list = app.query_one("#cut-list", OptionList)
        sp = app.solution.sheets[0]
        assert len(sp.cuts) >= 2
        assert cut_list.option_count == len(sp.cuts)
        assert diag.highlighted_cut is None
        assert _red_pixels_in_grid(diag._build_grid(diag.size.width, diag.size.height)) == []

        # Focus the Cut Sequence list and step down with the keyboard.
        cut_list.focus()
        await pilot.pause(0.05)
        await pilot.press("down")
        await pilot.pause(0.1)
        assert cut_list.highlighted == 0
        assert app._selected_cut_index == 0
        assert diag.highlighted_cut is sp.cuts[0]

        await pilot.press("down")
        await pilot.pause(0.1)
        assert cut_list.highlighted == 1
        assert app._selected_cut_index == 1
        assert diag.highlighted_cut is sp.cuts[1]

        # Check exact red line position on the diagram for several steps (V and H).
        seen_dirs = set()
        for idx in range(min(len(sp.cuts), 8)):
            cut_list.highlighted = idx
            await pilot.pause(0.05)
            step = sp.cuts[idx]
            seen_dirs.add(step.direction)
            assert diag.highlighted_cut is step
            grid = diag._build_grid(diag.size.width, diag.size.height)
            red = _red_pixels_in_grid(grid)
            assert len(red) > 0, f"no red pixels drawn for step {idx}"
            # Derive scale from _sheet_pixel_size like render does (px per mm).
            avail_cw = max(4, diag.size.width - 8 - 3)
            avail_ch = max(1, diag.size.height - 2 - 2)
            spw, sph, scale_x, scale_y = diag._sheet_pixel_size(avail_cw, avail_ch * 2, sp.stock.length, sp.stock.width)
            tol_x = sp.stock.length / spw * 2 + max(0.0, step.kerf)
            tol_y = sp.stock.width / sph * 2 + max(0.0, step.kerf)
            if step.direction == "V":
                cols = {px for _, px in red}
                assert len(cols) == 1, f"vertical cut line spans multiple columns: {cols}"
                col = next(iter(cols))
                line_mm = (col + 0.5) / scale_x
                expected_mm = step.workpiece_x + step.offset + step.kerf / 2.0
                assert abs(line_mm - expected_mm) <= tol_x, f"{line_mm} vs {expected_mm}"
                ys_mm = [(py + 0.5) / scale_y for py, _ in red]
                assert abs(min(ys_mm) - step.workpiece_y) <= tol_y
                assert abs(max(ys_mm) - (step.workpiece_y + step.workpiece_h)) <= tol_y
                assert abs((max(ys_mm) - min(ys_mm)) - step.workpiece_h) <= 2 * tol_y
            else:
                rows = {py for py, _ in red}
                assert len(rows) == 1, f"horizontal cut line spans multiple rows: {rows}"
                row = next(iter(rows))
                line_mm = (row + 0.5) / scale_y
                expected_mm = step.workpiece_y + step.offset + step.kerf / 2.0
                assert abs(line_mm - expected_mm) <= tol_y, f"{line_mm} vs {expected_mm}"
                xs_mm = [(px + 0.5) / scale_x for _, px in red]
                assert abs(min(xs_mm) - step.workpiece_x) <= tol_x
                assert abs(max(xs_mm) - (step.workpiece_x + step.workpiece_w)) <= tol_x
                assert abs((max(xs_mm) - min(xs_mm)) - step.workpiece_w) <= 2 * tol_x

        # Mouse click on a cut row selects it and shows its red line.
        target_idx = min(3, cut_list.option_count - 1)
        cut_list.scroll_home(animate=False)
        await pilot.pause(0.05)
        line_y = cut_list._index_to_line[target_idx] - int(cut_list.scroll_offset.y)
        await pilot.click("#cut-list", offset=(8, line_y))
        await pilot.pause(0.1)
        assert app._selected_cut_index == target_idx
        assert diag.highlighted_cut is sp.cuts[target_idx]

        # Alt+3 focuses the Diagram pane's sheets list; Right -> tab bar -> Down -> cut list.
        # Up/Down in the cut list steps through cuts and draws the red line; diagram never focuses.
        await pilot.press("alt+3")
        await pilot.pause(0.05)
        assert app.focused is app.query_one("#sheet-table", DataTable)
        await pilot.press("right")
        await pilot.pause(0.05)
        assert app.focused is app.query_one("#detail-tabs Tabs")
        await pilot.press("down")
        await pilot.pause(0.05)
        assert app.focused is cut_list

        prev = app._selected_cut_index
        assert prev is not None  # selected by the mouse click above
        await pilot.press("down")
        await pilot.pause(0.1)
        assert app.focused is cut_list  # stepping cuts never moves focus
        assert app._selected_cut_index == (prev + 1) % len(sp.cuts)
        assert diag.highlighted_cut is sp.cuts[app._selected_cut_index]
        assert cut_list.highlighted == app._selected_cut_index

        await pilot.press("down")
        await pilot.pause(0.1)
        assert app._selected_cut_index == (prev + 2) % len(sp.cuts)
        assert diag.highlighted_cut is sp.cuts[app._selected_cut_index]
        assert app.focused is cut_list

        # Esc in the cut list clears the red cut line and keeps focus in the list.
        await pilot.press("escape")
        await pilot.pause(0.1)
        assert app._selected_cut_index is None
        assert diag.highlighted_cut is None
        assert cut_list.highlighted is None
        assert _red_pixels_in_grid(diag._build_grid(diag.size.width, diag.size.height)) == []
        assert app.focused is cut_list

        # Down from cleared state starts at cut 1.
        await pilot.press("down")
        await pilot.pause(0.1)
        assert app._selected_cut_index == 0
        assert diag.highlighted_cut is sp.cuts[0]
        assert app.focused is cut_list

        # Nesting mode has no guillotine cut steps to draw.
        app.query_one("#mode-select", Select).value = "nest"
        app.action_optimize()
        await wait_for_idle(app)
        assert app.solution.cut_mode == "nest"
        assert cut_list.option_count == 0
        assert diag.highlighted_cut is None
        assert _red_pixels_in_grid(diag._build_grid(diag.size.width, diag.size.height)) == []


@pytest.mark.asyncio
@pytest.mark.parametrize("size", [(150, 46), (100, 36)])
async def test_settings_changes_keep_focus_and_view(size: tuple[int, int]):
    app = CutListApp(demo=True, use_autosave=False)
    async with app.run_test(size=size) as pilot:
        await wait_for_idle(app)
        input_hidden_before = app.has_class("hide-input")
        results_hidden_before = app.has_class("hide-results")

        # 1. Typing a new kerf and pressing Enter optimizes without moving focus.
        kerf = app.query_one("#kerf-input", Input)
        kerf.focus()
        await pilot.pause(0.05)
        kerf.value = "5"
        await pilot.press("enter")
        await wait_for_idle(app)
        assert app.focused is kerf
        assert app.settings.kerf == 5.0
        assert app.has_class("hide-input") == input_hidden_before
        assert app.has_class("hide-results") == results_hidden_before

        # 2. Pressing F5 while editing trim keeps focus on the trim field.
        trim = app.query_one("#trim-input", Input)
        trim.focus()
        await pilot.pause(0.05)
        trim.value = "12"
        await pilot.press("f5")
        await wait_for_idle(app)
        assert app.focused is trim
        assert app.settings.trim == 12.0

        # 3. Changing a dropdown keeps focus where it was and does not hide settings.
        mode_sel = app.query_one("#mode-select", Select)
        mode_sel.focus()
        await pilot.pause(0.05)
        mode_sel.value = "nest"
        await pilot.pause(0.2)
        assert app.focused is mode_sel
        assert app.has_class("hide-input") == input_hidden_before

        # Also when another widget (not a settings widget) is focused, changing a
        # setting programmatically / via settings sync must not jump to diagram/sheets.
        st_tbl = app.query_one("#stock-table", EditableTable)
        st_tbl.focus()
        await pilot.pause(0.05)
        app.query_one("#opt-select", Select).value = "waste"
        await pilot.pause(0.1)
        assert app.focused is st_tbl

        # 4. Clicking Optimize button never jumps focus to diagram/sheet-table.
        btn = app.query_one("#optimize-btn")
        await pilot.click("#optimize-btn")
        await wait_for_idle(app)
        assert app.focused not in (
            app.query_one("#diagram", CutDiagram),
            app.query_one("#sheet-table", DataTable),
        )
        assert app.has_class("hide-input") == input_hidden_before

        # 5. Cut list row highlight changes never steal focus from settings either.
        app.query_one("#mode-select", Select).value = "guillotine"
        await pilot.press("f5")
        await wait_for_idle(app)
        kerf.focus()
        await pilot.pause(0.05)
        app._set_cut_selection(0)
        await pilot.pause(0.1)
        assert app.focused is kerf


@pytest.mark.asyncio
async def test_legacy_alt_hotkeys_inside_open_cell_editor():
    app = CutListApp(demo=True, use_autosave=False)
    async with app.run_test(size=(150, 46)) as pilot:
        await wait_for_idle(app)
        st_tbl = app.query_one("#stock-table", EditableTable)
        diag = app.query_one("#diagram", CutDiagram)
        sheet_tbl = app.query_one("#sheet-table", DataTable)
        st_tbl.focus()
        st_tbl.move_cursor(row=0, column=0, animate=False)
        await pilot.press("Z", "z")
        await pilot.pause(0.05)
        assert st_tbl._editing_coord is not None

        # £ (\x1b3 legacy Alt+3) while an Input editor is open must focus the Diagram
        # pane's sheets list (never the canvas), commit the edit cleanly, and never
        # insert '£' into the label.
        await pilot.press("pound_sign")
        await pilot.pause(0.1)
        assert app.focused is sheet_tbl
        assert all("£" not in s.label and "¡" not in s.label for s in app.stocks)
        assert any(s.label.endswith("Zz") or s.label == "Zz" for s in app.stocks)

        # ∞ (\x1b5 legacy Alt+5) while kerf Input focused toggles aspect, types nothing.
        kerf = app.query_one("#kerf-input", Input)
        kerf.focus()
        await pilot.pause(0.05)
        kval = kerf.value
        s0 = diag.stretch
        await pilot.press("infinity")
        await pilot.pause(0.05)
        assert diag.stretch != s0
        assert kerf.value == kval
        assert app.focused is kerf


def test_price_parse_format_plain_numbers_only():
    from cutlist.units import format_price, parse_price

    assert parse_price("") == 0.0
    assert parse_price("12.5") == 12.5
    assert parse_price(" 40 ") == 40.0
    assert parse_price("3,5") == 3.5
    assert parse_price("1,250") == 1250.0
    assert format_price(0.0) == "0"
    assert format_price(42.5) == "42.5"
    for bad in ("$10", "€10", "10 USD", "12 EUR", "10mm", "5%", "abc", "1 000", "-5", "nan", "inf", "10\""):
        with pytest.raises(ValueError):
            parse_price(bad)
        # Anything format_price emits must parse cleanly back and carry no symbol/unit.
    for v in (0.0, 9.5, 42.0, 1234.75):
        s = format_price(v)
        assert not any(c in s for c in "$€£¥")
        assert s.replace(".", "").isdigit()


def test_stock_price_persistence_and_legacy_default():
    s = Stock("Oak board", 2000, 300, 3, price=18.75)
    d = s.to_dict()
    assert d["price"] == 18.75
    assert Stock.from_dict(d).price == 18.75
    legacy = {"label": "Old", "length": 100, "width": 50, "quantity": 1}
    assert Stock.from_dict(legacy).price == 0.0


@pytest.mark.asyncio
async def test_price_column_edit_undo_and_invalid_price_blocked():
    app = CutListApp(demo=True, use_autosave=False)
    async with app.run_test(size=(150, 46)) as pilot:
        await wait_for_idle(app)
        st_tbl = app.query_one("#stock-table", EditableTable)
        assert st_tbl.grain_col == 5
        assert list(st_tbl.col_names) == ["label", "length", "width", "qty", "price", "grain"]

        st_tbl.focus()
        st_tbl.move_cursor(row=0, column=4, animate=False)
        await pilot.pause(0.05)
        orig_price = app.stocks[0].price
        await pilot.press("6", "0")
        await pilot.pause(0.05)
        assert app.stocks[0].price == 60.0
        row0 = [str(c) for c in st_tbl.get_row_at(0)]
        assert row0[4] == "60"
        assert "$" not in row0[4] and "mm" not in row0[4]

        # Undo restores previous price and never suspends/quits.
        await pilot.press("escape")
        await pilot.pause(0.05)
        await pilot.press("ctrl+z")
        await pilot.pause(0.05)
        assert app.stocks[0].price == orig_price
        assert app.is_running

        # Typing a currency symbol in the Price editor does not update model and blocks F5.
        sol_before = app.solution
        st_tbl.move_cursor(row=0, column=4, animate=False)
        st_tbl.open_editor(Coordinate(0, 4), text="$99")
        await pilot.pause(0.05)
        assert app.stocks[0].price == orig_price  # invalid text not applied to model
        assert st_tbl._editor.has_class("-invalid")
        focused_editor = st_tbl._editor
        assert app.focused is focused_editor

        app.action_optimize()
        await pilot.pause(0.2)
        assert app.solution is sol_before  # optimizer never ran
        assert app.last_validation_errors
        assert any("Price" in e or "price" in e for e in app.last_validation_errors)
        assert not app.query_one("#optimize-btn", Button).disabled
        assert app.focused in (st_tbl, st_tbl._editor)  # never jumped to diagram/sheets

        # Close bad editor cleanly (Esc restores original) -> F5 now works.
        st_tbl.cancel_editor()
        await pilot.pause(0.05)
        app.action_optimize()
        await wait_for_idle(app)
        assert app.solution is not sol_before
        assert app.last_validation_errors == []


@pytest.mark.asyncio
async def test_lowest_price_goal_ui_summary_and_report():
    from cutlist.report import render_full_report

    app = CutListApp(use_autosave=False)
    async with app.run_test(size=(150, 46)) as pilot:
        await pilot.pause()
        app.stocks = [
            Stock("Square board", 1100, 1100, 5, price=50.0),
            Stock("Small board", 600, 600, 10, price=10.0),
        ]
        app.parts = [Part("Panel", 550, 550, 4)]
        app.settings.kerf = 0.0
        app.settings.trim = 0.0
        app.settings.effort = "fast"
        app._sync_settings_widgets()
        app._refresh_input_tables()

        opt_sel = app.query_one("#opt-select", Select)
        opt_sel.focus()
        await pilot.pause(0.05)
        opt_sel.value = "price"
        await pilot.pause(0.05)
        app.action_optimize()
        await wait_for_idle(app)
        await pilot.pause(0.05)

        assert app.settings.optimize_for == "price"
        assert app.solution is not None and app.solution.optimize_for == "price"
        assert app.solution.total_price == pytest.approx(40.0)
        assert app.focused is opt_sel  # price optimization must not steal focus from settings

        summary = app.query_one("#summary-bar", Static).render().plain
        assert "Price 40" in summary
        assert "$" not in summary and "€" not in summary and "USD" not in summary

        report = render_full_report(app.solution, app.settings, app.stocks, app.parts)
        assert "Lowest price" in report
        assert "Total lumber price: 40" in report
        assert "$" not in report and "€" not in report


@pytest.mark.asyncio
async def test_invalid_open_length_editor_blocks_optimize():
    app = CutListApp(demo=True, use_autosave=False)
    async with app.run_test(size=(150, 46)) as pilot:
        await wait_for_idle(app)
        st_tbl = app.query_one("#stock-table", EditableTable)
        sol_before = app.solution

        st_tbl.open_editor(Coordinate(0, 1), text="abc")
        await pilot.pause(0.05)
        assert app.focused is st_tbl._editor
        assert st_tbl._editor.has_class("-invalid")

        app.action_optimize()
        await pilot.pause(0.2)
        assert app.solution is sol_before
        assert app.last_validation_errors
        assert any("Length" in e for e in app.last_validation_errors)
        assert app.focused is st_tbl  # editor was flushed & focus returned to its own table

        # Fix via normal editing, then optimize succeeds.
        st_tbl.open_editor(Coordinate(0, 1), text="2000")
        await pilot.pause(0.05)
        app.action_optimize()
        await wait_for_idle(app)
        assert app.solution is not sol_before
        assert app.stocks[0].length == 2000.0


@pytest.mark.asyncio
@pytest.mark.parametrize("bad_key", ["f", "h"])
@pytest.mark.parametrize("row_idx", [0, 1])
async def test_delete_then_invalid_qty_key_marks_single_cell_only(bad_key: str, row_idx: int):
    from textual.color import Color

    app = CutListApp(demo=True, use_autosave=False)
    async with app.run_test(size=(150, 46)) as pilot:
        await wait_for_idle(app)
        st_tbl = app.query_one("#stock-table", EditableTable)
        st_tbl.focus()
        st_tbl.move_cursor(row=row_idx, column=3, animate=False)
        await pilot.pause(0.05)

        orig_qty = app.stocks[row_idx].quantity
        next_qty = app.stocks[row_idx + 1].quantity if row_idx + 1 < len(app.stocks) else None

        # 1. Delete clears Qty in place without deleting the lumber row.
        await pilot.press("delete")
        await pilot.pause(0.05)
        assert len(app.stocks) >= 2
        assert app.stocks[row_idx].quantity == 0
        assert not app.stocks[row_idx].unlimited
        assert str(st_tbl.get_row_at(row_idx)[3]) == ""
        assert app.focused is st_tbl
        assert visible_overlay(st_tbl) is None

        # 2. Typing an invalid character opens the editor on ONLY that Qty cell.
        await pilot.press(bad_key)
        await pilot.pause(0.1)
        ed = visible_overlay(st_tbl)
        assert ed is not None
        assert app.focused is ed
        assert st_tbl._editing_coord == Coordinate(row_idx, 3)
        assert ed.value == bad_key
        assert ed.has_class("-invalid")
        assert not ed.has_class("-valid")
        # Invalid editor text must not overwrite the model.
        assert app.stocks[row_idx].quantity == 0

        cr = st_tbl._get_cell_region(Coordinate(row_idx, 3))
        expected_x = int(st_tbl.content_region.x + cr.x - st_tbl.scroll_offset.x)
        expected_y = int(st_tbl.content_region.y + cr.y - st_tbl.scroll_offset.y)
        assert cr.height == 1
        assert not ed.styles.border
        assert ed.outer_size.height == 1
        assert ed.size.height == 1
        assert ed.region == (expected_x, expected_y, cr.width, 1) or (
            ed.region.x == expected_x
            and ed.region.y == expected_y
            and ed.region.width == cr.width
            and ed.region.height == 1
        )

        def red_bg_rows() -> set[int]:
            target_bg = Color.parse("#7a2e3a").rich_color
            rows: set[int] = set()
            strips = app.screen._compositor.render_strips()
            for y, strip in enumerate(strips):
                x = 0
                for seg in strip._segments:
                    seg_end = x + len(seg.text)
                    overlaps_qty = x < expected_x + cr.width and seg_end > expected_x
                    if (
                        overlaps_qty
                        and seg.style is not None
                        and seg.style.bgcolor is not None
                        and seg.style.bgcolor == target_bg
                    ):
                        rows.add(y)
                    x = seg_end
            return rows

        # Red invalid highlight must cover ONLY this row's screen line, never a 2nd row.
        assert red_bg_rows() == {expected_y}

        # 3. Typing more invalid characters into the focused Input keeps 1-row height.
        other = "h" if bad_key == "f" else "f"
        await pilot.press(other)
        await pilot.pause(0.1)
        assert ed.value == bad_key + other
        assert ed.has_class("-invalid")
        assert not ed.has_class("-valid")
        assert not ed.styles.border
        assert ed.region.height == 1 and ed.outer_size.height == 1
        assert red_bg_rows() == {expected_y}
        assert app.stocks[row_idx].quantity == 0

        # 4. Replacing with a valid number clears the highlight and applies to the model.
        await pilot.press("backspace", "backspace")
        await pilot.pause(0.05)
        assert ed.has_class("-invalid")  # blank Qty is still invalid while editing
        assert red_bg_rows() == {expected_y}
        await pilot.press("5")
        await pilot.pause(0.1)
        assert app.stocks[row_idx].quantity == 5
        assert not ed.has_class("-invalid")
        assert red_bg_rows() == set()

        # 5. Esc restores the pre-editor snapshot (cleared qty=0); Ctrl+Z undoes the
        # "5" edit session (still 0) and a second Ctrl+Z undoes Delete (back to orig_qty).
        await pilot.press("escape")
        await pilot.pause(0.05)
        assert app.focused is st_tbl
        assert visible_overlay(st_tbl) is None
        assert app.stocks[row_idx].quantity == 0

        await pilot.press("ctrl+z")
        await pilot.pause(0.05)
        assert app.stocks[row_idx].quantity == 0
        await pilot.press("ctrl+z")
        await pilot.pause(0.05)
        assert app.stocks[row_idx].quantity == orig_qty
        assert app.is_running
        if next_qty is not None:
            assert app.stocks[row_idx + 1].quantity == next_qty

        # Also verify direct Ctrl+Z while the invalid editor is open (no Esc needed).
        await pilot.press("delete")
        await pilot.pause(0.05)
        await pilot.press(bad_key)
        await pilot.pause(0.1)
        assert red_bg_rows() == {expected_y}
        await pilot.press("ctrl+z")
        await pilot.pause(0.05)
        assert app.stocks[row_idx].quantity == orig_qty
        assert visible_overlay(st_tbl) is None
        assert app.focused is st_tbl
        assert red_bg_rows() == set()
        assert app.is_running and not getattr(app, "_suspended", False)


@pytest.mark.asyncio
async def test_cut_global_and_local_coordinates_readout():
    from cutlist.canvas import CUT_LINE_COLOR
    from cutlist.units import format_length

    app = CutListApp(demo=True, use_autosave=False)
    async with app.run_test(size=(150, 46)) as pilot:
        await wait_for_idle(app)
        diag = app.query_one("#diagram", CutDiagram)
        sp = app.solution.sheets[0]
        assert sp.cuts

        v_idx = next(i for i, s in enumerate(sp.cuts) if s.direction == "V")
        h_idx = next(i for i, s in enumerate(sp.cuts) if s.direction == "H")

        for idx, axis_lbl, lax in ((v_idx, "Global X=", "Local x="), (h_idx, "Global Y=", "Local y=")):
            kerf_focus = app.query_one("#kerf-input", Input)
            kerf_focus.focus()
            await pilot.pause(0.05)
            app._set_cut_selection(idx)
            await pilot.pause(0.1)
            s = sp.cuts[idx]
            assert diag.highlighted_cut is s
            assert diag.highlighted_part_index is None
            assert app.focused is kerf_focus  # red-line selection never steals focus

            txt = app.query_one("#cut-coords", Static).render().plain
            (gx1, gy1), (gx2, gy2) = s.cut_endpoints_global()
            (lx1, ly1), (lx2, ly2) = s.cut_endpoints_local()
            assert axis_lbl in txt and lax in txt
            assert f"{format_length(s.cut_position_global(), MM)}" in txt
            assert f"({format_length(gx1, MM)},{format_length(gy1, MM)})→({format_length(gx2, MM)},{format_length(gy2, MM)})" in txt, txt
            assert f"({format_length(lx1, MM)},{format_length(ly1, MM)})→({format_length(lx2, MM)},{format_length(ly2, MM)})" in txt, txt

            # Red cut line really drawn on diagram.
            w, h = diag.size.width, diag.size.height
            grid = diag._build_grid(w, h)
            found_red = any(
                CUT_LINE_COLOR in (grid[r][c][1], grid[r][c][2])
                for r in range(2, h)
                for c in range(8, w)
            )
            assert found_red

        # Highlighting via the Cut Sequence OptionList also updates global/local readout.
        cut_list = app.query_one("#cut-list", OptionList)
        cut_list.focus()
        await pilot.pause(0.05)
        cut_list.highlighted = v_idx
        await pilot.pause(0.1)
        assert app._selected_cut_index == v_idx
        assert "Global X=" in app.query_one("#cut-coords", Static).render().plain

        # Esc in the cut list clears red line and keeps focus in the cut list.
        # (The diagram canvas never takes focus even when .focus() is called.)
        diag.focus()
        await pilot.pause(0.05)
        assert app.focused is cut_list
        await pilot.press("escape")
        await pilot.pause(0.1)
        assert diag.highlighted_cut is None and app._selected_cut_index is None
        assert app.focused is cut_list


def _part_gold_pixels_in_grid(grid: list, color: str = "#ffe600") -> list[tuple[int, int]]:
    out: list[tuple[int, int]] = []
    left_pad, top_pad = 8, 2
    for gr in range(top_pad, len(grid)):
        for gc in range(left_pad, len(grid[gr])):
            ch, fg, bg = grid[gr][gc]
            if ch == "▀":
                if fg == color:
                    out.append(((gr - top_pad) * 2, gc - left_pad))
                if bg == color:
                    out.append(((gr - top_pad) * 2 + 1, gc - left_pad))
            elif ch == " " and bg == color:
                out.append(((gr - top_pad) * 2, gc - left_pad))
                out.append(((gr - top_pad) * 2 + 1, gc - left_pad))
    return out


@pytest.mark.asyncio
async def test_part_highlight_on_parts_on_sheet_tab():
    from textual.widgets import TabbedContent
    from cutlist.units import format_length

    app = CutListApp(demo=True, use_autosave=False)
    async with app.run_test(size=(150, 46)) as pilot:
        await wait_for_idle(app)
        diag = app.query_one("#diagram", CutDiagram)
        pl_tbl = app.query_one("#placed-table", DataTable)
        tabs = app.query_one("#detail-tabs", TabbedContent)

        tabs.active = "tab-sheet-parts"
        await pilot.pause(0.15)
        assert tabs.active == "tab-sheet-parts"
        assert diag.highlighted_part_index is not None
        assert diag.highlighted_cut is None
        assert app._selected_part_index == diag.highlighted_part_index

        # Browse parts with arrow keys on the table: gold frame + global coords follow.
        pl_tbl.focus()
        await pilot.pause(0.05)
        pl_tbl.move_cursor(row=0, animate=False)
        await pilot.pause(0.1)
        await pilot.press("down")
        await pilot.pause(0.1)

        idx = app._selected_part_index
        assert idx == 1 and diag.highlighted_part_index == 1
        assert diag.highlighted_cut is None and app._selected_cut_index is None
        sp = app.solution.sheets[app.selected_sheet_pos]
        p = sp.placements[idx]

        txt = app.query_one("#part-coords", Static).render().plain
        assert "Global" in txt and "0,0" in txt
        assert f"X = {format_length(p.x, MM)} mm" in txt
        assert f"Y = {format_length(p.y, MM)} mm" in txt
        assert f"({format_length(p.x + p.w, MM)},{format_length(p.y + p.h, MM)})" in txt

        # Gold outline pixels fall inside this part's rasterized rectangle.
        w, h = diag.size.width, diag.size.height
        grid = diag._build_grid(w, h)
        gold = _part_gold_pixels_in_grid(grid)
        assert gold, "expected gold highlight pixels on diagram"

        left_pad, top_pad, right_pad, bottom_pad = 8, 2, 3, 2
        px_w = max(4, w - left_pad - right_pad)
        px_h = max(1, h - top_pad - bottom_pad) * 2
        sw, sh = diag.sheet.stock.length, diag.sheet.stock.width
        spw, sph, sx, sy = diag._sheet_pixel_size(px_w, px_h, sw, sh)
        _, part_rects, _ = diag._rasterize_pixels(sw, sh, spw, sph, sx, sy)
        ix0, iy0, ix1, iy1 = part_rects[idx]
        assert all(ix0 <= px < ix1 and iy0 <= py < iy1 for py, px in gold)

        # Highlighting parts never steals focus (even from settings inputs).
        kerf = app.query_one("#kerf-input", Input)
        kerf.focus()
        await pilot.pause(0.05)
        app._set_part_selection(0)
        await pilot.pause(0.1)
        assert app.focused is kerf
        assert diag.highlighted_part_index == 0 and app._selected_part_index == 0

        # Selecting a cut clears the part highlight (never both at once).
        app._set_cut_selection(0)
        await pilot.pause(0.1)
        assert diag.highlighted_part_index is None
        assert diag.highlighted_cut is not None

        # Switching back to Parts on Sheet clears the red cut line and highlights a part.
        tabs.active = "tab-cuts"
        await pilot.pause(0.1)
        assert diag.highlighted_part_index is None
        tabs.active = "tab-sheet-parts"
        await pilot.pause(0.1)
        assert diag.highlighted_cut is None and app._selected_cut_index is None
        assert diag.highlighted_part_index is not None

        # Esc in the parts table clears the part highlight; diagram canvas cannot take focus.
        pl_tbl.focus()
        await pilot.pause(0.05)
        diag.focus()
        app.set_focus(diag)
        await pilot.pause(0.05)
        assert app.focused is pl_tbl
        await pilot.press("escape")
        await pilot.pause(0.1)
        assert diag.highlighted_part_index is None and app._selected_part_index is None
        assert app.focused is pl_tbl


@pytest.mark.asyncio
async def test_clearing_qty_or_invalid_settings_flagged_not_skipped():
    from cutlist.models import FieldValidationError, Settings, settings_field_errors

    app = CutListApp(demo=True, use_autosave=False)
    async with app.run_test(size=(150, 46)) as pilot:
        await wait_for_idle(app)
        st_tbl = app.query_one("#stock-table", EditableTable)
        pt_tbl = app.query_one("#part-table", EditableTable)

        # Clear stock Qty via clear_cell: cell shows blank, quantity=0, validation fails.
        st_tbl.clear_cell(0, 3)
        assert app.stocks[0].quantity == 0
        assert st_tbl.get_row_at(0)[3] == ""
        sol_before = app.solution
        app.action_optimize()
        await pilot.pause(0.15)
        assert app.solution is sol_before
        assert any("Qty" in e for e in app.last_validation_errors)

        # Clear part Qty via editor blank text: quantity=0 -> flagged.
        app.stocks[0].quantity = 2
        app.stocks[0].unlimited = False
        pt_tbl.clear_cell(0, 3)
        assert app.parts[0].quantity == 0
        assert pt_tbl.get_row_at(0)[3] == ""
        app.action_optimize()
        await pilot.pause(0.15)
        assert app.solution is sol_before
        assert any("Qty" in e for e in app.last_validation_errors)

        # Settings validators reject negative kerf/trim and unknown goals/modes.
        bad_s = Settings(kerf=-1, trim=-2, optimize_for="cheapest-ish", cut_mode="diagonal", effort="warp")
        errs = settings_field_errors(bad_s)
        fields = {f for f, _ in errs}
        assert {"kerf", "trim", "optimize_for", "cut_mode", "effort"} <= fields
        with pytest.raises(FieldValidationError):
            from cutlist.models import validate_inputs
            validate_inputs([Stock("S", 1000, 500, 1)], [Part("P", 100, 100, 1)], Settings(kerf=-5))


@pytest.mark.asyncio
@pytest.mark.parametrize("size", [(150, 46), (100, 36)])
async def test_diagram_pane_arrow_flow_and_diagram_never_focused(size: tuple[int, int]):
    from textual.widgets import TabbedContent, Tabs

    app = CutListApp(demo=True, use_autosave=False)
    async with app.run_test(size=size) as pilot:
        await wait_for_idle(app)
        # Ensure results pane is visible even at narrow width.
        if app.has_class("hide-results"):
            app._pane_state = "both" if size[0] >= 118 else "results"
            app._apply_pane_state()
            await pilot.pause(0.1)

        diag = app.query_one("#diagram", CutDiagram)
        pane = app.query_one("#diagram-pane")
        sh_tbl = app.query_one("#sheet-table", DataTable)
        cut_list = app.query_one("#cut-list", OptionList)
        pl_tbl = app.query_one("#placed-table", DataTable)
        tabs = app.query_one("#detail-tabs", TabbedContent)
        bar = app.query_one("#detail-tabs Tabs")
        assert isinstance(bar, Tabs)

        # Outer Diagram pane encloses sheets list, canvas, tabs, and both lists.
        for w in (sh_tbl, diag, tabs, cut_list, pl_tbl):
            assert pane in w.ancestors
        assert sh_tbl.region.height > 0 and diag.region.height > 0 and tabs.region.height > 0

        # Diagram can never receive focus programmatically or by click.
        sh_tbl.focus()
        await pilot.pause(0.05)
        diag.focus()
        app.set_focus(diag)
        await pilot.pause(0.05)
        assert app.focused is sh_tbl
        await pilot.click(diag)
        await pilot.pause(0.05)
        assert app.focused is not diag

        # Tab order skips the diagram: Sheets list -> tab bar -> list below.
        sh_tbl.focus()
        await pilot.pause(0.05)
        assert tabs.active == "tab-cuts"
        await pilot.press("tab")
        await pilot.pause(0.05)
        assert app.focused is bar
        await pilot.press("tab")
        await pilot.pause(0.05)
        assert app.focused is cut_list
        # Shift+Tab back also skips the diagram.
        await pilot.press("shift+tab")
        await pilot.pause(0.05)
        assert app.focused is bar
        await pilot.press("shift+tab")
        await pilot.pause(0.05)
        assert app.focused is sh_tbl

        # Requested chain: sheets list -> right arrow -> tab bar -> down arrow -> list.
        await pilot.press("right")
        await pilot.pause(0.05)
        assert app.focused is bar
        assert tabs.active == "tab-cuts"

        # Left/right on tab bar switches tabs; Left on first tab returns to sheets list.
        await pilot.press("right")
        await pilot.pause(0.15)
        assert tabs.active == "tab-sheet-parts"
        assert app.focused is bar
        await pilot.press("left")
        await pilot.pause(0.15)
        assert tabs.active == "tab-cuts"
        assert app.focused is bar
        await pilot.press("left")
        await pilot.pause(0.05)
        assert app.focused is sh_tbl

        # Down from tab bar into Cut Sequence list; Up/Down browse cuts with red line.
        await pilot.press("right")
        await pilot.pause(0.05)
        await pilot.press("down")
        await pilot.pause(0.05)
        assert app.focused is cut_list
        assert cut_list.option_count > 1
        cut_list.highlighted = 1
        await pilot.pause(0.1)
        await pilot.press("up")
        await pilot.pause(0.1)
        assert app.focused is cut_list
        assert cut_list.highlighted == 0
        assert diag.highlighted_cut is not None
        await pilot.press("up")
        await pilot.pause(0.05)
        assert app.focused is bar  # Up from first cut returns to tab bar

        await pilot.press("down")
        await pilot.pause(0.05)
        assert app.focused is cut_list
        await pilot.press("left")
        await pilot.pause(0.05)
        assert app.focused is sh_tbl

        # Parts on Sheet branch: sheets list -> right -> (switch to parts tab) -> down -> parts table.
        tabs.active = "tab-sheet-parts"
        await pilot.pause(0.15)
        sh_tbl.focus()
        await pilot.pause(0.05)
        await pilot.press("right")
        await pilot.pause(0.05)
        assert app.focused is bar
        await pilot.press("down")
        await pilot.pause(0.05)
        assert app.focused is pl_tbl
        if pl_tbl.row_count > 1:
            pl_tbl.move_cursor(row=1, animate=False)
            await pilot.pause(0.1)
            await pilot.press("up")
            await pilot.pause(0.1)
            assert app.focused is pl_tbl
            assert pl_tbl.cursor_row == 0
        await pilot.press("up")
        await pilot.pause(0.05)
        assert app.focused is bar

        await pilot.press("down")
        await pilot.pause(0.05)
        assert app.focused is pl_tbl
        await pilot.press("left")
        await pilot.pause(0.05)
        assert app.focused is sh_tbl

        # Tab cycling through the whole screen never lands on the diagram canvas.
        for _ in range(25):
            await pilot.press("tab")
            await pilot.pause(0.02)
            assert app.focused is not diag
            assert not isinstance(app.focused, CutDiagram)


@pytest.mark.asyncio
async def test_file_explorer_browse_and_open_file_bar(tmp_path: Path):
    sub = tmp_path / "projects"
    sub.mkdir()
    p1 = tmp_path / "first.json"
    p2 = sub / "second.json"
    notes = tmp_path / "notes.txt"
    proj_data = {
        "version": 1,
        "stocks": [{"label": "Oak", "length": 1200, "width": 600, "qty": 2, "price": 30, "grain": "length"}],
        "parts": [{"label": "Panel", "length": 500, "width": 300, "qty": 1, "grain": "none"}],
        "settings": {"unit": "mm", "kerf": 3, "trim": 0, "cut_mode": "guillotine",
                     "optimize_for": "waste", "effort": "balanced"},
    }
    p1.write_text(json.dumps(proj_data), encoding="utf-8")
    proj_data["stocks"][0]["label"] = "Walnut"
    p2.write_text(json.dumps(proj_data), encoding="utf-8")
    notes.write_text("ignore me", encoding="utf-8")

    app = CutListApp(initial_project=str(p1), use_autosave=False)
    async with app.run_test(size=(140, 44)) as pilot:
        await wait_for_idle(app)
        bar = app.query_one("#open-file-bar", Static)
        assert str(p1) in bar.render().plain
        assert app.project_path == p1.resolve()
        assert app.stocks[0].label == "Oak"

        def visible_rows() -> list[str]:
            tbl = app.screen.query_one("#file-list", DataTable)
            return [str(tbl.get_row_at(i)[0].plain) for i in range(tbl.row_count)]

        # Ctrl+O opens the file explorer in the loaded file's directory.
        await pilot.press("ctrl+o")
        await pilot.pause(0.2)
        exp = app.screen
        assert isinstance(exp, FileExplorerScreen)
        assert exp.current_dir == tmp_path.resolve()
        assert exp.query_one("#file-name-input", Input).value == "first.json"
        names = visible_rows()
        assert any("projects/" in n for n in names)
        assert any("first.json" in n for n in names)
        assert any("second.json" in n for n in names) is False
        assert not any("notes.txt" in n for n in names)

        # Enter on the directory row browses into it; Backspace returns to parent.
        dir_row = next(i for i, n in enumerate(names) if "projects/" in n)
        exp.query_one("#file-list", DataTable).move_cursor(row=dir_row, animate=False)
        await pilot.press("enter")
        await pilot.pause(0.15)
        assert exp.current_dir == sub.resolve()
        assert any("second.json" in n for n in visible_rows())
        await pilot.press("backspace")
        await pilot.pause(0.15)
        assert exp.current_dir == tmp_path.resolve()

        # Explorer is strictly .json-only (no "All files" toggle).
        assert not exp.query("#dir-all")
        assert not any("notes.txt" in n for n in visible_rows())
        # Typing a non-.json filename for Load is rejected.
        exp.query_one("#file-name-input", Input).value = "notes.txt"
        exp.query_one("#file-name-input", Input).focus()
        await pilot.press("enter")
        await pilot.pause(0.15)
        assert isinstance(app.screen, FileExplorerScreen)

        # Enter on a JSON file row loads it and updates the open-file bar + default save path.
        names = visible_rows()
        file_row = next(i for i, n in enumerate(names) if "first.json" in n)
        exp.query_one("#file-list", DataTable).move_cursor(row=file_row, animate=False)
        await pilot.press("enter")
        await pilot.pause(0.25)
        await wait_for_idle(app)
        assert not isinstance(app.screen, FileExplorerScreen)
        assert app.project_path == p1.resolve()
        assert str(p1) in bar.render().plain
        assert app.stocks[0].label == "Oak"

        # Editing marks the open file dirty; saving back to the same path clears it.
        app.stocks[0].label = "Edited Oak"
        app._mark_dirty()
        assert "unsaved changes" in bar.render().plain
        await pilot.press("ctrl+s")
        await pilot.pause(0.2)
        save_exp = app.screen
        assert isinstance(save_exp, FileExplorerScreen)
        assert save_exp.current_dir == tmp_path.resolve()
        save_inp = save_exp.query_one("#file-name-input", Input)
        assert save_inp.value == "first.json"
        save_inp.focus()
        await pilot.press("enter")
        await pilot.pause(0.2)
        assert json.loads(p1.read_text(encoding="utf-8"))["stocks"][0]["label"] == "Edited Oak"
        assert "unsaved changes" not in bar.render().plain
        assert app.project_path == p1.resolve()


@pytest.mark.asyncio
async def test_only_ctrl_q_quits_and_works_inside_input():
    app = CutListApp(demo=True, use_autosave=False)
    async with app.run_test(size=(140, 44)) as pilot:
        await wait_for_idle(app)
        st_tbl = app.query_one("#stock-table", EditableTable)
        st_tbl.focus()
        st_tbl.move_cursor(row=0, column=0, animate=False)
        await pilot.pause(0.05)

        # 'q' is no longer a quit key anywhere.
        await pilot.press("q")
        await pilot.pause(0.05)
        assert app.is_running
        await pilot.press("escape")
        await pilot.pause(0.05)
        assert app.is_running

        # Ctrl+Q quits even while an input editor is focused.
        st_tbl.move_cursor(row=0, column=1, animate=False)
        await pilot.press("enter")
        await pilot.pause(0.05)
        assert st_tbl._editing_coord is not None
        await pilot.press("ctrl+q")
        await pilot.pause(0.2)
        assert not app.is_running


@pytest.mark.asyncio
async def test_save_auto_appends_json_extension(tmp_path: Path):
    app = CutListApp(demo=True, use_autosave=False)
    async with app.run_test(size=(140, 44)) as pilot:
        await wait_for_idle(app)

        # Save with no extension -> .json added.
        await pilot.press("ctrl+s")
        await pilot.pause(0.2)
        exp = app.screen
        assert isinstance(exp, FileExplorerScreen)
        assert not exp.query("#dir-all")
        inp = exp.query_one("#file-name-input", Input)
        inp.value = str(tmp_path / "project_no_ext")
        inp.focus()
        await pilot.press("enter")
        await pilot.pause(0.25)
        assert not isinstance(app.screen, FileExplorerScreen)
        expected = tmp_path / "project_no_ext.json"
        assert expected.exists()
        assert app.project_path == expected.resolve()
        assert str(expected) in app.query_one("#open-file-bar", Static).render().plain

        # Save with a non-.json extension -> replaced with .json.
        await pilot.press("ctrl+s")
        await pilot.pause(0.2)
        exp = app.screen
        assert isinstance(exp, FileExplorerScreen)
        assert exp.query_one("#file-name-input", Input).value == "project_no_ext.json"
        inp = exp.query_one("#file-name-input", Input)
        inp.value = str(tmp_path / "other.txt")
        inp.focus()
        await pilot.press("enter")
        await pilot.pause(0.25)
        assert (tmp_path / "other.json").exists()
        assert not (tmp_path / "other.txt").exists()
        assert app.project_path == (tmp_path / "other.json").resolve()


@pytest.mark.asyncio
async def test_settings_tab_cycles_through_all_solver_controls():
    app = CutListApp(demo=True, use_autosave=False)
    async with app.run_test(size=(140, 44)) as pilot:
        await wait_for_idle(app)
        await pilot.press("alt+4")
        await pilot.pause(0.08)
        assert app.focused is app.query_one("#kerf-input", Input)
        expected = ["trim-input", "mode-select", "opt-select", "effort-select"]
        for wid in expected:
            await pilot.press("tab")
            await pilot.pause(0.06)
            assert app.focused is not None and app.focused.id == wid, (wid, app.focused)
            if wid.endswith("-select"):
                # Focused Select must be visibly highlighted, not look identical to unfocused ones.
                cur = app.focused.query_one("SelectCurrent")
                other = next(
                    s.query_one("SelectCurrent")
                    for s in app.query("Select")
                    if s.id != wid
                )
                assert cur.styles.background != other.styles.background


@pytest.mark.asyncio
async def test_trim_edge_cuts_highlight_red_lines():
    from cutlist.canvas import CUT_LINE_COLOR
    from cutlist.models import Settings
    from cutlist.optimizer import optimize

    stocks = [Stock("Ply", 1000, 600, 1)]
    parts = [Part("A", 300, 200, 4)]
    sol = optimize(stocks, parts, Settings(kerf=3.0, trim=20.0, effort="fast"))
    sp = sol.sheets[0]
    assert len(sp.cuts) >= 4

    d = CutDiagram()
    d.set_sheet(sp, MM, kerf=3.0, trim=20.0)
    w, h = 80, 30
    _, _, sx, sy = d._sheet_pixel_size(80 - 8 - 3, (30 - 2 - 2) * 2, 1000, 600)
    left_pad, top_pad = 8, 2
    for idx, (step, direction, mm_pos) in enumerate(
        [(sp.cuts[0], "H", 20.0), (sp.cuts[1], "H", 580.0),
         (sp.cuts[2], "V", 20.0), (sp.cuts[3], "V", 980.0)]
    ):
        assert step.direction == direction
        assert step.cut_position_global() == pytest.approx(mm_pos)
        d.set_cut_highlight(step, label=f"Cut {idx + 1}")
        grid = d._build_grid(w, h)
        red = [(r, c) for r in range(h) for c in range(w)
               if CUT_LINE_COLOR in (grid[r][c][1], grid[r][c][2])]
        assert red, f"no red line for trim cut {idx + 1}"
        if direction == "H":
            want_row = top_pad + int(round(mm_pos * sy)) // 2
            assert any(r == want_row for r, _ in red), (idx, want_row, red[:10])
        else:
            want_col = left_pad + int(round(mm_pos * sx))
            assert any(c == want_col for _, c in red), (idx, want_col, red[:10])
