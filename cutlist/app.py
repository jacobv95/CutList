"""Textual TUI application for cut list optimization."""

from __future__ import annotations

import csv
import hashlib
import json
from pathlib import Path

from rich.text import Text
from textual import events, on
from textual.actions import SkipAction
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Grid, Horizontal, Vertical
from textual.screen import ModalScreen
from textual.widget import Widget
from textual.widgets import (
    Button,
    DataTable,
    Footer,
    Header,
    Input,
    Label,
    OptionList,
    Select,
    Static,
    TabbedContent,
    TabPane,
    Tabs,
)
from textual.widgets.input import Selection
from textual.widgets.option_list import Option

from cutlist import __version__
from cutlist.canvas import CutDiagram
from cutlist.editable_table import EditableTable, parse_mm
from cutlist.models import (
    CutStep,
    FieldValidationError,
    Grain,
    Part,
    PlacedPart,
    Settings,
    SheetPlan,
    Solution,
    Stock,
    validate_inputs,
)
from cutlist.optimizer import optimize
from cutlist.report import render_full_report
from cutlist.units import MM, format_length, format_price, format_size

AUTOSAVE_DIR = Path.home() / ".local" / "share" / "cutlist-tui"


def autosave_path_for(project_path: Path | str) -> Path:
    """Per-project autosave file name derived from the resolved project path hash."""
    key = str(Path(project_path).expanduser().resolve())
    digest = hashlib.sha256(key.encode("utf-8")).hexdigest()[:32]
    return AUTOSAVE_DIR / f"{digest}.json"


def make_demo() -> tuple[list[Stock], list[Part], Settings]:
    stocks = [
        Stock("Birch ply 18mm", 2440, 1220, 2, grain=Grain.LENGTH, price=45.0),
        Stock("Pine board 300mm", 2400, 300, 8, grain=Grain.LENGTH, price=9.5),
    ]
    parts = [
        Part("Side", 720, 280, 4, grain=Grain.LENGTH),
        Part("Shelf", 800, 280, 6, grain=Grain.LENGTH),
        Part("Top/Bottom", 864, 280, 4, grain=Grain.LENGTH),
        Part("Back", 860, 700, 2, grain=Grain.NONE),
        Part("Drawer front", 396, 176, 8, grain=Grain.LENGTH),
        Part("Drawer side", 450, 140, 12, grain=Grain.NONE),
        Part("Face rail", 800, 60, 8, grain=Grain.LENGTH),
        Part("Toe kick", 720, 100, 6, grain=Grain.LENGTH),
    ]
    settings = Settings(kerf=3.0, trim=0.0, unit=MM, cut_mode="guillotine", optimize_for="waste", effort="balanced")
    return stocks, parts, settings


class FileExplorerScreen(ModalScreen[str | None]):
    """Modal file explorer for loading, saving and exporting projects."""

    DEFAULT_CSS = """
    FileExplorerScreen {
        align: center middle;
        background: $background 70%;
    }
    #explorer-box {
        width: 92;
        height: 24;
        max-width: 96%;
        max-height: 90%;
        border: round #4cc9f0;
        background: #1b202b;
        padding: 0 1;
        border-title-color: #f0f4ff;
        border-title-background: #274b63;
        border-title-style: bold;
    }
    #dir-label {
        height: 1;
        color: #4cc9f0;
        text-style: bold;
        background: #232c3d;
        padding: 0 1;
    }
    #explorer-tools {
        height: auto;
        align-horizontal: left;
        margin: 1 0 0 0;
    }
    #explorer-tools Button {
        margin-right: 2;
        min-width: 11;
    }
    #explorer-hint {
        width: 1fr;
        height: 3;
        content-align: left middle;
        color: #94a3bd;
    }
    #file-list {
        height: 1fr;
        min-height: 4;
        border: round #4a5d78;
        background: #161a22;
        margin: 0;
    }
    #file-list:focus {
        border: round #4cc9f0;
    }
    #explorer-name-row {
        height: auto;
        margin-top: 1;
        align-horizontal: left;
    }
    #file-name-label {
        width: 10;
        height: 3;
        content-align: right middle;
        color: #c8d0e0;
    }
    #file-name-input {
        width: 1fr;
        height: 3;
    }
    #explorer-box .btn-row {
        height: auto;
        margin-top: 1;
        align-horizontal: right;
    }
    #explorer-box .btn-row Button {
        margin-left: 2;
        min-width: 12;
    }
    """

    FILE_SUFFIXES = {
        "load": {".json"},
        "save": {".json"},
        "export": {".txt", ".csv"},
    }

    def __init__(
        self,
        title: str,
        initial: str,
        mode: str = "load",
        confirm_label: str = "OK",
    ) -> None:
        super().__init__()
        self._title = title
        self._initial = initial
        self._mode = mode
        self._confirm_label = confirm_label
        self.current_dir = Path.cwd()

    def compose(self) -> ComposeResult:
        with Vertical(id="explorer-box"):
            yield Static("", id="dir-label")
            with Horizontal(id="explorer-tools"):
                yield Button("↑ Parent", id="dir-up", compact=True)
                yield Static(
                    "↑↓ browse · Enter select · Backspace up · Tab name · "
                    + (".json only" if self._mode in ("load", "save") else ".txt / .csv only"),
                    id="explorer-hint",
                )
            yield DataTable(id="file-list", cursor_type="row", show_header=False)
            with Horizontal(id="explorer-name-row"):
                yield Static("Filename:", id="file-name-label")
                yield Input(value="", id="file-name-input")
            with Horizontal(classes="btn-row"):
                yield Button("Cancel", id="file-cancel", compact=True)
                yield Button(self._confirm_label, id="file-confirm", variant="primary", compact=True)

    def on_mount(self) -> None:
        self.query_one("#explorer-box").border_title = self._title
        raw = Path(self._initial).expanduser()
        if raw.is_dir():
            self.current_dir = raw.resolve()
            initial_name = ""
        else:
            parent = raw.parent if raw.parent.is_dir() else Path.cwd()
            self.current_dir = parent.resolve()
            initial_name = raw.name
        inp = self.query_one("#file-name-input", Input)
        inp.value = initial_name
        tbl = self.query_one("#file-list", DataTable)
        tbl.clear(columns=True)
        tbl.add_column("Name")
        self._browse(self.current_dir)
        self.set_focus(self.query_one("#file-list", DataTable))
        inp.cursor_position = len(inp.value)

    def _accept(self, path: Path) -> bool:
        return path.suffix.lower() in self.FILE_SUFFIXES.get(self._mode, set())

    def _browse(self, directory: Path) -> None:
        try:
            directory = directory.resolve()
        except OSError:
            return
        self.current_dir = directory
        self.query_one("#dir-label", Static).update(f" Directory: {directory}")
        tbl = self.query_one("#file-list", DataTable)
        tbl.clear()
        entries: list[tuple[str, Path]] = []
        try:
            for child in directory.iterdir():
                if child.name.startswith("."):
                    continue
                try:
                    if child.is_dir():
                        entries.append(("dir", child))
                    elif child.is_file() and self._accept(child):
                        entries.append(("file", child))
                except OSError:
                    continue
        except OSError as exc:
            self.query_one("#explorer-hint", Static).update(f"Cannot read directory: {exc}")
            return
        entries.sort(key=lambda e: (0 if e[0] == "dir" else 1, e[1].name.lower()))
        for kind, child in entries:
            label = Text(f"▸ {child.name}/", style="bold #4cc9f0") if kind == "dir" else Text(f"  {child.name}")
            tbl.add_row(label, key=str(child))
        if tbl.row_count:
            tbl.move_cursor(row=0, animate=False)
        tbl.focus()

    def _path_for_key(self, row_key) -> Path | None:
        if row_key is None or row_key.value is None:
            return None
        return Path(str(row_key.value))

    def _target_path(self) -> Path | None:
        txt = self.query_one("#file-name-input", Input).value.strip()
        if not txt:
            return None
        p = Path(txt).expanduser()
        return p if p.is_absolute() else self.current_dir / p

    def _confirm(self) -> None:
        p = self._target_path()
        if p is None:
            self.notify("Enter a file name or choose a file.", severity="warning")
            return
        if p.is_dir():
            self._browse(p)
            return
        allowed = self.FILE_SUFFIXES.get(self._mode, set())
        if allowed and p.suffix.lower() not in allowed:
            if self._mode == "save":
                p = p.with_suffix(".json")
            else:
                self.notify(f"Only {', '.join(sorted(allowed))} files are allowed.", severity="error")
                return
        self.dismiss(str(p))

    @on(DataTable.RowHighlighted, "#file-list")
    def _row_highlighted(self, event: DataTable.RowHighlighted) -> None:
        path = self._path_for_key(event.row_key)
        if path is not None and path.is_file():
            self.query_one("#file-name-input", Input).value = path.name

    @on(DataTable.RowSelected, "#file-list")
    def _row_selected(self, event: DataTable.RowSelected) -> None:
        path = self._path_for_key(event.row_key)
        if path is None:
            self.query_one("#file-name-input", Input).focus()
            return
        if path.is_dir():
            self._browse(path)
        else:
            self.query_one("#file-name-input", Input).value = path.name
            self._confirm()

    @on(Input.Submitted, "#file-name-input")
    def _submit(self) -> None:
        self._confirm()

    @on(Button.Pressed, "#dir-up")
    def _dir_up(self) -> None:
        self._browse(self.current_dir.parent)

    @on(Button.Pressed, "#file-confirm")
    def _confirm_button(self) -> None:
        self._confirm()

    @on(Button.Pressed, "#file-cancel")
    def _cancel(self) -> None:
        self.dismiss(None)

    def on_key(self, event) -> None:
        if event.key == "escape":
            event.stop()
            self.dismiss(None)
        elif event.key == "backspace" and isinstance(self.focused, DataTable):
            event.stop()
            event.prevent_default()
            self._browse(self.current_dir.parent)


