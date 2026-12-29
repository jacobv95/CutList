"""Inline-editable DataTable with an always-present blank row at the bottom.

As soon as anything is typed into the bottom blank row, it becomes a real item in
the underlying list and a fresh blank row is appended below it.

Keyboard model (spreadsheet-like, works without touching the mouse):
- Table focused:
  - Arrow keys move the cell cursor. Tab / Shift+Tab step across cells on filled rows
    and move focus to the next / previous control when on the blank bottom row
    (or first cell) so focus is never trapped on an empty row.
  - Typing any printable character overwrites the cell and starts editing.
  - Enter (or a second click) on a text cell opens the editor prefilled.
  - On Grain: Space cycles — / ↔ / ↕, `l`/`w`/`n` set directly, Enter jumps to
    the next row's Label and starts editing it.
- Cell editor open:
  - Enter or Tab commits and moves right into the next cell (opens its editor).
  - Shift+Tab commits and moves left.
  - Esc restores the value that was in the cell when editing started.
- Row / cell cleanup:
  - Delete clears the current cell.
  - Ctrl+X (or Ctrl+Delete) deletes the whole row (on the blank row: clears draft).
  - `u` on a stock Qty cell toggles unlimited (∞).
"""

from __future__ import annotations

from typing import Any, Callable

from textual import events, on
from textual.coordinate import Coordinate
from textual.widgets import DataTable, Input
from textual.widgets.input import Selection

from cutlist.models import Grain, Part, Stock
from cutlist.units import MM, format_length, format_price, parse_price

COLUMNS = ["label", "length", "width", "qty", "grain"]
STOCK_COLUMNS = ["label", "length", "width", "qty", "price", "grain"]
GRAIN_COL = 4
STOCK_GRAIN_COL = 5

GRAIN_NEXT = {
    Grain.NONE: Grain.LENGTH,
    Grain.LENGTH: Grain.WIDTH,
    Grain.WIDTH: Grain.NONE,
}


def grain_cell_text(g: Grain) -> str:
    return {Grain.NONE: "—", Grain.LENGTH: "↔ len", Grain.WIDTH: "↕ wid"}[g]


def fmt_mm(value: float) -> str:
    return format_length(value, MM) if value and value > 0 else ""


def parse_mm(text: str) -> float:
    """Parse a millimetre number (blank -> 0). Raises ValueError if invalid or non-mm."""
    import re

    s = text.strip().lower()
    if not s:
        return 0.0
    # Allow an optional explicit "mm" suffix, reject imperial/other units.
    if s.endswith("mm"):
        s = s[:-2].strip()
    elif re.search(r"[a-z\"'/]|\s", s):
        # Reject feet/inches letters/quotes; fractions like 1/2 also rejected in mm-only mode
        # unless plain division is desired — keep strict so units stay unambiguous.
        raise ValueError("Enter millimetres (number only, optional 'mm')")
    if not s:
        return 0.0
    # Thousands separator like 1,220 -> 1220; decimal comma like 3,5 -> 3.5
    if "," in s and "." not in s:
        parts = s.split(",")
        if len(parts) == 2 and 1 <= len(parts[0].lstrip("-")) <= 3 and len(parts[1]) == 3 and parts[1].isdigit():
            s = "".join(parts)
        else:
            s = s.replace(",", ".")
    else:
        s = s.replace(",", "")
    try:
        val = float(s)
    except ValueError as exc:
        raise ValueError("Invalid number") from exc
    if val < 0:
        raise ValueError("Dimensions cannot be negative")
    return val


def is_unlimited_text(text: str) -> bool:
    return text.strip().lower() in ("∞", "inf", "unlim", "unlimited")


def parse_qty_int(text: str) -> int | None:
    s = text.strip()
    if s.isdigit() and int(s) >= 1:
        return int(s)
    return None