class HelpScreen(ModalScreen[None]):
    DEFAULT_CSS = """
    HelpScreen {
        align: center middle;
        background: $background 70%;
    }
    #help-box {
        width: 94;
        height: auto;
        max-height: 90%;
        border: round $accent;
        background: $surface;
        padding: 1 2;
        overflow-y: auto;
        border-title-color: #f0f4ff;
        border-title-background: #2a364d;
        border-title-style: bold;
    }
    #help-box Static {
        height: auto;
    }
    #help-box Button {
        margin-top: 1;
    }
    """

    HELP_TEXT = """\
[b]QUICK START (all dimensions in mm)[/b]
1. Type directly into the tables on the left — there is always a blank row at the bottom.
   • As soon as you type anything in the bottom blank row, it becomes a real entry and a new blank row appears below it.
   • Length runs horizontally (→), Width vertically (↓). New rows default to Qty 1 and Price 0.
   • Lumber [b]Price[/b] is a plain number ONLY (no $, currency symbols, or unit text). Blank Price = 0.
   • Stock Qty can be unlimited: press [b]u[/b] on a Qty cell (or type `u` / `∞`).
2. Press [b]F5[/b] (or click [b]Optimize ▶[/b]). Use ↑/↓ in the Sheets list to step through layouts.

[b]EDITING THE TABLES[/b]
• Click a cell (or just start typing on a highlighted cell) to edit it. Enter / Tab moves across cells.
• Tab on the blank bottom row (or Shift+Tab on the first cell) moves focus to the next/previous control, so Tab never gets stuck on an empty row.
• Grain column: click or press [b]Space[/b] to cycle — / ↔ / ↕, or press [b]l[/b] (↔ length), [b]w[/b] (↕ width), [b]n[/b] (none).
• [b]Delete[/b] / Backspace clears a cell. [b]Ctrl+X[/b] (or Ctrl+Delete) deletes the whole row. [b]Esc[/b] cancels an edit in progress.
• [b]Ctrl+Z[/b] undoes edits (table cells, grain, row deletes, kerf/trim and dropdowns). [b]Ctrl+Y[/b] / [b]Ctrl+Shift+Z[/b] redoes.
• [b]Strict validation[/b]: NO rows are skipped. If any row is missing Label, Length (>0 mm), Width (>0 mm), a valid Qty, or has an invalid/negative/unit-bearing Price (or invalid text still in an open cell editor), Optimize stops with an error notification and input assertions — fill in or delete (Ctrl+X) the bad row and optimize again.
• [b]Lowest price[/b] goal (Settings → Goal): optimizes layout to minimize total lumber price (sum of board prices used). Total lumber Price is shown in the summary bar as a plain number (no units).
• Paste (Ctrl+V / terminal paste) a single value into a cell, or paste tab-separated rows straight from a spreadsheet starting at the cursor (Lumber columns: Label, Length, Width, Qty, Price, Grain; Part columns: Label, Length, Width, Qty, Grain).

[b]AXES & GRAIN DIRECTION[/b]
• [b]Length[/b] = horizontal (→, left to right). [b]Width[/b] = vertical (↓, top to bottom).
• Part grain [b]↔[/b] = grain along the part's length; [b]↕[/b] = grain along the part's width; [b]—[/b] = no grain requirement.
• Stock grain sets the board/sheet grain direction. Parts with a grain setting are rotated automatically to match it.
  When stock grain is [b]—[/b] (none), grain doesn't restrict part rotation.

[b]CUT MODES & DIAGRAMS[/b]
• [b]Guillotine[/b] (default): edge-to-edge cuts for table/track/panel saws; Cut Sequence gives numbered steps & offsets.
• [b]Preview cut lines in red[/b]: click or press ↑/↓ through the [b]Cut Sequence[/b] list to draw that step's cut line as a bright [b]red[/b] line on the diagram; press [b]Esc[/b] in the list to clear it.
  Moving through the cut sequence keeps focus right in the list.
• [b]Diagram pane navigation[/b]: the Diagram pane includes the [b]Sheets list[/b] (left), the diagram canvas, the [b]Cut Sequence / Parts on Sheet[/b] tabs, and the [b]list below[/b].
  The diagram canvas itself [b]never receives focus[/b] (Tab and arrow keys skip it). Keyboard flow:
  [b]Sheets list[/b] → [b]→ (Right)[/b] → [b]Cut Sequence / Parts on Sheet tab bar[/b] → [b]↓ (Down)[/b] → [b]list below[/b].
  On the tab bar: [b]← / →[/b] switches between tabs; [b]←[/b] on the first tab returns to the Sheets list.
  In the list below: [b]↑[/b] from the first row returns to the tab bar, and [b]←[/b] returns to the Sheets list.
  [b]Tab[/b] / [b]Shift+Tab[/b] also move through Sheets list → tab bar → list below (skipping the canvas).
• [b]Cut coordinates[/b]: while a red cut line is shown, the readout below the Cut Sequence shows its [b]Global[/b] coordinates (mm from sheet top-left origin 0,0: cut X or Y position and both line endpoints) AND its [b]Local[/b] coordinates (mm from the cut subpanel/workpiece's own top-left corner 0,0), plus the workpiece's global origin and size.
• [b]Parts on Sheet tab[/b]: highlight or click a row (or press ↑/↓ in the parts table) to draw a bright [b]gold frame[/b] around that part on the diagram and show ALL its coordinates in the [b]global coordinate system[/b] (top-left X,Y from sheet 0,0, bottom-right X,Y, X/Y spans, size and center, all in mm). Press [b]Esc[/b] in the parts table to clear the part highlight. Cut and part highlights never appear together.
• [b]Nesting (CNC)[/b]: MaxRects packing (non-guillotine); use the Parts on Sheet coordinates and gold part highlight.
• [b]Kerf[/b] = saw blade thickness (mm) removed per cut. [b]Trim[/b] = margin (mm) trimmed off each stock edge.
  Both live in the [b]Settings[/b] pane (bottom of the left column); press [b]Alt+4[/b] and [b]Tab[/b] to move from Kerf → Trim → Cut mode → Goal → Effort. Both kerf and trim draw in solid [b]black[/b].
  With Trim > 0, the first four Cut Sequence steps are the edge-trim cuts (top, bottom, left, right).
• Saw kerf is drawn as one uniform thin black channel on every cut joint (never doubled or randomly missing).
• [b]Offcuts[/b] (leftover uncut lumber) are drawn in a warm wood/lumber background color with their mm sizes.
• Diagrams have [b]no drawn borders[/b] around parts — touching pieces get contrasting colors.
• Diagrams always show the [b]full sheet at true aspect ratio[/b], with partial length ticks on top and partial width ticks on the left.
  Press [b]Alt+5[/b] to toggle stretch-to-fill scaling.
• Changing settings or running Optimize keeps focus right where you are (Kerf/Trim field, dropdown, or table cell).

[b]PANE & DIAGRAM HOTKEYS (Alt only)[/b]
  Alt+1   Lumber table (first cell)    Alt+2   Parts table (first cell)
  Alt+3   Diagram pane (sheets list)   Alt+4   Settings pane (Kerf field)
  Alt+5   Toggle diagram true aspect / stretch
  These work from anywhere — even while editing a cell — and bring the target pane into view if hidden.

[b]SHORTCUTS[/b]
  F5 / Ctrl+R  Optimize       F2  Cycle panes (split/results/input)   Ctrl+D  Demo
  Ctrl+Z       Undo           Ctrl+Y / Ctrl+Shift+Z  Redo
  Ctrl+S       Save project   Ctrl+O  Load project JSON         Ctrl+E  Export report (.txt / .csv)
  Ctrl+X       Delete table row (when table focused)            Ctrl+Q  Quit (works everywhere)
  ? / F1       This help (Esc closes)

[b]OPEN FILE & FILE EXPLORER[/b]
• Plain startup is a blank project; use --load FILE.json or Ctrl+O to open a saved project.
• The [b]Open:[/b] line at the top prints the current project file path (or (unsaved project)), plus • unsaved changes after edits.
• Opening a file makes [b]Ctrl+S[/b] default to overwriting that same file.
• Each open file has its own hash-named autosave in ~/.local/share/cutlist-tui/<hash>.json:
  edits update it immediately, reopening the file restores unsaved changes, and Ctrl+S clears it.
• Save / Load / Export open a file explorer: ↑/↓ browse, Enter opens a folder or picks a file,
  Backspace (or ↑ Parent) goes up, Tab reaches the Filename field (full or relative paths work).
  Project files are [b].json only[/b]; saving adds .json automatically if omitted. Esc cancels.
"""

    def compose(self) -> ComposeResult:
        with Vertical(id="help-box"):
            yield Static(self.HELP_TEXT, id="help-text")
            yield Button("Close (Esc)", id="help-close", variant="primary", compact=True)

    def on_mount(self) -> None:
        self.query_one("#help-box").border_title = f"CutList Optimizer v{__version__} — Help"

    def on_key(self, event) -> None:
        if event.key in ("escape", "f1", "question_mark"):
            self.dismiss(None)

    @on(Button.Pressed, "#help-close")
    def _close(self) -> None:
        self.dismiss(None)