class CellEditorInput(Input):
    """Borderless Input overlay that edits a single DataTable cell."""

    DEFAULT_CSS = """
    CellEditorInput {
        position: absolute;
        height: 1;
        border: none !important;
        background: #2e3f5c;
        background-tint: transparent;
        color: #ffffff;
        padding: 0 1;
        margin: 0;
    }
    CellEditorInput:focus {
        border: none !important;
        background: #36507a;
        background-tint: transparent;
    }
    CellEditorInput.-invalid,
    CellEditorInput.-invalid:focus {
        border: none !important;
        background: #7a2e3a;
        background-tint: transparent;
        color: #ffffff;
    }
    """

    def __init__(self, owner: "EditableTable", **kwargs: Any) -> None:
        kwargs.setdefault("select_on_focus", False)
        super().__init__(**kwargs)
        self.owner = owner

    def validate(self, value: str) -> None:
        """Do not let Input's built-in validator toggle -invalid / -valid classes.

        EditableTable owns cell validation (``editor_input_changed``) and must be the
        only thing applying ``-invalid``; Input's version both fights that class and
        applies ``border: tall $error`` which makes a 1-row overlay 2 rows tall.
        """
        return None

    @on(Input.Changed)
    def _changed(self, event: Input.Changed) -> None:
        event.stop()
        # Ignore coalesced/stale change events (e.g. queued values from a previous cell
        # arriving after the editor moved on); only commit the current text.
        if event.value != self.value:
            return
        if not self.owner._suspend_events and self.owner._editing_coord is not None:
            self.owner.editor_input_changed(self.value)

    @on(Input.Submitted)
    def _submitted(self, event: Input.Submitted) -> None:
        event.stop()
        self.owner.finish_editor(move="right", focus_table=True, open_next=True)

    @on(Input.Blurred)
    def _blurred(self, event: Input.Blurred) -> None:
        event.stop()
        # Ignore stale Blur notifications when focus has already returned to this editor
        # (e.g. during rapid Enter-to-next-cell transitions).
        if self.owner._editing_coord is not None and self.app.focused is not self:
            self.owner.finish_editor(move=None, focus_table=False)

    def on_key(self, event: events.Key) -> None:
        if event.key == "escape":
            event.stop()
            event.prevent_default()
            self.owner.cancel_editor()
        elif event.key == "tab":
            event.stop()
            event.prevent_default()
            self.owner.finish_editor(move="right", focus_table=True, open_next=True)
        elif event.key == "shift+tab":
            event.stop()
            event.prevent_default()
            self.owner.finish_editor(move="left", focus_table=True, open_next=True)