class CutListApp(App[None]):
    TITLE = "CutList Optimizer"
    SUB_TITLE = "mm · grain-matched cutting layouts"

    BINDINGS = [
        Binding("f5", "optimize", "Optimize"),
        Binding("ctrl+r", "optimize", "Optimize", show=False),
        Binding("f2", "toggle_wide", "Panes"),
        # Alt-only pane/diagram hotkeys (priority so they work inside Inputs/editors too).
        Binding("alt+1", "focus_lumber", "Lumber", key_display="Alt+1", priority=True),
        Binding("alt+2", "focus_parts", "Parts", key_display="Alt+2", priority=True),
        Binding("alt+3", "focus_diagram", "Diagram", key_display="Alt+3", priority=True),
        Binding("alt+4", "focus_settings", "Settings", key_display="Alt+4", priority=True),
        Binding("alt+5", "toggle_aspect", "Aspect", key_display="Alt+5", priority=True),
        Binding("ctrl+z", "undo", "Undo", key_display="Ctrl+Z", priority=True),
        Binding("ctrl+y", "redo", "Redo", show=False, priority=True),
        Binding("ctrl+shift+z", "redo", "Redo", show=False, priority=True),
        Binding("ctrl+Z", "redo", "Redo", show=False, priority=True),
        Binding("ctrl+d", "load_demo", "Demo"),
        Binding("ctrl+s", "save_project", "Save", show=False),
        Binding("ctrl+o", "load_project", "Load", show=False),
        Binding("ctrl+e", "export_report", "Export", show=False),
        Binding("f1", "help", "Help"),
        Binding("question_mark", "help", "Help", show=False),
        Binding("ctrl+q", "quit_app", "Quit", priority=True),
    ]

    DEFAULT_CSS = """
    Screen {
        layout: vertical;
        background: #161a22;
        overflow: hidden;
    }
    #open-file-bar {
        height: 1;
        width: 100%;
        background: #232c3d;
        color: #f0f4ff;
        padding: 0 1;
    }
    #main-split {
        height: 1fr;
        width: 100%;
        overflow: hidden;
    }
    #input-panel {
        width: 68;
        height: 100%;
        background: #1b202b;
        overflow: hidden;
        padding: 0;
    }
    CutListApp.hide-results #input-panel {
        width: 1fr;
    }
    .sec-caption {
        height: 1;
        color: #f0f4ff;
        text-style: bold;
        padding: 0 1;
    }
    #stock-caption {
        background: #274b63;
    }
    #part-caption {
        background: #4a3559;
    }
    .sec-hint {
        height: 1;
        color: #94a3bd;
        background: #1b202b;
        padding: 0 1;
    }
    #stock-table, #part-table {
        height: 1fr;
        min-height: 4;
        margin: 0;
        border: none;
    }
    VerticalScroll, DataTable, #cut-list, HorizontalScroll {
        scrollbar-color: #4a5568;
        scrollbar-color-hover: #6b7a90;
        scrollbar-color-active: #4cc9f0;
        scrollbar-background: #1c212b;
    }
    EditableTable {
        scrollbar-size: 1 1;
    }
    #results-panel {
        width: 1fr;
        height: 100%;
        background: #161a22;
    }
    #summary-bar {
        height: auto;
        max-height: 4;
        padding: 0 1;
        background: #232e42;
    }
    #diagram-pane {
        height: 1fr;
        width: 100%;
        border: round #4a5d78;
        background: #161a22;
        border-title-color: #f0f4ff;
        border-title-background: #26334a;
        border-title-style: bold;
        border-title-align: left;
        border-subtitle-color: #9fd3ff;
        border-subtitle-background: #26334a;
        border-subtitle-align: right;
    }
    #diagram-pane:focus-within {
        border: round #4cc9f0;
        border-title-background: #24435c;
    }
    #results-body {
        height: 1fr;
        width: 100%;
    }
    #sheet-list-col {
        width: 24;
        height: 100%;
        background: #202838;
    }
    #sheet-table {
        height: 1fr;
        border: none;
        background: #202838;
    }
    #sheet-table > .datatable--header {
        background: #2a364d;
        color: #e0e8f8;
        text-style: bold;
    }
    #sheet-detail-col {
        width: 1fr;
        height: 100%;
        background: #161a22;
    }
    #sheet-header {
        height: 1;
        padding: 0 1;
        text-style: bold;
        background: #2c3a55;
        color: #f2f6ff;
    }
    #diagram {
        height: 1fr;
        min-height: 6;
        border: none;
        background: #161a22;
    }
    #detail-tabs {
        height: 13;
        border: none;
    }
    #detail-tabs TabPane {
        padding: 0;
    }
    #cut-prep {
        height: auto;
        max-height: 3;
        width: 100%;
        padding: 0 1;
        background: #232b3b;
        color: #ffd166;
    }
    #cut-list {
        height: 1fr;
        width: 100%;
        border: none;
        background: #1a202c;
        padding: 0;
        scrollbar-size: 1 1;
        overflow-x: hidden;
    }
    #cut-list:focus {
        border: none;
        background: #1a202c;
    }
    #cut-list > .option-list--option {
        padding: 0 1;
        color: #e6edf7;
    }
    #cut-list > .option-list--option-highlighted,
    #cut-list:focus > .option-list--option-highlighted {
        background: #4d2129;
        color: #ffffff;
        text-style: none;
    }
    #cut-coords {
        height: 3;
        width: 100%;
        padding: 0 1;
        background: #241f2b;
        color: #ff8080;
        overflow: hidden hidden;
    }
    #cut-hint {
        height: 1;
        width: 100%;
        padding: 0 1;
        background: #232b3b;
        color: #9fb0c8;
    }
    #part-coords {
        height: 5;
        width: 100%;
        padding: 0 1;
        background: #26291e;
        color: #ffe600;
        overflow: hidden hidden;
    }
    #placed-table {
        height: 1fr;
        border: none;
        background: #1a202c;
    }
    #settings-pane {
        height: auto;
        margin: 0;
        padding: 1 1;
        border: round #4a5d78;
        background: #1e2533;
        border-title-color: #f0f4ff;
        border-title-background: #26334a;
        border-title-style: bold;
    }
    #settings-pane:focus-within {
        border: round #4cc9f0;
        border-title-background: #24435c;
    }
    #settings-grid {
        height: 5;
        width: 100%;
        grid-size: 2 3;
        grid-columns: 1fr 1fr;
        grid-rows: 1 1 1;
        grid-gutter: 1 2;
    }
    .setting-cell {
        height: 1;
        width: 100%;
        align: left middle;
        padding: 0 1;
    }
    .setting-cell Label {
        height: 1;
        width: 11;
        margin: 0;
        padding: 0;
        color: #d4deef;
        content-align: left middle;
    }
    #settings-pane Input {
        height: 1;
        width: 1fr;
        margin: 0 1 0 0;
        border: none;
        background: #34425e;
        color: #ffffff;
        padding: 0 1;
    }
    #settings-pane Input:focus {
        border: none;
        background: #48608c;
    }
    #settings-pane Select {
        height: 1;
        width: 1fr;
        margin: 0;
        border: none;
        padding: 0;
        background: #34425e;
    }
    #settings-pane Select > SelectCurrent {
        height: 1;
        border: none;
        padding: 0 1;
        background: #34425e;
    }
    #settings-pane Select:focus {
        border: none;
        background: #48608c;
    }
    #settings-pane Select:focus > SelectCurrent {
        background: #48608c;
        color: #ffffff;
    }
    #settings-pane Select:focus > SelectCurrent > Static#label {
        color: #ffffff;
    }
    #optimize-btn {
        height: 1;
        min-width: 14;
        width: 1fr;
        margin: 0;
        border: none;
    }
    .hidden {
        display: none;
    }
    CutListApp.hide-input #input-panel {
        display: none;
    }
    CutListApp.hide-results #results-panel {
        display: none;
    }
    """

    def __init__(self, initial_project: str | None = None, demo: bool = False, use_autosave: bool = True) -> None:
        super().__init__()
        self.stocks: list[Stock] = []
        self.parts: list[Part] = []
        self.settings = Settings(unit=MM)
        self.settings.unit = MM
        self.solution: Solution | None = None
        self.selected_sheet_pos: int = 0
        self._refreshing_tables = False
        self._initial_project = initial_project
        self._start_demo = demo
        self._use_autosave = use_autosave
        self._dirty = False
        self._startup_restored_autosave = False
        self._pane_state = "auto"  # auto | both | results | input
        self._narrow = False
        self._undo_stack: list[dict] = []
        self._redo_stack: list[dict] = []
        self._restoring_undo = False
        self._kerf_before_focus: str | None = None
        self._trim_before_focus: str | None = None
        self._settings_focus_pushed: set[str] = set()
        self._suppress_settings_values: dict[str, str] = {}
        self._selected_cut_index: int | None = None
        self._prev_marked_cut: int | None = None
        self._last_cut_source: int | None = None
        self._syncing_cut_list = False
        self._selected_part_index: int | None = None
        self.last_validation_errors: list[str] = []
        self.project_path: Path | None = None

    # ------------------------------------------------------------------ layout

    def compose(self) -> ComposeResult:
        yield Header(show_clock=False)
        yield Static("", id="open-file-bar")
        with Horizontal(id="main-split"):
            with Vertical(id="input-panel"):
                yield Static("", id="stock-caption", classes="sec-caption")
                yield EditableTable(
                    kind="stock",
                    get_items=lambda: self.stocks,
                    on_items_changed=self._on_stock_items_changed,
                    on_before_change=self._push_undo,
                    id="stock-table",
                )
                yield Static(
                    "Price: plain number · Qty u=∞ · Grain Space/l/w · Ctrl+X del",
                    id="stock-hint",
                    classes="sec-hint",
                )

                yield Static("", id="part-caption", classes="sec-caption")
                yield EditableTable(
                    kind="part",
                    get_items=lambda: self.parts,
                    on_items_changed=self._on_part_items_changed,
                    on_before_change=self._push_undo,
                    id="part-table",
                )
                yield Static(
                    "Type below to add · Enter next · Del clear · Ctrl+X del · Ctrl+Z undo",
                    id="part-hint",
                    classes="sec-hint",
                )

                with Vertical(id="settings-pane"):
                    with Grid(id="settings-grid"):
                        with Horizontal(classes="setting-cell"):
                            yield Label("Kerf (mm)")
                            yield Input(value="3", id="kerf-input")
                        with Horizontal(classes="setting-cell"):
                            yield Label("Trim (mm)")
                            yield Input(value="0", id="trim-input")
                        with Horizontal(classes="setting-cell"):
                            yield Label("Cut mode")
                            yield Select(
                                [("Guillotine cuts", "guillotine"), ("Nesting (CNC)", "nest")],
                                value="guillotine",
                                allow_blank=False,
                                compact=True,
                                id="mode-select",
                            )
                        with Horizontal(classes="setting-cell"):
                            yield Label("Goal")
                            yield Select(
                                [
                                    ("Least waste", "waste"),
                                    ("Fewest sheets", "sheets"),
                                    ("Lowest price", "price"),
                                ],
                                value="waste",
                                allow_blank=False,
                                compact=True,
                                id="opt-select",
                            )
                        with Horizontal(classes="setting-cell"):
                            yield Label("Effort")
                            yield Select(
                                [("Fast solve", "fast"), ("Balanced solve", "balanced"), ("Thorough solve", "thorough")],
                                value="balanced",
                                allow_blank=False,
                                compact=True,
                                id="effort-select",
                            )
                        with Horizontal(classes="setting-cell"):
                            yield Button("Optimize ▶ (F5)", id="optimize-btn", variant="success", compact=True)

            with Vertical(id="results-panel"):
                yield Static("", id="summary-bar")
                with Vertical(id="diagram-pane"):
                    with Horizontal(id="results-body"):
                        with Vertical(id="sheet-list-col"):
                            yield DataTable(id="sheet-table", cursor_type="row", show_header=True)
                        with Vertical(id="sheet-detail-col"):
                            yield Static("", id="sheet-header")
                            yield CutDiagram(id="diagram")
                            with TabbedContent(id="detail-tabs"):
                                with TabPane("Cut Sequence", id="tab-cuts"):
                                    yield Static("", id="cut-prep")
                                    yield OptionList(id="cut-list")
                                    yield Static("", id="cut-coords")
                                    yield Static("", id="cut-hint")
                                with TabPane("Parts on Sheet", id="tab-sheet-parts"):
                                    yield Static("", id="part-coords")
                                    yield DataTable(id="placed-table", cursor_type="row")

        yield Footer()

    def on_mount(self) -> None:
        self._init_tables()
        self.settings.unit = MM
        self.query_one("#settings-pane").border_title = "Settings (mm) · Alt+4"
        self.query_one("#diagram-pane").border_title = "Diagram pane · Alt+3"
        self._sync_pane_subtitle()

        if self._initial_project:
            self._load_project_from_path(Path(self._initial_project), silent=False)
        elif self._start_demo:
            self.stocks, self.parts, self.settings = make_demo()
            self.settings.unit = MM
        # Plain startup (no --load / --demo) is always a blank project.

        self.settings.unit = MM
        self._narrow = self.size.width < 118
        self._apply_pane_state()
        self._sync_settings_widgets()
        self._kerf_before_focus = self.query_one("#kerf-input", Input).value
        self._trim_before_focus = self.query_one("#trim-input", Input).value
        self._refresh_input_tables()
        self._update_summary_bar()
        self._update_open_file()
        self._update_sheet_views()
        # Startup/demo data loads are the baseline — start clean with an empty undo history.
        self._undo_stack.clear()
        self._redo_stack.clear()

        st_tbl = self.query_one("#stock-table", EditableTable)
        self.set_focus(st_tbl)
        st_tbl.move_cursor(row=0, column=0, animate=False, scroll=False)
        self._apply_pane_state()
        if self.stocks and self.parts:
            self.action_optimize()
        self.call_after_refresh(self._clear_initial_dirty)

    def _clear_initial_dirty(self) -> None:
        # Startup table/optimize events mark the session dirty; keep the dirty flag
        # only if an unsaved per-file autosave was restored on load.
        self._dirty = self._startup_restored_autosave
        self._update_summary_bar()
        self._update_open_file()

    def on_unmount(self) -> None:
        self._autosave()

    # ------------------------------------------------------------- table setup

    def _init_tables(self) -> None:
        sh_tbl = self.query_one("#sheet-table", DataTable)
        sh_tbl.clear(columns=True)
        sh_tbl.add_column("Sheet", width=19)

        cut_prep = self.query_one("#cut-prep", Static)
        cut_prep.update("")
        cut_prep.display = False
        cut_list = self.query_one("#cut-list", OptionList)
        self._syncing_cut_list = True
        cut_list.clear_options()
        self.call_after_refresh(self._end_cut_list_sync)
        self._update_cut_hint()

        pl_tbl = self.query_one("#placed-table", DataTable)
        pl_tbl.clear(columns=True)
        pl_tbl.add_columns("Part", "Size (W×H)", "X (from left)", "Y (from top)", "Rotated", "Grain")
        part_coords = self.query_one("#part-coords", Static)
        part_coords.update(self._part_idle_text())

    def _refresh_input_tables(self) -> None:
        self.query_one("#stock-table", EditableTable).reload()
        self.query_one("#part-table", EditableTable).reload()
        self._update_input_captions()

    def _update_input_captions(self) -> None:
        n_stocks = sum(1 for s in self.stocks if s.length > 0 and s.width > 0)
        n_parts = sum(p.quantity for p in self.parts if p.length > 0 and p.width > 0)
        self.query_one("#stock-caption", Static).update(
            f"Lumber / Stock (mm)  ·  {n_stocks} size{'s' if n_stocks != 1 else ''}  [Alt+1]"
        )
        self.query_one("#part-caption", Static).update(
            f"Parts / Pieces (mm)  ·  {n_parts} piece{'s' if n_parts != 1 else ''}  [Alt+2]"
        )

    def _on_stock_items_changed(self) -> None:
        self._update_input_captions()
        self._mark_dirty()

    def _on_part_items_changed(self) -> None:
        self._update_input_captions()
        self._mark_dirty()

    # --------------------------------------------------------------- autosave

    def _project_dict(self) -> dict:
        self.settings.unit = MM
        return {
            "version": 1,
            "stocks": [s.to_dict() for s in self.stocks],
            "parts": [p.to_dict() for p in self.parts],
            "settings": self.settings.to_dict(),
        }

    def _apply_project_dict(self, data: dict) -> None:
        self.stocks = [Stock.from_dict(d) for d in data.get("stocks", [])]
        self.parts = [Part.from_dict(d) for d in data.get("parts", [])]
        self.settings = Settings.from_dict(data.get("settings", {}))
        self.settings.unit = MM
        self.solution = None

    def _autosave(self) -> None:
        """Update the hash-named autosave for the currently open project file."""
        if not self._use_autosave or self.project_path is None or not self._dirty:
            return
        try:
            target = autosave_path_for(self.project_path)
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(json.dumps(self._project_dict(), indent=2), encoding="utf-8")
        except Exception:
            pass

    def _apply_autosave_for(self, p: Path) -> bool:
        """Restore the per-file autosave if it exists and is newer than the file on disk."""
        if not self._use_autosave:
            return False
        auto = autosave_path_for(p)
        if not auto.exists():
            return False
        try:
            auto_data = json.loads(auto.read_text(encoding="utf-8"))
            if p.exists():
                if auto.stat().st_mtime < p.stat().st_mtime:
                    return False
                disk_data = json.loads(p.read_text(encoding="utf-8"))
                if auto_data == disk_data:
                    return False  # autosave matches the saved file — nothing unsaved
            self._apply_project_dict(auto_data)
            return True
        except Exception:
            return False

    def _mark_dirty(self) -> None:
        self._dirty = True
        if self.is_mounted:
            self._update_summary_bar()
            self._update_open_file()
        self._autosave()

    # ------------------------------------------------------------ settings UI

    def _sync_settings_widgets(self) -> None:
        self.settings.unit = MM
        self._suppress_settings_values = {
            "kerf-input": format_length(self.settings.kerf, MM),
            "trim-input": format_length(self.settings.trim, MM),
        }
        self.query_one("#kerf-input", Input).value = self._suppress_settings_values["kerf-input"]
        self.query_one("#trim-input", Input).value = self._suppress_settings_values["trim-input"]
        self.query_one("#mode-select", Select).value = self.settings.cut_mode
        self.query_one("#opt-select", Select).value = self.settings.optimize_for
        self.query_one("#effort-select", Select).value = self.settings.effort

    def _read_settings_from_inputs(self) -> None:
        self.settings.unit = MM
        kerf_txt = self.query_one("#kerf-input", Input).value
        trim_txt = self.query_one("#trim-input", Input).value
        kerf: float | None = None
        trim: float | None = None
        errs: list[str] = []
        try:
            kerf = parse_mm(kerf_txt)
            if kerf < 0:
                raise ValueError("Kerf cannot be negative")
        except ValueError as exc:
            errs.append(f"Settings (Kerf mm): invalid value {kerf_txt!r} ({exc})")
        try:
            trim = parse_mm(trim_txt)
            if trim < 0:
                raise ValueError("Trim cannot be negative")
        except ValueError as exc:
            errs.append(f"Settings (Trim mm): invalid value {trim_txt!r} ({exc})")
        if errs:
            raise ValueError("\n".join(errs))
        assert kerf is not None and trim is not None and kerf >= 0 and trim >= 0
        self.settings.kerf = kerf
        self.settings.trim = trim
        self.settings.cut_mode = str(self.query_one("#mode-select", Select).value)
        self.settings.optimize_for = str(self.query_one("#opt-select", Select).value)
        self.settings.effort = str(self.query_one("#effort-select", Select).value)

    @on(Select.Changed, "#mode-select")
    @on(Select.Changed, "#opt-select")
    @on(Select.Changed, "#effort-select")
    def _setting_select_changed(self, event: Select.Changed) -> None:
        if self._restoring_undo:
            return
        sel = event.select
        cur_val = str(sel.value)
        if (
            (sel.id == "mode-select" and cur_val == self.settings.cut_mode)
            or (sel.id == "opt-select" and cur_val == self.settings.optimize_for)
            or (sel.id == "effort-select" and cur_val == self.settings.effort)
        ):
            return  # programmatic sync to the value already in settings
        self._push_undo()
        try:
            self._read_settings_from_inputs()
        except ValueError:
            pass
        self._mark_dirty()

    def on_focus(self, event: events.Focus) -> None:
        wid = event.widget.id or ""
        if wid not in ("kerf-input", "trim-input"):
            return
        self._settings_focus_pushed.discard(wid)
        self._suppress_settings_values.clear()
        if wid == "kerf-input":
            self._kerf_before_focus = event.widget.value
        elif wid == "trim-input":
            self._trim_before_focus = event.widget.value

    @on(Input.Changed, "#kerf-input")
    @on(Input.Changed, "#trim-input")
    def _kerf_trim_changed(self, event: Input.Changed) -> None:
        if self._restoring_undo:
            return
        if event.value != event.input.value:
            return  # stale coalesced change event
        wid = event.input.id or ""
        if self._suppress_settings_values.get(wid) == event.value:
            self._suppress_settings_values.pop(wid, None)
            return  # programmatic sync to the current setting
        self._suppress_settings_values.clear()
        if wid not in self._settings_focus_pushed:
            snap = self._snapshot_state()
            if wid == "kerf-input" and self._kerf_before_focus is not None:
                snap["kerf_text"] = self._kerf_before_focus
            elif wid == "trim-input" and self._trim_before_focus is not None:
                snap["trim_text"] = self._trim_before_focus
            if not self._undo_stack or self._undo_stack[-1] != snap:
                self._undo_stack.append(snap)
                if len(self._undo_stack) > 200:
                    del self._undo_stack[0]
                self._redo_stack.clear()
            self._settings_focus_pushed.add(wid)
        self._read_or_ignore_settings()
        self._mark_dirty()

    @on(Input.Submitted, "#kerf-input")
    @on(Input.Submitted, "#trim-input")
    def _submit_settings_input(self) -> None:
        self.action_optimize()

    # -------------------------------------------------------------- optimize

    @on(Button.Pressed, "#optimize-btn")
    def _optimize_button_pressed(self) -> None:
        self.action_optimize()

    def action_optimize(self) -> None:
        errors: list[str] = []
        for tbl in self.query(EditableTable):
            # Capture invalid raw text still sitting in an open editor BEFORE closing it.
            errors.extend(tbl.editor_only_errors())
            if tbl._editing_coord is not None:
                editor_focused = self.focused is tbl._editor
                tbl.finish_editor(move=None, focus_table=editor_focused)

        try:
            self._read_settings_from_inputs()
        except ValueError as exc:
            errors.extend(str(exc).split("\n"))

        # Strict field assertions: incomplete or invalid rows are NEVER skipped.
        # FieldValidationError inherits from both AssertionError and ValueError.
        try:
            validate_inputs(self.stocks, self.parts, self.settings)
        except FieldValidationError as exc:
            errors.extend(exc.errors)

        self.last_validation_errors = list(errors)
        if errors:
            shown = errors[:10]
            extra = len(errors) - len(shown)
            body = "\n".join(f"• {e.lstrip('• ')}" for e in shown)
            if extra > 0:
                body += f"\n… and {extra} more error(s)"
            self.notify(body, title=f"Invalid fields ({len(errors)} error{'s' if len(errors) != 1 else ''})", severity="error", timeout=12)
            self.bell()
            # Keep focus exactly where the user was working; never switch panes.
            self._autosave()
            return

        assert not self.last_validation_errors
        valid_stocks = self.stocks
        valid_parts = self.parts

        btn = self.query_one("#optimize-btn", Button)
        btn.disabled = True
        btn.label = "Optimizing…"
        self.query_one("#summary-bar", Static).update(Text("Optimizing layouts…", style="bold #4cc9f0"))
        self._autosave()

        stocks_copy = [Stock.from_dict(s.to_dict()) for s in valid_stocks]
        parts_copy = [Part.from_dict(p.to_dict()) for p in valid_parts]
        settings_copy = Settings.from_dict(self.settings.to_dict())
        settings_copy.unit = MM

        self.run_worker(
            lambda: self._optimize_thread(stocks_copy, parts_copy, settings_copy),
            thread=True,
            exclusive=True,
            group="optimize",
            exit_on_error=False,
        )

    def _optimize_thread(self, stocks: list[Stock], parts: list[Part], settings: Settings) -> None:
        try:
            sol = optimize(stocks, parts, settings)
            self.call_from_thread(self._on_optimized, sol, None)
        except Exception as exc:  # pragma: no cover - safety net for UI
            self.call_from_thread(self._on_optimized, None, str(exc))

    def _on_optimized(self, sol: Solution | None, error: str | None) -> None:
        btn = self.query_one("#optimize-btn", Button)
        btn.disabled = False
        btn.label = "Optimize ▶ (F5)"

        if error is not None or sol is None:
            self.notify(error or "Optimization failed", title="Optimizer error", severity="error")
            self._update_summary_bar()
            return

        # Never steal focus or switch visible panes when optimization finishes:
        # the user may be typing in Kerf/Trim, a Select dropdown, or a table cell.
        self.solution = sol
        self.selected_sheet_pos = 0
        self._selected_cut_index = None
        self._dirty = False
        self._refresh_sheet_tables()
        self._update_summary_bar()
        self._update_sheet_views()
        self._autosave()

        if sol.unplaced_count > 0:
            self.notify(
                f"{sol.unplaced_count} part(s) could not be placed with the available stock.",
                title="Stock shortage",
                severity="warning",
            )

    # ------------------------------------------------------- open file display

    def _update_open_file(self) -> None:
        if not self.is_mounted:
            return
        bar = self.query_one("#open-file-bar", Static)
        t = Text()
        t.append("Open: ", style="bold #4cc9f0")
        if self.project_path is None:
            t.append("(unsaved project)", style="#94a3bd")
        else:
            path_str = str(self.project_path)
            max_len = max(20, self.size.width - 44)
            if len(path_str) > max_len:
                path_str = "…" + path_str[-(max_len - 1):]
            t.append(path_str, style="bold #f0f4ff")
        if self._dirty:
            t.append("  • unsaved changes", style="bold #ffb86c")
        t.append("   Ctrl+O: open  ·  Ctrl+S: save", style="#8492ab")
        bar.update(t)

    # --------------------------------------------------------- results view

    def _update_summary_bar(self) -> None:
        bar = self.query_one("#summary-bar", Static)
        t = Text()
        if self.solution is None:
            t.append("Ready (mm). ", style="bold #4cc9f0")
            t.append("Type stock & parts into the tables (blank bottom row adds new entries), or ", style="#c8d0e0")
            t.append("Ctrl+D", style="bold #ffd166")
            t.append(" for demo, then ", style="#c8d0e0")
            t.append("F5", style="bold #80ed99")
            t.append(" to optimize.", style="#c8d0e0")
            if self.stocks or self.parts:
                t.append("  [unoptimized]", style="#8492ab")
            bar.update(t)
            return

        sol = self.solution
        t.append(f"{len(sol.sheets)} sheet(s) used", style="bold #80ed99")
        breakdown = ", ".join(f"{cnt}× {st.label or 'Stock'}" for (st, cnt) in sol.sheets_by_stock())
        if breakdown:
            t.append(f"  ({breakdown})", style="#c8d0e0")
        t.append("\n")
        t.append(f"Utilization {sol.utilization * 100:.1f}%", style="bold #ffd166")
        t.append(f"   Price {format_price(sol.total_price)}", style="bold #80ed99")
        t.append(f"   Placed {sol.placed_count}", style="#c8d0e0")
        if sol.cut_mode == "guillotine":
            t.append(f"   Cuts {sol.total_cuts}", style="#c8d0e0")
        t.append(f"   ({sol.runs} layouts in {sol.elapsed_ms:.0f} ms)", style="#8492ab")
        if sol.unplaced_count:
            t.append(f"\n⚠ {sol.unplaced_count} part(s) UNPLACED:", style="bold #ff6b6b")
            details = ", ".join(f"{p.label or 'Part'} ×{q}" for (p, q) in sol.unplaced)
            t.append(" " + details, style="#ff9f9f")
        elif self._dirty:
            t.append("   • inputs changed — press F5 to re-run", style="#ffb86c")
        bar.update(t)

    def _refresh_sheet_tables(self) -> None:
        sh_tbl = self.query_one("#sheet-table", DataTable)
        self._refreshing_tables = True
        try:
            sh_tbl.clear()
            if self.solution:
                for pos, sp in enumerate(self.solution.sheets):
                    raw_lbl = sp.stock.label or format_size(sp.stock.length, sp.stock.width, MM)
                    lbl = raw_lbl if len(raw_lbl) <= 17 else raw_lbl[:16] + "…"
                    sh_tbl.add_row(f"{sp.index}. {lbl}", key=str(pos))
            if sh_tbl.row_count > 0:
                sh_tbl.move_cursor(row=0, column=0, animate=False, scroll=False)
        finally:
            self._refreshing_tables = False

    def _results_views_ready(self) -> bool:
        """True while all results-pane widgets exist (ignores late messages during teardown)."""
        if not self.is_running:
            return False
        try:
            n = sum(
                1
                for _ in self.query(
                    "#detail-tabs, #diagram, #cut-list, #placed-table, "
                    "#cut-coords, #cut-hint, #part-coords, #sheet-table"
                )
            )
            return n == 8
        except Exception:
            return False

    @on(DataTable.RowHighlighted, "#sheet-table")
    def _sheet_highlighted(self, event: DataTable.RowHighlighted) -> None:
        if (
            not self._results_views_ready()
            or self._refreshing_tables
            or not self.solution
            or event.row_key is None
            or event.row_key.value is None
        ):
            return
        pos = int(str(event.row_key.value))
        if pos != self.selected_sheet_pos or self.query_one("#diagram", CutDiagram).sheet is None:
            self.selected_sheet_pos = pos
            self._selected_cut_index = None
            self._update_sheet_views()

    def _update_sheet_views(self) -> None:
        u = "mm"
        diagram = self.query_one("#diagram", CutDiagram)
        header = self.query_one("#sheet-header", Static)

        cut_prep = self.query_one("#cut-prep", Static)
        cut_list = self.query_one("#cut-list", OptionList)
        pl_tbl = self.query_one("#placed-table", DataTable)

        if not self.solution or not self.solution.sheets:
            self._selected_cut_index = None
            self._selected_part_index = None
            self._prev_marked_cut = None
            self._last_cut_source = None
            diagram.set_sheet(None, MM, kerf=self.settings.kerf, trim=self.settings.trim)
            diagram.set_cut_highlight(None)
            diagram.set_part_highlight(None)
            header.update("No layout generated yet — press F5 to optimize")
            cut_prep.update("")
            cut_prep.display = False
            self._syncing_cut_list = True
            cut_list.clear_options()
            cut_list.highlighted = None
            self.call_after_refresh(self._end_cut_list_sync)
            self._update_cut_hint()
            self._update_part_coords()
            self._refreshing_tables = True
            try:
                pl_tbl.clear()
            finally:
                self._refreshing_tables = False
            return

        pos = max(0, min(self.selected_sheet_pos, len(self.solution.sheets) - 1))
        self.selected_sheet_pos = pos
        sp = self.solution.sheets[pos]
        if self._last_cut_source != id(sp):
            self._last_cut_source = id(sp)
            self._selected_cut_index = None
            self._selected_part_index = None
            self._prev_marked_cut = None

        diagram.set_sheet(sp, MM, kerf=self.settings.kerf, trim=self.settings.trim)
        gsym = {Grain.NONE: "none", Grain.LENGTH: "↔ len", Grain.WIDTH: "↕ wid"}[sp.stock.grain]
        mode_tag = " [CNC]" if self.solution.cut_mode == "nest" else ""
        header.update(
            f"Sheet {sp.index}/{len(self.solution.sheets)}: {sp.stock.label or 'Stock'} "
            f"{format_size(sp.stock.length, sp.stock.width, MM)} {u} • {sp.utilization * 100:.0f}% • Grain {gsym}{mode_tag}"
        )

        self._refreshing_tables = True
        try:
            pl_tbl.clear()
            if self.solution.cut_mode == "guillotine" and self.settings.trim > 0:
                cut_prep.update(
                    f"Prep: cuts 1–4 trim {format_length(self.settings.trim, MM)} mm off top, bottom, "
                    f"left & right edges → Blank {format_length(sp.usable_w, MM)}×{format_length(sp.usable_h, MM)} mm"
                )
                cut_prep.display = True
            elif self.solution.cut_mode != "guillotine":
                cut_prep.update(
                    "Nesting (CNC) mode: non-guillotine layout. Use 'Parts on Sheet' for exact X/Y mm positions."
                )
                cut_prep.display = True
            else:
                cut_prep.update("")
                cut_prep.display = False

            cuts = sp.cuts if self.solution.cut_mode == "guillotine" else []
            tabs = self.query_one("#detail-tabs", TabbedContent)
            on_parts_tab = tabs.active == "tab-sheet-parts"
            if on_parts_tab:
                # Parts on Sheet tab shows the part highlight, never the red cut line.
                self._selected_cut_index = None

            self._syncing_cut_list = True
            cut_list.clear_options()
            cut_list.add_options([Option(self._cut_option_prompt(s, False), id=f"cut-{s.number}") for s in cuts])
            if (
                not on_parts_tab
                and cuts
                and self._selected_cut_index is not None
                and self._selected_cut_index < len(cuts)
            ):
                cut_list.highlighted = self._selected_cut_index
                self._prev_marked_cut = self._selected_cut_index
            else:
                self._selected_cut_index = None
                cut_list.highlighted = None
                self._prev_marked_cut = None
            self.call_after_refresh(self._end_cut_list_sync)
            cut_label = (
                f"Cut {self._selected_cut_index + 1}/{len(cuts)}"
                if self._selected_cut_index is not None and self._selected_cut_index < len(cuts)
                else ""
            )
            diagram.set_cut_highlight(
                cuts[self._selected_cut_index]
                if not on_parts_tab and self._selected_cut_index is not None and self._selected_cut_index < len(cuts)
                else None,
                label=cut_label,
            )

            for i, p in enumerate(sp.placements):
                lbl = p.part_label + (f" #{p.instance}" if p.instance > 1 else "")
                pl_tbl.add_row(
                    lbl,
                    format_size(p.w, p.h, MM),
                    format_length(p.x, MM),
                    format_length(p.y, MM),
                    "yes" if p.rotated else "no",
                    p.grain_symbol() or "—",
                    key=str(i),
                )

            part_idx: int | None = None
            if on_parts_tab and sp.placements:
                if self._selected_part_index is not None and self._selected_part_index < len(sp.placements):
                    part_idx = self._selected_part_index
                elif pl_tbl.cursor_row is not None and 0 <= pl_tbl.cursor_row < len(sp.placements):
                    part_idx = pl_tbl.cursor_row
                else:
                    part_idx = 0
            self._apply_part_selection(part_idx, move_table_cursor=False)
        finally:
            self._refreshing_tables = False

        self._update_cut_hint()
        if self.solution.cut_mode == "guillotine":
            self.query_one("#detail-tabs").get_tab("tab-cuts").label = f"Cut Sequence ({len(sp.cuts)})"
        else:
            self.query_one("#detail-tabs").get_tab("tab-cuts").label = "Cut Sequence"
        self.query_one("#detail-tabs").get_tab("tab-sheet-parts").label = f"Parts on Sheet ({len(sp.placements)})"

    # ------------------------------------------------- cut sequence preview

    def _current_sheet_cuts(self) -> list[CutStep]:
        if self.solution and self.solution.sheets and self.solution.cut_mode == "guillotine":
            pos = max(0, min(self.selected_sheet_pos, len(self.solution.sheets) - 1))
            return self.solution.sheets[pos].cuts
        return []

    def _end_cut_list_sync(self) -> None:
        self._syncing_cut_list = False

    @staticmethod
    def _compact_cut_desc(desc: str) -> str:
        if desc.startswith("PART "):
            return "★ " + desc[5:].replace(" (", " ").rstrip(")")
        if desc.startswith("Offcut (") and desc.endswith(")"):
            return "Offcut " + desc[8:-1]
        return desc

    def _cut_option_prompt(self, step: CutStep, selected: bool) -> Text:
        row = Text(no_wrap=True, overflow="ellipsis")
        row.append("▶" if selected else " ", style="bold #ff1e1e")
        row.append(f"{step.number:>2}. ", style="bold #4cc9f0")
        row.append(f"{step.workpiece_id} ", style="bold #f8f8f2")
        row.append(
            f"{format_length(step.workpiece_w, MM)}×{format_length(step.workpiece_h, MM)}  ",
            style="#b8c4d8",
        )
        dir_word = "Vert" if step.direction == "V" else "Horiz"
        from_edge = "from left" if step.direction == "V" else "from top"
        row.append(f"{dir_word} @ {format_length(step.offset, MM)} {from_edge}", style="#ffd166")

        row.append("\n     ", style="")
        row.append("Left: " if step.direction == "V" else "Top: ", style="#8492ab")
        row.append(self._compact_cut_desc(step.first_desc), style=self._desc_style(step.first_desc))
        if step.second_desc != "Scrap / kerf":
            row.append(" | ", style="#4a5568")
            row.append("Right: " if step.direction == "V" else "Bottom: ", style="#8492ab")
            row.append(self._compact_cut_desc(step.second_desc), style=self._desc_style(step.second_desc))
        else:
            row.append(" (kerf only)", style="#5c677d")
        return row

    def _set_cut_selection(self, index: int | None, ensure_visible: bool = True) -> None:
        cuts = self._current_sheet_cuts()
        new_index = index if (index is not None and 0 <= index < len(cuts)) else None
        prev_index = self._selected_cut_index
        self._selected_cut_index = new_index

        diagram = self.query_one("#diagram", CutDiagram)
        label = f"Cut {new_index + 1}/{len(cuts)}" if new_index is not None else ""
        if new_index is not None:
            # Cut highlight and part highlight are mutually exclusive.
            self._selected_part_index = None
            diagram.set_part_highlight(None)
        diagram.set_cut_highlight(cuts[new_index] if new_index is not None else None, label=label)

        cut_list = self.query_one("#cut-list", OptionList)
        target_hl = new_index
        if cut_list.highlighted != target_hl and cut_list.option_count >= len(cuts):
            self._syncing_cut_list = True
            cut_list.highlighted = target_hl
            self.call_after_refresh(self._end_cut_list_sync)

        # Update the red ▶ marker on just the previously and newly selected rows.
        for i in {self._prev_marked_cut, prev_index, new_index}:
            if i is not None and 0 <= i < cut_list.option_count and i < len(cuts):
                cut_list.replace_option_prompt_at_index(i, self._cut_option_prompt(cuts[i], i == new_index))
        self._prev_marked_cut = new_index

        if new_index is not None and ensure_visible:
            self._scroll_cut_into_view(cut_list, new_index)
        if new_index is not None or self.query_one("#detail-tabs", TabbedContent).active != "tab-sheet-parts":
            self._update_part_coords()
        self._update_cut_hint()
        self._sync_pane_subtitle()

    def _scroll_cut_into_view(self, cut_list: OptionList, index: int) -> None:
        try:
            y = cut_list._index_to_line.get(index)
            h = cut_list._heights[index]
            if y is None:
                return
            top = int(cut_list.scroll_offset.y)
            view_h = max(1, cut_list.scrollable_content_region.height)
            bottom = top + view_h
            if y < top:
                cut_list.scroll_to(y=y, animate=False)
            elif y + h > bottom:
                cut_list.scroll_to(y=y + h - view_h, animate=False)
        except Exception:
            cut_list.scroll_to_highlight()

    @staticmethod
    def _mm(v: float) -> str:
        return format_length(v, MM)

    def _cut_coords_text(self, s: CutStep, index: int, total: int) -> Text:
        """Global (sheet 0,0) and local (workpiece 0,0) coordinates for a red cut line."""
        (gx1, gy1), (gx2, gy2) = s.cut_endpoints_global()
        (lx1, ly1), (lx2, ly2) = s.cut_endpoints_local()
        axis = "X" if s.direction == "V" else "Y"
        laxis = "x" if s.direction == "V" else "y"
        pos = self._mm(s.cut_position_global())
        loc = self._mm(s.cut_position_local())

        lines = [
            Text(no_wrap=True, overflow="ellipsis"),
            Text(no_wrap=True, overflow="ellipsis"),
            Text(no_wrap=True, overflow="ellipsis"),
        ]
        lines[0].append(f"Global {axis}={pos} mm: ", style="bold #ff8080")
        lines[0].append(f"({self._mm(gx1)},{self._mm(gy1)})→({self._mm(gx2)},{self._mm(gy2)})", style="#ffe0e0")
        lines[1].append(f"Local {laxis}={loc} mm (wp 0,0): ", style="bold #ff9f6b")
        lines[1].append(f"({self._mm(lx1)},{self._mm(ly1)})→({self._mm(lx2)},{self._mm(ly2)})", style="#ffe8d6")
        lines[2].append(
            f"Wp {s.workpiece_id} @ ({self._mm(s.workpiece_x)},{self._mm(s.workpiece_y)}) "
            f"{self._mm(s.workpiece_w)}×{self._mm(s.workpiece_h)} · kerf {self._mm(s.kerf)}",
            style="#c8b8d8",
        )
        out = Text()
        for i, ln in enumerate(lines):
            if i:
                out.append("\n")
            out.append_text(ln)
        return out

    def _sync_pane_subtitle(self) -> None:
        """Mirror the canvas subtitle onto the outer Diagram pane frame (canvas is borderless)."""
        if not self.is_mounted or not self.query("#diagram-pane") or not self.query("#diagram"):
            return
        diag = self.query_one("#diagram", CutDiagram)
        self.query_one("#diagram-pane").border_subtitle = diag.border_subtitle

    def _update_cut_hint(self) -> None:
        hint = self.query_one("#cut-hint", Static)
        coords = self.query_one("#cut-coords", Static)
        cuts = self._current_sheet_cuts()
        if (
            self._selected_cut_index is not None
            and self._selected_cut_index < len(cuts)
            and self.query_one("#detail-tabs", TabbedContent).active != "tab-sheet-parts"
        ):
            s = cuts[self._selected_cut_index]
            direction = "Vert" if s.direction == "V" else "Horiz"
            coords.update(self._cut_coords_text(s, self._selected_cut_index, len(cuts)))
            k0, k1 = s.kerf_band_global()
            ktxt = f" · kerf {self._mm(k0)}–{self._mm(k1)}" if s.kerf > 0 else ""
            hint.update(
                Text(
                    f"Red {direction} cut{ktxt} · Esc clears",
                    style="bold #ff8080",
                )
            )
        else:
            coords.update(
                Text(
                    "Cut coordinates (mm):\n"
                    "Global = from sheet top-left (0,0)\n"
                    "Local = from cut workpiece top-left (0,0)",
                    style="#d0b8c8",
                )
            )
            if cuts:
                hint.update(f"↑/↓ select cut: red line ({len(cuts)} cuts)")
            else:
                hint.update("No guillotine cut steps to preview for this sheet.")
        self._sync_pane_subtitle()

    # ------------------------------------------------ part highlight on sheet

    def _part_idle_text(self) -> Text:
        return Text(
            "Part coordinates (global, mm from sheet 0,0):\n"
            "Select/highlight a part in the table below\n"
            "to draw a gold frame and show X, Y, right & bottom.",
            style="#c8c89a",
        )

    def _update_part_coords(self) -> None:
        widget = self.query_one("#part-coords", Static)
        p: PlacedPart | None = None
        if (
            self.solution
            and self.solution.sheets
            and self._selected_part_index is not None
        ):
            sp = self.solution.sheets[max(0, min(self.selected_sheet_pos, len(self.solution.sheets) - 1))]
            if 0 <= self._selected_part_index < len(sp.placements):
                p = sp.placements[self._selected_part_index]
        if p is None:
            widget.update(self._part_idle_text())
            return

        x, y, w, h = p.x, p.y, p.w, p.h
        lbl = p.part_label + (f" #{p.instance}" if p.instance > 1 else "")
        out = Text()
        out.append(f"Global (sheet 0,0) mm · Part {lbl}\n", style="bold #ffe600")
        out.append(f"X = {self._mm(x)} mm (left)   Y = {self._mm(y)} mm (top)\n", style="#fff59d")
        out.append(
            f"TL ({self._mm(x)},{self._mm(y)}) → BR ({self._mm(x + w)},{self._mm(y + h)}) mm\n",
            style="#fff59d",
        )
        out.append(
            f"Size {self._mm(w)}×{self._mm(h)} mm · Center ({self._mm(x + w / 2)},{self._mm(y + h / 2)})\n",
            style="#ffe600",
        )
        out.append(
            f"Rotated {'yes' if p.rotated else 'no'} · Esc in table clears",
            style="#d0d0a0",
        )
        widget.update(out)

    def _apply_part_selection(self, index: int | None, move_table_cursor: bool) -> None:
        """Apply part highlight state while caller holds ``_refreshing_tables``."""
        sp = (
            self.solution.sheets[max(0, min(self.selected_sheet_pos, len(self.solution.sheets) - 1))]
            if self.solution and self.solution.sheets
            else None
        )
        idx: int | None = None
        if sp is not None and index is not None and 0 <= index < len(sp.placements):
            idx = index
        self._selected_part_index = idx

        diagram = self.query_one("#diagram", CutDiagram)
        if idx is not None:
            diagram.set_part_highlight(idx)
        else:
            diagram.set_part_highlight(None)

        pl_tbl = self.query_one("#placed-table", DataTable)
        if move_table_cursor and idx is not None and pl_tbl.row_count > idx:
            if pl_tbl.cursor_row != idx:
                pl_tbl.move_cursor(row=idx, animate=False)

        self._update_part_coords()
        self._sync_pane_subtitle()

    def _set_part_selection(self, index: int | None, move_table_cursor: bool = True) -> None:
        """Highlight a placed part with global coordinates (never moves focus)."""
        if index is None:
            self._clear_part_selection()
            return
        # Selecting a part replaces any red cut highlight (never both at once).
        prev_cut = self._selected_cut_index
        self._selected_cut_index = None
        self._prev_marked_cut = None
        cuts = self._current_sheet_cuts()

        self._refreshing_tables = True
        self._syncing_cut_list = True
        try:
            cut_list = self.query_one("#cut-list", OptionList)
            if cut_list.highlighted is not None and cut_list.option_count >= len(cuts):
                cut_list.highlighted = None
            for i in {prev_cut}:
                if i is not None and 0 <= i < cut_list.option_count and i < len(cuts):
                    cut_list.replace_option_prompt_at_index(i, self._cut_option_prompt(cuts[i], False))
            self._apply_part_selection(index, move_table_cursor=move_table_cursor)
        finally:
            self._refreshing_tables = False
            self.call_after_refresh(self._end_cut_list_sync)
        self._update_cut_hint()

    def _clear_part_selection(self) -> None:
        self._refreshing_tables = True
        try:
            self._apply_part_selection(None, move_table_cursor=False)
        finally:
            self._refreshing_tables = False

    @on(DataTable.RowHighlighted, "#placed-table")
    def _part_row_highlighted(self, event: DataTable.RowHighlighted) -> None:
        if self._refreshing_tables or not self._results_views_ready():
            return
        if self.query_one("#detail-tabs", TabbedContent).active != "tab-sheet-parts":
            return
        idx: int | None = None
        if event.row_key is not None and event.row_key.value is not None:
            try:
                idx = int(str(event.row_key.value))
            except ValueError:
                idx = None
        if idx is None:
            idx = event.cursor_row
        self._set_part_selection(idx, move_table_cursor=False)

    @on(DataTable.RowSelected, "#placed-table")
    def _part_row_selected(self, event: DataTable.RowSelected) -> None:
        if self._refreshing_tables or not self._results_views_ready():
            return
        idx: int | None = None
        if event.row_key is not None and event.row_key.value is not None:
            try:
                idx = int(str(event.row_key.value))
            except ValueError:
                idx = None
        if idx is None:
            idx = event.cursor_row
        self._set_part_selection(idx, move_table_cursor=False)

    @on(TabbedContent.TabActivated, "#detail-tabs")
    def _detail_tab_activated(self, event: TabbedContent.TabActivated) -> None:
        if not self._results_views_ready():
            return
        pane_id = event.pane.id if event.pane is not None else ""
        if pane_id == "tab-sheet-parts":
            # Show gold part highlight on diagram instead of the red cut line.
            idx = self._selected_part_index
            pl_tbl = self.query_one("#placed-table", DataTable)
            if idx is None and pl_tbl.row_count > 0:
                idx = pl_tbl.cursor_row if pl_tbl.cursor_row is not None and pl_tbl.cursor_row >= 0 else 0
            self._set_part_selection(idx, move_table_cursor=False)
            self._update_cut_hint()
        elif pane_id == "tab-cuts":
            self._clear_part_selection()
            cuts = self._current_sheet_cuts()
            if self._selected_cut_index is not None and self._selected_cut_index < len(cuts):
                s = cuts[self._selected_cut_index]
                self.query_one("#diagram", CutDiagram).set_cut_highlight(
                    s, label=f"Cut {self._selected_cut_index + 1}/{len(cuts)}"
                )
            self._update_cut_hint()

    def _clear_cut_selection(self) -> None:
        self._set_cut_selection(None, ensure_visible=False)

    @on(OptionList.OptionHighlighted, "#cut-list")
    def _cut_option_highlighted(self, event: OptionList.OptionHighlighted) -> None:
        if self._syncing_cut_list or event.option_index is None or not self._results_views_ready():
            return
        self._set_cut_selection(event.option_index, ensure_visible=False)

    @on(OptionList.OptionSelected, "#cut-list")
    def _cut_option_selected(self, event: OptionList.OptionSelected) -> None:
        if event.option_index is not None and self._results_views_ready():
            self._set_cut_selection(event.option_index, ensure_visible=True)

    # ------------------------------------------------- diagram pane navigation

    def _detail_tabs_bar(self) -> Tabs | None:
        """The Cut Sequence / Parts on Sheet tab bar inside #detail-tabs."""
        if not self.query("#detail-tabs"):
            return None
        for bar in self.query_one("#detail-tabs", TabbedContent).query(Tabs):
            return bar
        return None

    def _active_detail_list(self) -> Widget | None:
        tabs = self.query_one("#detail-tabs", TabbedContent)
        if tabs.active == "tab-sheet-parts":
            return self.query_one("#placed-table", DataTable)
        return self.query_one("#cut-list", OptionList)

    def _handle_diagram_pane_arrow(self, event: events.Key) -> bool:
        """Arrow navigation inside the Diagram pane:

        sheets list --Right--> Cut Sequence / Parts on Sheet tab bar --Down--> list below
        list --Left--> sheets list, list --Up (at first row)--> tab bar, tab bar --Left--> sheets list.
        The CutDiagram canvas itself never takes focus.
        """
        focused = self.focused
        if focused is None or isinstance(self.screen, ModalScreen):
            return False
        key = event.key
        fid = focused.id

        if fid == "sheet-table" and isinstance(focused, DataTable):
            if key == "right":
                bar = self._detail_tabs_bar()
                if bar is not None:
                    self.set_focus(bar)
                    event.stop()
                    event.prevent_default()
                    return True
            return False

        bar = self._detail_tabs_bar()
        if bar is not None and focused is bar:
            if key == "down":
                target = self._active_detail_list()
                if target is not None and target.focusable:
                    self.set_focus(target)
                    event.stop()
                    event.prevent_default()
                    return True
            elif key == "left":
                tabs = self.query_one("#detail-tabs", TabbedContent)
                if tabs.active == "tab-cuts":
                    # Already on the leftmost tab: move left into the sheets list
                    # instead of wrapping around to the last tab.
                    self.set_focus(self.query_one("#sheet-table", DataTable))
                    event.stop()
                    event.prevent_default()
                    return True
            return False

        if fid == "cut-list" and isinstance(focused, OptionList):
            if key == "up" and (focused.highlighted is None or focused.highlighted <= 0):
                if bar is not None:
                    self.set_focus(bar)
                    event.stop()
                    event.prevent_default()
                    return True
            elif key == "left":
                self.set_focus(self.query_one("#sheet-table", DataTable))
                event.stop()
                event.prevent_default()
                return True
            return False

        if fid == "placed-table" and isinstance(focused, DataTable):
            if key == "up" and (focused.cursor_row is None or focused.cursor_row <= 0):
                if bar is not None:
                    self.set_focus(bar)
                    event.stop()
                    event.prevent_default()
                    return True
            elif key == "left" and focused.scroll_x <= 0:
                self.set_focus(self.query_one("#sheet-table", DataTable))
                event.stop()
                event.prevent_default()
                return True
            return False

        return False

    def on_key(self, event: events.Key) -> None:
        # Arrow navigation within the Diagram pane (never focuses the diagram canvas).
        if event.key in ("left", "right", "up", "down") and self._handle_diagram_pane_arrow(event):
            return
        # Esc in the Cut Sequence list clears the red line without leaving the list.
        if event.key == "escape" and isinstance(self.focused, OptionList) and self.focused.id == "cut-list":
            if self._selected_cut_index is not None:
                self._clear_cut_selection()
                event.stop()
                event.prevent_default()
        # Esc in the Parts on Sheet table clears the part highlight without leaving the table.
        elif event.key == "escape" and isinstance(self.focused, DataTable) and self.focused.id == "placed-table":
            if self._selected_part_index is not None:
                self._clear_part_selection()
                event.stop()
                event.prevent_default()

    @staticmethod
    def _desc_style(desc: str) -> str:
        if desc.startswith("PART "):
            return "bold #80ed99"
        if desc.startswith("Trim ("):
            return "bold #ff9f6b"
        if desc.startswith("Blank ("):
            return "bold #4cc9f0"
        if desc.startswith("Offcut"):
            return "#8fa3bf"
        return "#5c677d"

    def on_resize(self) -> None:
        self._update_open_file()
        narrow = self.size.width < 118
        if narrow != self._narrow:
            self._narrow = narrow
            if narrow and self._pane_state == "both":
                self._pane_state = "auto"
            self._apply_pane_state()

    def _apply_pane_state(self) -> None:
        if self._pane_state == "auto":
            state = "input" if self._narrow else "both"
        else:
            state = self._pane_state
        self.set_class(state == "results", "hide-input")
        self.set_class(state == "input", "hide-results")
        col = self.query_one("#sheet-list-col")
        col.styles.width = 21 if (self._narrow or state == "results") else 24

    # ------------------------------------------------------------ top actions

    def action_toggle_wide(self) -> None:
        for tbl in self.query(EditableTable):
            if tbl._editing_coord is not None:
                tbl.finish_editor(move=None, focus_table=False)
        current = self._pane_state
        if self._narrow:
            order = ["input", "results"]
        else:
            order = ["both", "results", "input"]
        if current == "auto":
            current = order[0]
        nxt = order[(order.index(current) + 1) % len(order)] if current in order else order[0]
        self._pane_state = nxt
        self._apply_pane_state()
        self._refresh_input_tables()

    def action_load_demo(self) -> None:
        self._close_open_cell_editors()
        self._push_undo()
        self.stocks, self.parts, self.settings = make_demo()
        self.settings.unit = MM
        self.project_path = None
        self._dirty = False
        self._sync_settings_widgets()
        self._refresh_input_tables()
        self._update_summary_bar()
        self._update_open_file()
        self.action_optimize()

    # Legacy ESC+digit sequences decode to printable Unicode keys on xterm/VTE
    # (\x1b1 -> ¡, \x1b2 -> ™, \x1b3 -> £, \x1b4 -> ¢, \x1b5 -> ∞). Textual's
    # Screen._binding_chain deletes printable-character bindings whenever an
    # Input has focus (even for priority bindings), so handle them here in
    # on_event before Input / EditableTable ever see the key.
    _LEGACY_ALT_KEY_ACTIONS = {
        "inverted_exclamation_mark": "focus_lumber",
        "trade_mark_sign": "focus_parts",
        "pound_sign": "focus_diagram",
        "cent_sign": "focus_settings",
        "infinity": "toggle_aspect",
    }

    async def on_event(self, event: events.Event) -> None:
        if (
            isinstance(event, events.Key)
            and not event.is_forwarded
            and event.key in self._LEGACY_ALT_KEY_ACTIONS
            and not isinstance(self.screen, ModalScreen)
        ):
            if await self.run_action(self._LEGACY_ALT_KEY_ACTIONS[event.key], self):
                event.stop()
                event.prevent_default()
                return
        await super().on_event(event)

    # -------------------------------------------------------------- undo/redo

    def _snapshot_state(self) -> dict:
        self.settings.unit = MM
        kerf_text = self.query_one("#kerf-input", Input).value if self.is_mounted else format_length(self.settings.kerf, MM)
        trim_text = self.query_one("#trim-input", Input).value if self.is_mounted else format_length(self.settings.trim, MM)
        return {
            "stocks": [s.to_dict() for s in self.stocks],
            "parts": [p.to_dict() for p in self.parts],
            "settings": self.settings.to_dict(),
            "kerf_text": kerf_text,
            "trim_text": trim_text,
        }

    def _push_undo(self) -> None:
        """Push a pre-change snapshot onto the undo stack (called before mutations)."""
        if self._restoring_undo:
            return
        snap = self._snapshot_state()
        if self._undo_stack and self._undo_stack[-1] == snap:
            return
        self._undo_stack.append(snap)
        if len(self._undo_stack) > 200:
            del self._undo_stack[0]
        self._redo_stack.clear()

    def _restore_snapshot(self, snap: dict) -> None:
        self._restoring_undo = True
        try:
            for tbl in self.query(EditableTable):
                tbl._close_editor_widget()
                tbl._draft = tbl._empty_draft()
            self.stocks = [Stock.from_dict(d) for d in snap["stocks"]]
            self.parts = [Part.from_dict(d) for d in snap["parts"]]
            self.settings = Settings.from_dict(snap["settings"])
            self.settings.unit = MM
            self._sync_settings_widgets()
            self.query_one("#kerf-input", Input).value = snap["kerf_text"]
            self.query_one("#trim-input", Input).value = snap["trim_text"]
        finally:
            # Keep the guard active until queued Changed messages from above arrive.
            self.call_after_refresh(self._end_undo_restore)

        self._settings_focus_pushed.clear()
        self._kerf_before_focus = self.query_one("#kerf-input", Input).value
        self._trim_before_focus = self.query_one("#trim-input", Input).value
        self._refresh_input_tables()
        self._update_summary_bar()
        self._update_sheet_views()
        self._mark_dirty()

    def _end_undo_restore(self) -> None:
        self._restoring_undo = False
        self._kerf_before_focus = self.query_one("#kerf-input", Input).value
        self._trim_before_focus = self.query_one("#trim-input", Input).value

    def action_undo(self) -> None:
        if isinstance(self.screen, ModalScreen):
            raise SkipAction()
        if not self._undo_stack:
            self.notify("Nothing to undo", timeout=1.5)
            return

        restore_focus_id = self._current_edit_focus_id()
        snap = self._undo_stack.pop()
        self._redo_stack.append(self._snapshot_state())
        self._restore_snapshot(snap)
        self._restore_focus_after_undo(restore_focus_id)

    def action_redo(self) -> None:
        if isinstance(self.screen, ModalScreen):
            raise SkipAction()
        if not self._redo_stack:
            self.notify("Nothing to redo", timeout=1.5)
            return
        restore_focus_id = self._current_edit_focus_id()
        snap = self._redo_stack.pop()
        self._undo_stack.append(self._snapshot_state())
        self._restore_snapshot(snap)
        self._restore_focus_after_undo(restore_focus_id)

    def _current_edit_focus_id(self) -> str | None:
        for tbl in self.query(EditableTable):
            if tbl._editing_coord is not None or self.focused is tbl:
                return tbl.id
        fid = self.focused.id if self.focused is not None else None
        if fid and fid.endswith("-cell-editor"):
            for tbl in self.query(EditableTable):
                if fid.startswith(tbl.id or ""):
                    return tbl.id
        return fid

    def _restore_focus_after_undo(self, focus_id: str | None) -> None:
        if focus_id == "diagram":
            focus_id = "sheet-table"
        target: Widget | None = None
        if focus_id:
            try:
                w = self.query_one(f"#{focus_id}")
                if isinstance(w, Widget) and not isinstance(w, CutDiagram) and w.focusable and w.display:
                    target = w
            except Exception:
                target = None
        if target is None:
            target = self.query_one("#stock-table", EditableTable)
        self.set_focus(target)
        if isinstance(target, Input):
            target.cursor_position = len(target.value)

    # ----------------------------------------------------- pane focus hotkeys

    def action_focus_lumber(self) -> None:
        if isinstance(self.screen, ModalScreen):
            raise SkipAction()
        self._focus_pane("lumber")

    def action_focus_parts(self) -> None:
        if isinstance(self.screen, ModalScreen):
            raise SkipAction()
        self._focus_pane("parts")

    def action_focus_diagram(self) -> None:
        if isinstance(self.screen, ModalScreen):
            raise SkipAction()
        self._focus_pane("diagram")

    def action_focus_settings(self) -> None:
        if isinstance(self.screen, ModalScreen):
            raise SkipAction()
        self._focus_pane("settings")

    def action_toggle_aspect(self) -> None:
        if isinstance(self.screen, ModalScreen):
            raise SkipAction()
        if self.has_class("hide-results"):
            self._pane_state = "results" if self._narrow else "both"
            self._apply_pane_state()
        self.query_one("#diagram", CutDiagram).toggle_stretch()
        self._sync_pane_subtitle()

    def _close_open_cell_editors(self) -> None:
        for tbl in self.query(EditableTable):
            if tbl._editing_coord is not None:
                tbl.finish_editor(move=None, focus_table=False)

    def _focus_pane(self, which: str) -> None:
        self._close_open_cell_editors()
        # Make sure the target pane's container is visible (F2 / narrow-screen modes may hide it).
        if which in ("lumber", "parts", "settings") and self.has_class("hide-input"):
            self._pane_state = "input" if self._narrow else "both"
            self._apply_pane_state()
        elif which == "diagram" and self.has_class("hide-results"):
            self._pane_state = "results" if self._narrow else "both"
            self._apply_pane_state()

        self._do_focus_pane(which)

    def _do_focus_pane(self, which: str) -> None:
        if which == "lumber":
            w: Widget = self.query_one("#stock-table", EditableTable)
        elif which == "parts":
            w = self.query_one("#part-table", EditableTable)
        elif which == "diagram":
            # Diagram pane hotkey focuses the sheets list inside the pane;
            # the CutDiagram canvas itself never receives focus.
            w = self.query_one("#sheet-table", DataTable)
        else:
            w = self.query_one("#kerf-input", Input)

        if not w.focusable:
            self.call_after_refresh(lambda: self._do_focus_pane(which))
            return

        self.set_focus(w)
        if isinstance(w, DataTable) and w.id == "sheet-table":
            row = w.cursor_row if w.cursor_row is not None and w.cursor_row >= 0 else 0
            w.move_cursor(row=row, column=0, animate=False, scroll=True)
        elif isinstance(w, EditableTable):
            w.move_cursor(row=0, column=0, animate=False, scroll=True)
        elif isinstance(w, Input):
            w.selection = Selection(0, len(w.value))

    def action_help(self) -> None:
        for tbl in self.query(EditableTable):
            if tbl._editing_coord is not None:
                tbl.finish_editor(move=None, focus_table=False)
        self.push_screen(HelpScreen())

    def action_quit_app(self) -> None:
        self._autosave()
        self.exit()

    def _default_project_path(self) -> str:
        """Default file for Save / Load: the open file once one has been loaded or saved."""
        return str(self.project_path) if self.project_path else str(Path.cwd() / "cutlist-project.json")

    def action_save_project(self) -> None:
        self._read_or_ignore_settings()
        self.push_screen(
            FileExplorerScreen("Save project", self._default_project_path(), "save", "Save"),
            self._save_project_cb,
        )

    def _read_or_ignore_settings(self) -> None:
        try:
            self._read_settings_from_inputs()
        except ValueError:
            pass
        self.settings.unit = MM

    def _save_project_cb(self, path_str: str | None) -> None:
        if not path_str:
            return
        p = Path(path_str).expanduser()
        if p.suffix.lower() != ".json":
            p = p.with_suffix(".json")
        try:
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(json.dumps(self._project_dict(), indent=2), encoding="utf-8")
            self.project_path = p.resolve()
            self._dirty = False
            if self._use_autosave:
                try:
                    autosave_path_for(p).unlink(missing_ok=True)
                except OSError:
                    pass
            self._update_summary_bar()
            self._update_open_file()
            self.notify(f"Saved project to {p}", title="Saved")
        except Exception as exc:
            self.notify(f"Could not save file: {exc}", title="Save failed", severity="error")

    def action_load_project(self) -> None:
        self.push_screen(
            FileExplorerScreen("Load project", self._default_project_path(), "load", "Load"),
            self._load_project_cb,
        )

    def _load_project_cb(self, path_str: str | None) -> None:
        if not path_str:
            return
        self._load_project_from_path(Path(path_str).expanduser(), silent=False)

    def _load_project_from_path(self, p: Path, silent: bool = False) -> None:
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
            self._push_undo()
            self._apply_project_dict(data)
            self.project_path = p.resolve()
            restored = self._apply_autosave_for(p)
            self._dirty = restored
            if self._initial_project:
                self._startup_restored_autosave = restored
            self._sync_settings_widgets()
            self._refresh_input_tables()
            self._update_summary_bar()
            self._update_open_file()
            self._update_sheet_views()
            self.notify(
                f"Restored unsaved autosave for {p.name}" if restored else f"Loaded project from {p.name} (mm)",
                title="Autosave restored" if restored else "Loaded",
            )
            if self.stocks and self.parts:
                self.action_optimize()
        except FileNotFoundError:
            if not silent:
                self.notify(f"File not found: {p}", title="Load failed", severity="error")
        except Exception as exc:
            if not silent:
                self.notify(f"Could not load project: {exc}", title="Load failed", severity="error")

    def action_export_report(self) -> None:
        if self.solution is None:
            self.notify("Run Optimize (F5) first so there is a cut plan to export.", title="Nothing to export", severity="warning")
            return
        default = str(self.project_path.with_suffix(".txt")) if self.project_path else str(Path.cwd() / "cutlist-plan.txt")
        self.push_screen(
            FileExplorerScreen("Export cut plan", default, "export", "Export"),
            self._export_cb,
        )

    def _export_cb(self, path_str: str | None) -> None:
        if not path_str or self.solution is None:
            return
        p = Path(path_str).expanduser()
        try:
            p.parent.mkdir(parents=True, exist_ok=True)
            if p.suffix.lower() == ".csv":
                self._export_csv(p)
            else:
                self._read_or_ignore_settings()
                text = render_full_report(self.solution, self.settings, self.stocks, self.parts)
                p.write_text(text, encoding="utf-8")
            self.notify(f"Exported cut plan to {p}", title="Export complete")
        except Exception as exc:
            self.notify(f"Could not export file: {exc}", title="Export failed", severity="error")

    def _export_csv(self, p: Path) -> None:
        assert self.solution is not None
        unit = MM
        with p.open("w", newline="", encoding="utf-8") as f:
            writer = csv.writer(f)
            writer.writerow([
                "sheet_index",
                "stock_label",
                "stock_length_mm",
                "stock_width_mm",
                "part_label",
                "instance",
                "orig_length_mm",
                "orig_width_mm",
                "placed_width_mm",
                "placed_height_mm",
                "x_from_left_mm",
                "y_from_top_mm",
                "rotated",
                "grain",
                "stock_price",
            ])
            for sp in self.solution.sheets:
                for pl in sp.placements:
                    writer.writerow([
                        sp.index,
                        sp.stock.label,
                        round(sp.stock.length, 3),
                        round(sp.stock.width, 3),
                        pl.part_label,
                        pl.instance,
                        round(pl.orig_length, 3),
                        round(pl.orig_width, 3),
                        round(pl.w, 3),
                        round(pl.h, 3),
                        round(pl.x, 3),
                        round(pl.y, 3),
                        pl.rotated,
                        pl.grain.value,
                        format_price(sp.stock.price),
                    ])


def main() -> None:
    import argparse

    parser = argparse.ArgumentParser(description="CutList Optimizer TUI (mm)")
    parser.add_argument("--load", metavar="FILE.json", help="Load a JSON project on startup")
    parser.add_argument("--demo", action="store_true", help="Start with the built-in demo project")
    parser.add_argument("--no-autosave", action="store_true", help="Disable per-file autosave")
    args = parser.parse_args()

    app = CutListApp(
        initial_project=args.load,
        demo=args.demo,
        use_autosave=not args.no_autosave,
    )
    app.run()


if __name__ == "__main__":
    main()