class EditableTable(DataTable):
    """Spreadsheet-like editor for Stock or Part lists with a trailing blank row."""

    DEFAULT_CSS = """
    EditableTable {
        border: none;
        background: #1b202b;
    }
    EditableTable > .datatable--header {
        background: #252e40;
        color: #c9d6ec;
        text-style: bold;
    }
    EditableTable > .datatable--cursor {
        background: #334564;
        color: #ffffff;
    }
    """

    def __init__(
        self,
        *,
        kind: str,  # "stock" or "part"
        get_items: Callable[[], list[Any]],
        on_items_changed: Callable[[], None],
        on_before_change: Callable[[], None] | None = None,
        **kwargs: Any,
    ) -> None:
        kwargs.setdefault("cursor_type", "cell")
        super().__init__(**kwargs)
        self.kind = kind
        self.allow_unlimited = kind == "stock"
        self.col_names = list(STOCK_COLUMNS if kind == "stock" else COLUMNS)
        self.grain_col = len(self.col_names) - 1
        self.get_items = get_items
        self.on_items_changed = on_items_changed
        self.on_before_change = on_before_change
        self._edit_undo_pushed = False
        self.cell_padding = 1
        self.zebra_stripes = False

        self._draft: dict[str, str] = self._empty_draft()
        self._editor: CellEditorInput | None = None
        self._editing_coord: Coordinate | None = None
        self._editing_row_key: str | None = None
        self._editing_snapshot: Any = None
        self._promoted_during_edit = False
        self._pos_timer: Any = None
        self._suspend_events = False
        self._columns_ready = False

    @staticmethod
    def _empty_draft(grain: Grain = Grain.NONE) -> dict[str, str]:
        return {"label": "", "length": "", "width": "", "qty": "", "price": "", "grain": grain.value}

    # ------------------------------------------------------------------ setup

    def on_mount(self) -> None:
        if not self._columns_ready:
            self.add_column("Label", width=14, key="label")
            self.add_column("Length", width=8, key="length")
            self.add_column("Width", width=8, key="width")
            self.add_column("Qty", width=5, key="qty")
            if self.kind == "stock":
                self.add_column("Price", width=7, key="price")
            self.add_column("Grain", width=7, key="grain")
            self._columns_ready = True
        self._editor = CellEditorInput(self, id=f"{self.id}-cell-editor")
        self._editor.display = False
        self.screen.mount(self._editor)
        self.reload()

    def on_unmount(self) -> None:
        self._stop_pos_timer()
        if self._editor is not None and self._editor.is_mounted:
            self._editor.remove()
        self._editor = None

    def on_resize(self) -> None:
        self.fit_columns()
        self._position_overlay()

    def watch_scroll_x(self, value: float) -> None:
        self._position_overlay()

    def watch_scroll_y(self, value: float) -> None:
        self._position_overlay()

    def fit_columns(self) -> None:
        if not self._columns_ready or self.size.width < 20:
            return
        avail = self.size.width - 1  # reserve room for vertical scrollbar
        others = sum(
            self.columns[k].get_render_width(self)
            for k in self.col_names
            if k != "label"
        )
        label_content = max(8, avail - others - 2 * self.cell_padding)
        col = self.columns["label"]
        if col.width != label_content:
            col.width = label_content
            self.refresh()

    # ------------------------------------------------------------ data <-> UI

    def _new_item(self) -> Stock | Part:
        grain = Grain.from_str(self._draft["grain"])
        if self.kind == "stock":
            try:
                price = parse_price(self._draft.get("price", ""))
            except ValueError:
                price = 0.0
            return Stock("", 0.0, 0.0, 1, unlimited=False, grain=grain, price=price)
        return Part("", 0.0, 0.0, 1, grain=grain)

    def _cell_value_for_item(self, item: Any, col: str) -> str:
        if col == "label":
            return item.label or ""
        if col == "length":
            return fmt_mm(item.length)
        if col == "width":
            return fmt_mm(item.width)
        if col == "qty":
            if self.allow_unlimited and getattr(item, "unlimited", False):
                return "∞"
            return str(item.quantity) if item.quantity and item.quantity > 0 else ""
        if col == "price":
            return format_price(item.price)
        return grain_cell_text(item.grain)

    def _cells_for_item(self, item: Any) -> tuple[str, ...]:
        return tuple(self._cell_value_for_item(item, c) for c in self.col_names)

    def _cells_for_draft(self) -> tuple[str, ...]:
        return tuple(
            grain_cell_text(Grain.from_str(self._draft["grain"])) if c == "grain" else self._draft.get(c, "")
            for c in self.col_names
        )

    def reload(self) -> None:
        """Rebuild all rows (including the trailing blank row) from the model lists."""
        if not self._columns_ready:
            return
        had_focus = self._editor is not None and self.app.focused is self._editor
        self._close_editor_widget(hide_only=True)
        coord = self.cursor_coordinate
        self._rebuild_rows(coord.row or 0, coord.column or 0, keep_scroll=False)
        if had_focus:
            self.app.set_focus(self)

    def _rebuild_rows(self, target_row: int, target_col: int, keep_scroll: bool = True) -> None:
        sx, sy = self.scroll_x, self.scroll_y
        self._suspend_events = True
        try:
            self.clear(columns=False)
            items = self.get_items()
            for item in items:
                self.add_row(*self._cells_for_item(item), key=item.uid)
            self.add_row(*self._cells_for_draft(), key="__draft__")
            r = max(0, min(target_row, len(items)))
            c = max(0, min(target_col, len(self.col_names) - 1))
            self.move_cursor(row=r, column=c, animate=False, scroll=False)
            if keep_scroll:
                self.scroll_to(x=sx, y=sy, animate=False)
        finally:
            self._suspend_events = False
        self.fit_columns()
        self._position_overlay()

    def _update_cell_display(self, row_index: int, col_index: int, text: str) -> None:
        try:
            cell_key = self.coordinate_to_cell_key(Coordinate(row_index, col_index))
            self.update_cell(cell_key.row_key, cell_key.column_key, text, update_width=False)
        except Exception:
            self.refresh()

    # ------------------------------------------------------------- raw values

    def _current_field_text(self, row: int, col: int) -> str:
        col_name = self.col_names[col]
        item = self.item_at_row(row)
        if item is None:
            return self._draft.get(col_name, "")
        return self._cell_value_for_item(item, col_name)

    def item_at_row(self, row: int) -> Any | None:
        items = self.get_items()
        if 0 <= row < len(items):
            return items[row]
        return None

    def _apply_field_to_item(self, item: Any, col_name: str, text: str) -> bool:
        """Apply text to a model field if parseable. Returns True if model updated/valid."""
        if col_name == "label":
            item.label = text
            return True
        if col_name in ("length", "width"):
            try:
                val = parse_mm(text)
            except ValueError:
                return False
            setattr(item, col_name, val)
            return True
        if col_name == "price":
            try:
                val = parse_price(text)
            except ValueError:
                return False
            item.price = val
            return True
        if col_name == "qty":
            s = text.strip()
            if not s:
                item.quantity = 0
                if self.allow_unlimited:
                    item.unlimited = False
                return True
            if self.allow_unlimited and is_unlimited_text(s):
                item.unlimited = True
                return True
            q = parse_qty_int(s)
            if q is not None:
                item.unlimited = False
                item.quantity = q
                return True
            return False
        return False

    def _field_is_valid(self, col_name: str, text: str) -> bool:
        if col_name == "label":
            return True
        if col_name == "price":
            try:
                parse_price(text)
                return True
            except ValueError:
                return False
        if not text.strip():
            # Blank Length / Width / Qty is an incomplete field, never silently ignored.
            return False
        if col_name in ("length", "width"):
            try:
                return parse_mm(text) > 0
            except ValueError:
                return False
        if col_name == "qty":
            return (self.allow_unlimited and is_unlimited_text(text)) or parse_qty_int(text) is not None
        return True

    # ------------------------------------------------------------- undo hook

    def _notify_before_change(self, coalesce_session: bool = False) -> None:
        """Notify owner before mutating model data so it can snapshot for Ctrl+Z.

        When ``coalesce_session`` is True, at most one snapshot is taken per open
        cell-editor session (so typing a whole value undoes as a single step).
        """
        if coalesce_session and self._edit_undo_pushed:
            return
        if self.on_before_change is not None:
            self.on_before_change()
        if coalesce_session:
            self._edit_undo_pushed = True

    # ------------------------------------------------------------- grain edit

    def set_grain_at_row(self, row: int, grain: Grain) -> None:
        item = self.item_at_row(row)
        if item is not None:
            if item.grain != grain:
                self._notify_before_change()
            item.grain = grain
            self._update_cell_display(row, self.grain_col, grain_cell_text(grain))
            self.on_items_changed()
        else:
            if self._draft["grain"] != grain.value:
                self._notify_before_change()
            self._draft["grain"] = grain.value
            self._update_cell_display(row, self.grain_col, grain_cell_text(grain))

    def cycle_grain_at_row(self, row: int) -> None:
        item = self.item_at_row(row)
        cur = item.grain if item is not None else Grain.from_str(self._draft["grain"])
        self.set_grain_at_row(row, GRAIN_NEXT[cur])

    def toggle_unlimited_at_row(self, row: int) -> None:
        if not self.allow_unlimited:
            return
        item = self.item_at_row(row)
        if item is not None:
            self._notify_before_change()
            item.unlimited = not getattr(item, "unlimited", False)
            self._update_cell_display(row, 3, self._cell_value_for_item(item, "qty"))
            self.on_items_changed()

    # -------------------------------------------------------------- keyboard

    def _editor_replace_selection(self, text: str) -> None:
        ed = self._editor
        if ed is None:
            return
        sel = ed.selection
        if sel.is_empty:
            ed.insert_text_at_cursor(text)
        else:
            ed.replace(text, *sel)

    def _apply_editor_edit_via_input(self, mutate: Callable[[], Any]) -> None:
        mutate()
        if self._editor is not None:
            self.editor_input_changed(self._editor.value)

    def on_key(self, event: events.Key) -> None:
        # An editor session is open on this table. Key events sent to the table here
        # (notably fast keystrokes batched by the terminal before focus switched to
        # the Input overlay) belong to the editor — forward them instead of dropping
        # or closing the editor.
        if event.key.startswith("alt+") or event.key in (
            "inverted_exclamation_mark",
            "trade_mark_sign",
            "cent_sign",
            "infinity",
        ):
            return
        if self._editing_coord is not None and self._editor is not None:
            event.stop()
            event.prevent_default()
            ed = self._editor
            if event.key == "enter":
                self.finish_editor(move="right", focus_table=True, open_next=True)
            elif event.key == "escape":
                self.cancel_editor()
            elif event.key in ("tab", "shift+tab"):
                self.finish_editor(
                    move="right" if event.key == "tab" else "left",
                    focus_table=True,
                    open_next=True,
                )
            elif event.key == "backspace":
                if ed.selection.is_empty and ed.cursor_position == 0:
                    pass
                else:
                    self._apply_editor_edit_via_input(lambda: ed.action_delete_left())
            elif event.key == "delete":
                self._apply_editor_edit_via_input(lambda: ed.action_delete_right())
            elif event.is_printable and event.character and not event.key.startswith("ctrl"):
                self._apply_editor_edit_via_input(lambda ch=event.character: self._editor_replace_selection(ch))
            return

        # When the overlay Input has focus, key events belong to the Input.
        if self._editor is not None and self.app.focused is self._editor:
            return

        r = self.cursor_row
        c = self.cursor_column
        if r is None or c is None or self.row_count == 0:
            return
        c = max(0, min(c, len(self.col_names) - 1))

        if event.key == "tab":
            event.stop()
            event.prevent_default()
            # Never trap focus on the blank bottom row: Tab moves on to the next control.
            if self.item_at_row(r) is None:
                self._focus_adjacent(1)
                return
            nc = c + 1
            nr = r
            if nc >= len(self.col_names):
                nc = 0
                nr = min(r + 1, len(self.get_items()))
            self.move_cursor(row=nr, column=nc, animate=False, scroll=True)
            return
        if event.key == "shift+tab":
            event.stop()
            event.prevent_default()
            if self.item_at_row(r) is None or (r == 0 and c == 0):
                self._focus_adjacent(-1)
                return
            nc = c - 1
            nr = r
            if nc < 0:
                nc = self.grain_col
                nr = max(0, r - 1)
            self.move_cursor(row=nr, column=nc, animate=False, scroll=True)
            return

        if event.key in ("delete", "backspace"):
            event.stop()
            event.prevent_default()
            self.clear_cell(r, c)
            return
        if event.key in ("ctrl+delete", "ctrl+x"):
            event.stop()
            event.prevent_default()
            self.delete_row(r)
            return

        if c == self.grain_col:
            if event.key == "space":
                event.stop()
                event.prevent_default()
                self.cycle_grain_at_row(r)
                return
            if event.key == "enter":
                event.stop()
                event.prevent_default()
                nr = min(r + 1, len(self.get_items()))
                self.move_cursor(row=nr, column=0, animate=False, scroll=True)
                self.open_editor(Coordinate(nr, 0), text=None)
                return
            if event.character and event.character.lower() in ("l", "w", "n", "-"):
                event.stop()
                event.prevent_default()
                mapping = {"l": Grain.LENGTH, "w": Grain.WIDTH, "n": Grain.NONE, "-": Grain.NONE}
                self.set_grain_at_row(r, mapping[event.character.lower()])
                return
            return

        if c == 3 and self.allow_unlimited and event.character and event.character.lower() == "u":
            event.stop()
            event.prevent_default()
            self.toggle_unlimited_at_row(r)
            return

        # Printable characters overwrite the cell and start editing immediately.
        if event.is_printable and event.character and not event.key.startswith(("ctrl", "alt")):
            event.stop()
            event.prevent_default()
            self.open_editor(Coordinate(r, c), text=event.character)
            return

    def _focus_adjacent(self, direction: int) -> None:
        """Move focus to the next/previous focusable widget on the screen."""
        # Use Textual's built-in focus chain navigation (skips hidden widgets cleanly).
        try:
            if direction > 0:
                self.screen.focus_next()
            else:
                self.screen.focus_previous()
        except Exception:
            pass

    @on(DataTable.CellSelected)
    def _cell_selected(self, event: DataTable.CellSelected) -> None:
        if self._suspend_events:
            return
        r, c = event.coordinate.row, event.coordinate.column
        if c == self.grain_col:
            return
        self.open_editor(Coordinate(r, c), text=None)

    @staticmethod
    def _parse_grain_text(text: str) -> Grain | None:
        s = text.strip().lower()
        if s in ("l", "len", "length", "↔", "↔ len"):
            return Grain.LENGTH
        if s in ("w", "wid", "width", "↕", "↕ wid"):
            return Grain.WIDTH
        if s in ("n", "none", "—", "-", "any"):
            return Grain.NONE
        return None

    @staticmethod
    def _apply_draft_to_item(item: Any, draft: dict[str, str], allow_unlimited: bool) -> None:
        item.label = draft["label"]
        for name in ("length", "width"):
            try:
                setattr(item, name, parse_mm(draft[name]))
            except ValueError:
                pass
        try:
            item.price = parse_price(draft.get("price", ""))
        except ValueError:
            pass
        qtext = draft["qty"].strip()
        if allow_unlimited and (is_unlimited_text(qtext) or qtext.lower() == "u"):
            item.unlimited = True
        else:
            q = parse_qty_int(qtext)
            if q is not None:
                item.quantity = q
                item.unlimited = False

    def _promote_draft_silent(self) -> Any:
        item = self._new_item()
        self._apply_draft_to_item(item, self._draft, self.allow_unlimited)
        self.get_items().append(item)
        self._draft = self._empty_draft(Grain.from_str(self._draft["grain"]))
        return item

    def _write_cell_direct(self, row: int, col: int, text: str) -> None:
        items = self.get_items()
        if col == self.grain_col:
            g = self._parse_grain_text(text)
            if g is not None:
                if row < len(items):
                    items[row].grain = g
                else:
                    self._draft["grain"] = g.value
            return
        col_name = self.col_names[col]
        if row >= len(items):
            # Only write into the current blank bottom draft row
            if text:
                self._draft[col_name] = text
                if self._draft_has_content():
                    self._promote_draft_silent()
            return
        item = items[row]
        if col_name == "qty" and self.allow_unlimited and text.strip().lower() == "u":
            text = "∞"
        self._apply_field_to_item(item, col_name, text)

    def on_paste(self, event: events.Paste) -> None:
        # When the cell Input overlay has focus, its own _on_paste handles and stops the event.
        if self._editor is not None and self.app.focused is self._editor:
            return
        event.stop()
        event.prevent_default()
        text = event.text.replace("\r\n", "\n").replace("\r", "\n")
        if not text.strip():
            return
        lines = text.split("\n")
        while lines and not lines[-1].strip():
            lines.pop()
        r0 = self.cursor_row if self.cursor_row is not None else 0
        c0 = self.cursor_column if self.cursor_column is not None else 0

        if len(lines) == 1 and "\t" not in lines[0]:
            # Single value: paste into current cell and keep editing there.
            if c0 == self.grain_col:
                g = self._parse_grain_text(lines[0])
                if g is not None:
                    self.set_grain_at_row(r0, g)
                return
            self.open_editor(Coordinate(r0, min(c0, self.grain_col - 1)), text=lines[0].strip())
            return

        # Multi-cell (spreadsheet TSV) paste starting at the cursor cell.
        self._notify_before_change()
        for dr, line in enumerate(lines):
            for dc, val in enumerate(line.split("\t")):
                cc = c0 + dc
                if cc >= len(self.col_names):
                    break
                self._write_cell_direct(r0 + dr, cc, val.strip())

        items_len = len(self.get_items())
        target_r = min(r0 + len(lines), items_len)
        self._rebuild_rows(target_r, min(c0, self.grain_col))
        self.move_cursor(row=target_r, column=min(c0, self.grain_col), animate=False, scroll=True)
        self.on_items_changed()

    async def on_click(self, event: events.Click) -> None:
        meta = event.style.meta if event.style else {}
        row_meta = meta.get("row", -1)
        col_meta = meta.get("column", -1)
        if row_meta is None or col_meta is None or meta.get("out_of_bounds", False):
            return
        if row_meta >= 0 and col_meta == self.grain_col:
            self.move_cursor(row=row_meta, column=self.grain_col, animate=False, scroll=False)
            self.cycle_grain_at_row(row_meta)

    # -------------------------------------------------------------- cell ops

    def clear_cell(self, row: int, col: int) -> None:
        col_name = self.col_names[col]
        item = self.item_at_row(row)
        if item is None:
            if col != self.grain_col and self._draft.get(col_name, ""):
                self._notify_before_change()
            if col != self.grain_col:
                self._draft[col_name] = ""
                self._update_cell_display(row, col, "")
            return
        self._notify_before_change()
        if col_name == "label":
            item.label = ""
        elif col_name == "length":
            item.length = 0.0
        elif col_name == "width":
            item.width = 0.0
        elif col_name == "price":
            item.price = 0.0
        elif col_name == "qty":
            item.quantity = 0
            if self.allow_unlimited:
                item.unlimited = False
        else:
            item.grain = Grain.NONE
        self._update_cell_display(row, col, self._cell_value_for_item(item, col_name))
        # Only remove the row when the user wiped ALL identifying/size fields
        # (Label, Length, Width all empty) — an explicit row clear. Partially
        # filled rows always stay in the model so Optimize flags them with an error.
        if not (item.label or "").strip() and item.length <= 0 and item.width <= 0:
            self.get_items().remove(item)
            self._rebuild_rows(min(row, len(self.get_items())), self.cursor_column or 0)
        self.on_items_changed()

    # --------------------------------------------------------- validation

    def editor_only_errors(self) -> list[str]:
        """Errors visible in the currently open cell editor that have not entered the model.

        E.g. typing ``abc`` or ``$12`` over an existing Length/Price leaves the old
        model value untouched; without checking the editor text, Optimize would
        silently run on stale values.
        """
        if self._editor is None or self._editing_coord is None:
            return []
        r, c = self._editing_coord.row, self._editing_coord.column
        col_name = self.col_names[c]
        text = self._editor.value
        noun = "Lumber" if self.kind == "stock" else "Part"
        item = self.item_at_row(r)
        tag = (item.label.strip() if item is not None and (item.label or "").strip() else f"row {r + 1}")
        if not self._field_is_valid(col_name, text):
            return [f"{noun} row {r + 1} ({tag}): {col_name.capitalize()} value {text!r} is invalid or empty"]
        return []

    def delete_row(self, row: int) -> None:
        items = self.get_items()
        item = self.item_at_row(row)
        if item is None:
            if self._draft_has_content():
                self._notify_before_change()
            grain = self._draft["grain"]
            self._draft = self._empty_draft(Grain.from_str(grain))
            self._rebuild_rows(row, self.cursor_column or 0)
            return
        self._notify_before_change()
        if self._editing_row_key == item.uid:
            self._close_editor_widget()
        items.remove(item)
        self._rebuild_rows(min(row, len(items)), self.cursor_column or 0)
        self.on_items_changed()

    # ----------------------------------------------------------- cell editor

    def open_editor(self, coord: Coordinate, text: str | None = None) -> None:
        if self._editor is None or self.screen is None:
            return
        r, c = coord.row, coord.column
        if not (0 <= c < self.grain_col) or not (0 <= r <= len(self.get_items())):
            return
        if self._editing_coord is not None:
            self._close_editor_widget()
        self._promoted_during_edit = False
        self._edit_undo_pushed = False

        self.move_cursor(row=r, column=c, animate=False, scroll=True)
        item = self.item_at_row(r)
        is_draft = item is None
        row_key = "__draft__" if is_draft else item.uid
        col_name = self.col_names[c]

        if is_draft:
            snap = ("draft", col_name, self._draft.get(col_name, ""))
        elif col_name == "qty":
            snap = ("item_qty", item.uid, item.quantity, getattr(item, "unlimited", False))
        else:
            snap = ("item", item.uid, col_name, getattr(item, col_name))

        self._editing_coord = Coordinate(r, c)
        self._editing_row_key = row_key
        self._editing_snapshot = snap

        value = self._current_field_text(r, c) if text is None else text
        self._editor.display = True
        self._editor.remove_class("-invalid", "-valid")
        self._position_overlay()
        self._suspend_events = True
        try:
            self._editor.value = value
            if text is None and value:
                self._editor.selection = Selection(0, len(value))
            else:
                self._editor.selection = Selection.cursor(len(value))
        finally:
            self._suspend_events = False
        self.app.set_focus(self._editor)
        # Commit the initial value synchronously so the first keystroke in a blank row
        # immediately promotes the draft without waiting for async message delivery.
        if text is not None:
            self.editor_input_changed(value)
        self._start_pos_timer()
        self.call_after_refresh(self._position_overlay)

    def _start_pos_timer(self) -> None:
        if self._pos_timer is None:
            self._pos_timer = self.set_interval(0.03, self._position_overlay)

    def _stop_pos_timer(self) -> None:
        if self._pos_timer is not None:
            self._pos_timer.stop()
            self._pos_timer = None

    def _position_overlay(self) -> None:
        if self._editor is None or self._editing_coord is None:
            return
        if not self.display or self.size.width <= 0:
            self._editor.display = False
            return
        cr = self._get_cell_region(self._editing_coord)
        sx = int(self.content_region.x + cr.x - self.scroll_offset.x)
        sy = int(self.content_region.y + cr.y - self.scroll_offset.y)
        self._editor.styles.width = max(6, int(cr.width))
        self._editor.styles.height = 1
        self._editor.styles.offset = (max(0, sx), max(0, sy))
        self._editor.display = True

    def _close_editor_widget(self, hide_only: bool = False) -> None:
        self._editing_coord = None
        self._editing_row_key = None
        self._editing_snapshot = None
        self._edit_undo_pushed = False
        self._stop_pos_timer()
        if self._editor is not None:
            self._editor.display = False

    def editor_input_changed(self, text: str) -> None:
        if self._editing_coord is None or self._editing_row_key is None or self._editor is None:
            return
        col = self._editing_coord.column
        col_name = self.col_names[col]

        valid = self._field_is_valid(col_name, text)
        if self._editor_value_differs(text, col_name, valid):
            self._notify_before_change(coalesce_session=True)

        self._editor.set_class(not valid, "-invalid")

        if self._editing_row_key == "__draft__":
            self._draft[col_name] = text
            self._update_cell_display(self._editing_coord.row, col, self._cells_for_draft()[col])
            if self._draft_has_content():
                self._promote_draft(col)
            return

        item = next((it for it in self.get_items() if it.uid == self._editing_row_key), None)
        if item is None:
            return
        if self._apply_field_to_item(item, col_name, text):
            self._update_cell_display(
                self._editing_coord.row, col, self._cell_value_for_item(item, col_name)
            )
            self.on_items_changed()

    def _editor_value_differs(self, text: str, col_name: str, valid: bool) -> bool:
        """True if applying ``text`` would change model/draft state (used for undo snapshots)."""
        if self._editing_row_key == "__draft__":
            return text != self._draft.get(col_name, "")
        item = next((it for it in self.get_items() if it.uid == self._editing_row_key), None)
        if item is None:
            return False
        if col_name == "label":
            return text != (item.label or "")
        if col_name in ("length", "width"):
            s = text.strip()
            if not s:
                return float(getattr(item, col_name) or 0.0) != 0.0
            if not valid:
                return False
            try:
                new_val = parse_mm(text)
            except ValueError:
                return False
            return abs(new_val - float(getattr(item, col_name))) >= 1e-9
        if col_name == "price":
            try:
                new_val = parse_price(text)
            except ValueError:
                return False
            return abs(new_val - float(item.price)) >= 1e-9
        if col_name == "qty":
            s = text.strip()
            if not s:
                return item.quantity != 0 or bool(getattr(item, "unlimited", False))
            if not valid:
                return False
            if self.allow_unlimited and (is_unlimited_text(s) or s.lower() == "u"):
                return not getattr(item, "unlimited", False)
            q = parse_qty_int(s)
            if q is None:
                return False
            return item.quantity != q or getattr(item, "unlimited", False)
        return False

    def _draft_has_content(self) -> bool:
        return bool(
            self._draft["label"].strip()
            or self._draft["length"].strip()
            or self._draft["width"].strip()
            or self._draft["qty"].strip()
            or self._draft.get("price", "").strip()
        )

    def _promote_draft(self, current_col: int) -> None:
        assert self._editing_coord is not None
        r = self._editing_coord.row
        item = self._new_item()
        self._apply_draft_to_item(item, self._draft, self.allow_unlimited)

        self.get_items().append(item)
        self._promoted_during_edit = True
        self._draft = self._empty_draft(Grain.from_str(self._draft["grain"]))

        self._editing_row_key = item.uid
        col_name = self.col_names[current_col]
        if col_name == "qty":
            self._editing_snapshot = ("item_qty", item.uid, item.quantity, getattr(item, "unlimited", False))
        else:
            self._editing_snapshot = ("item", item.uid, col_name, getattr(item, col_name))
        self._rebuild_rows(r, current_col, keep_scroll=True)
        self._position_overlay()
        if self.app.focused is not self._editor:
            self.app.set_focus(self._editor)
        self.on_items_changed()

    def finish_editor(self, move: str | None = "right", focus_table: bool = True, open_next: bool = False) -> None:
        if self._editing_coord is None:
            return
        # Flush the exact visible editor text synchronously before moving/closing.
        if self._editor is not None and self._editing_row_key is not None:
            self.editor_input_changed(self._editor.value)
        coord = self._editing_coord

        # Remove an item that ended up completely empty (cleared back out).
        item = self.item_at_row(coord.row)
        if (
            item is not None
            and self._editing_row_key == item.uid
            and not item.label.strip()
            and item.length <= 0
            and item.width <= 0
        ):
            self.get_items().remove(item)
            self.on_items_changed()

        r, c = coord.row, coord.column
        if move == "right":
            if c + 1 < len(self.col_names):
                nr, nc = r, c + 1
            else:
                nr, nc = min(r + 1, len(self.get_items())), 0
        elif move == "left":
            if c - 1 >= 0:
                nr, nc = r, c - 1
            else:
                nr, nc = max(0, r - 1), self.grain_col - 1
        else:
            nr, nc = r, c
        nr = max(0, min(nr, len(self.get_items())))

        will_open_next = open_next and nc < self.grain_col
        # Clear state first (without hiding overlay if we immediately reopen next cell).
        self._editing_coord = None
        self._editing_row_key = None
        self._editing_snapshot = None
        self._promoted_during_edit = False

        if will_open_next:
            self.move_cursor(row=nr, column=nc, animate=False, scroll=True)
            self.open_editor(Coordinate(nr, nc), text=None)
            return

        self._stop_pos_timer()
        if self._editor is not None:
            self._editor.display = False
        if focus_table:
            self.app.set_focus(self)
        self.move_cursor(row=nr, column=nc, animate=False, scroll=True)

    def cancel_editor(self) -> None:
        if self._editing_coord is None:
            return
        coord = self._editing_coord
        snap = self._editing_snapshot
        was_promoted = self._promoted_during_edit
        self._close_editor_widget()
        self._promoted_during_edit = False
        self.app.set_focus(self)

        if was_promoted and snap is not None and snap[0] in ("item", "item_qty"):
            uid = snap[1]
            items = self.get_items()
            for idx in range(len(items) - 1, -1, -1):
                if items[idx].uid == uid:
                    items.pop(idx)
                    break
            self._rebuild_rows(min(coord.row, len(self.get_items())), coord.column, keep_scroll=True)
            self.on_items_changed()
            return

        if snap is not None:
            kind = snap[0]
            if kind == "draft":
                _, col_name, orig_text = snap
                self._draft[col_name] = orig_text
                self._update_cell_display(coord.row, self.col_names.index(col_name), orig_text)
            elif kind == "item_qty":
                _, uid, qty, unlim = snap
                items = self.get_items()
                for idx, item in enumerate(items):
                    if item.uid == uid:
                        item.quantity, item.unlimited = qty, unlim
                        self._update_cell_display(idx, 3, self._cell_value_for_item(item, "qty"))
                        self.on_items_changed()
                        break
            elif kind == "item":
                _, uid, col_name, orig_val = snap
                items = self.get_items()
                for idx, item in enumerate(items):
                    if item.uid == uid:
                        setattr(item, col_name, orig_val)
                        self._update_cell_display(
                            idx, self.col_names.index(col_name), self._cell_value_for_item(item, col_name)
                        )
                        self.on_items_changed()
                        break

        # If reverting left the edited item completely empty, drop it from the list again.
        edited_uid = None
        if snap is not None and snap[0] in ("item", "item_qty"):
            edited_uid = snap[1]
        if edited_uid is not None:
            items = self.get_items()
            for idx in range(len(items) - 1, -1, -1):
                it = items[idx]
                if it.uid == edited_uid and it.length <= 0 and it.width <= 0 and not (it.label or "").strip():
                    items.pop(idx)
                    break
            self._rebuild_rows(min(coord.row, len(self.get_items())), coord.column, keep_scroll=True)
        self.move_cursor(row=min(coord.row, len(self.get_items())), column=coord.column, animate=False, scroll=True)
