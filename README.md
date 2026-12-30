# CutList Optimizer TUI

A terminal cut list optimizer with optional grain matching, accurate saw kerf, guillotine (table-saw) or CNC nesting layouts, and visual diagrams with step-by-step cut instructions.

Everything is in **millimetres (mm)** — tables, kerf, trim, diagrams, cut steps, and exported reports/CSVs.

## Install it

Install once with [pipx](https://pipx.pypa.io/) so `CutList` is available from **any directory**:

```bash
pipx install .                              # from a local checkout
# or straight from GitHub after it is pushed:
pipx install git+https://github.com/jacobv95/CutList.git
```

Then run from anywhere:

```bash
CutList                  # also available as lowercase `cutlist`
CutList --demo
CutList --load /path/to/project.json
```

To update later: `pipx upgrade cutlist-tui`. To uninstall: `pipx uninstall cutlist-tui`.

<details>
<summary>Other run options (from this folder)</summary>

```bash
./run.sh                     # uses/creates the local .venv
.venv/bin/CutList            # or .venv/bin/cutlist, or .venv/bin/python -m cutlist
python3 -m pip install --user .   # installs ~/.local/bin/CutList
```

</details>

Useful flags:

- **(no flags)** — start with a **blank project** (empty Lumber and Parts tables with the blank bottom row ready to type into).
- `--demo` — start with a built-in demo project (plywood sheets + pine boards with grain).
- `--load project.json` — load a saved JSON project on startup (and restore its unsaved autosave, if any).
- `--no-autosave` — disable per-file autosave reads and writes.

Inside the app, **Ctrl+D** also loads the demo at any time.

### Per-file autosave

Each opened/saved `.json` project gets its own autosave file named after the SHA-256 hash of its resolved path in `~/.local/share/cutlist-tui/<hash>.json`.

- While a file is open, **every edit immediately updates only that file's hash-named autosave** (with an `• unsaved changes` marker on the `Open:` line).
- Reopening that file restores its unsaved changes automatically (if the autosave is newer than the file on disk); **Ctrl+S** clears that file's autosave.
- Editing a project with no open file (blank start, `--demo`, or Ctrl+D) does **not** write an autosave — save it as a `.json` file first.

## Basic workflow

1. **Type straight into the tables on the left** — there is no separate form or Add button.
   - Each table always has a **blank row at the bottom**.
   - As soon as you type anything into that blank row, it becomes a real entry and a new blank row appears underneath it.
   - **Lumber** columns are **Label · Length · Width · Qty · Price · Grain**; **Parts** columns are **Label · Length · Width · Qty · Grain** (Length and Width in mm).
   - New rows start with **Qty 1** and **Price 0**. **Price is a plain number only** — no `$`, `€`, currency codes, or unit text (e.g. `42.5` is valid; `$42.5` or `42.5 EUR` is rejected).
   - **Strict validation — nothing is skipped**: every row must have a non-empty Label, Length > 0 mm, Width > 0 mm, Qty ≥ 1 (or unlimited `∞` on Lumber), and a valid non-negative plain-number Price. If any row is left partially filled or invalid (including invalid text still sitting in an open cell editor such as `abc` or `$20`), pressing **Optimize** shows an **error notification listing every bad row/field** and input **assertions** (`FieldValidationError`, both an `AssertionError` and a `ValueError`) stop `optimize()`. Fill in the missing fields or delete the row with **Ctrl+X**; clearing Label, Length and Width all together removes the row. Your focus stays exactly where you are working.
2. Set **Kerf (mm)** (saw blade thickness), **Trim (mm)** (edge margin trimmed off all 4 sides), **Cut mode** (`Guillotine cuts` for table/track saws, `Nesting (CNC)` for non-edge-to-edge nesting), **Goal** (`Least waste` / `Fewest sheets` / **`Lowest price`**), and **Effort** in the **Settings** pane (bottom of the left column). Pressing **Enter** in Kerf or Trim runs Optimize immediately; changing settings or running Optimize **never moves focus** (or switches panes on narrow screens) away from where you are typing.
   - **`Lowest price`** minimizes the total lumber spend (sum of `Price` of every board used) before falling back to area/sheet tie-breakers. Total price is shown in the summary bar (`Price <n>`), the report (`Total lumber price: <n>`), and CSV (`stock_price`) as a bare number with no units or currency symbols.
3. Press **F5** (or click **Optimize ▶**). Browse sheets in the *Sheets* list (`↑`/`↓`).

### Editing cells (spreadsheet style)

- **Click a cell** or just **start typing** on the highlighted cell to edit it. Typing overwrites; **Enter** or a **second click** opens the cell with its current value selected so you can replace or append.
- **Enter / Tab** commits and moves to the next cell (opening its editor); **Shift+Tab** moves back. Pressing **Tab on the blank bottom row** (or Shift+Tab on the very first cell) moves focus out to the next/previous control, so Tab never traps you on an empty row.
- On the **Grain** column: **click** or press **Space** to cycle `—` → `↔ len` → `↕ wid`, or press **l** (length ↔), **w** (width ↕), **n** (none). **Enter** on Grain jumps to the next row's Label and starts typing there.
- On stock **Qty**: press **u** (or type `∞` / `unlim`) to toggle unlimited stock.
- **Delete / Backspace** clears the current cell. Clearing Label + Length + Width all together (or Ctrl+X) removes the row; clearing just one field (e.g. Length or Qty) leaves the row incomplete so Optimize flags it with an error rather than skipping it. **Ctrl+X** (or **Ctrl+Delete**) deletes the whole row. **Esc** cancels an edit in progress.
- **Ctrl+Z** undoes edits (cell typing, grain changes, price edits, row deletes, pastes, kerf/trim and dropdown changes). **Ctrl+Y** / **Ctrl+Shift+Z** redoes.
- Invalid numbers (including prices with currency symbols or units) highlight the cell editor red and never overwrite your model value.
- **Paste** (`Ctrl+V` or terminal paste) works too: a single value goes into the current cell; tab-separated rows copied from a spreadsheet fill rows/columns starting at the cursor (Lumber order: Label, Length, Width, Qty, Price, Grain).

### Axes & grain convention

- **Length** runs horizontally (→, left to right); **Width** runs vertically (↓, top to bottom).
- Part grain `↔` (length) means the grain must run along the part's length; `↕` (width) along its width; `—` allows free rotation.
- If the stock has a grain direction, each part is oriented (rotating 90° if needed) so its grain matches the stock's grain. If stock grain is `—`, grain imposes no rotation constraint.

### Reading the layout and cut sequence

- **Full sheet, true aspect ratio**: the diagram always draws the complete stock sheet at its true proportions with partial **length** ticks along the top ruler and partial **width** ticks along the left ruler. The rulers touch the sheet edges directly (`┌` is the `(0, 0)` origin of the sheet). Press **Alt+5** to toggle stretch-to-fill.
- **Diagram pane layout and focus flow**: one framed **Diagram pane** groups the **Sheets list** (left), the to-scale sheet canvas, the **Cut Sequence / Parts on Sheet** tabs, and the **list below** them. The sheet canvas itself is display-only and **never receives focus** (Tab and arrow keys always skip it).
  - **Sheets list** —`→` (Right)→ **Cut Sequence / Parts on Sheet tab bar** —`↓` (Down)→ **list below** (`Cut Sequence` options or `Parts on Sheet` table).
  - On the tab bar, `←` / `→` switch tabs; `←` while on the first tab returns to the Sheets list.
  - In the list below, `↑` from the first row returns to the tab bar and `←` returns to the Sheets list (for the parts table once scrolled back to horizontal origin).
  - `Tab` / `Shift+Tab` move through **Sheets list → tab bar → list below** without ever stopping on the canvas.
- **Offcuts** (leftover uncut lumber) are filled with a warm **wood / lumber color** and labelled with their dimensions when large enough.
- **Edge trim and saw kerf** are both drawn in **solid black** (`#000000`). The trim band runs all around the sheet (always at least 1 pixel thick when trim > 0 so even small trims like 5 mm stay visible). With Trim > 0, the **first four steps of the Cut Sequence** are explicit edge-trim cuts — top, bottom, left and right — shown in red when selected, producing the Blank that all parts are packed into. Saw kerf is inside each removed trim strip.
- **No outlines** are drawn around pieces: panels are solid fills and neighbouring pieces get contrasting colors. Saw kerf is drawn from the cut tree as a single uniform 1-pixel black channel between cut neighbours — every kerf joint has identical thickness on screen (even for 1 mm kerf), and zero-kerf cuts touch flush.
- Every cut in **Guillotine** mode goes edge-to-edge across a named rectangular workpiece (`Sheet` / `Blank` for the trimmed starting rectangle, then `A`, `B`, `C`, … for pieces produced by earlier cuts):
  - `Vert @ X from left` — saw cut straight down parallel to the left edge, measured to the **near side of the blade** from the workpiece's left edge (kerf falls between the two pieces).
  - `Horiz @ Y from top` — cut straight across parallel to the top edge, Y from the workpiece's top edge.
  - `★` marks a finished part; `A (860×1220)` names a workpiece to cut in a later numbered step; `Offcut` marks leftover stock you can keep.
- **Red cut-line preview**: the **Cut Sequence** list shows one selectable entry per cut step. Click an entry (or focus the list and press `↑`/`↓`) to draw **that exact cut** as a bright **red** line (`#ff0000`) across the workpiece on the diagram, with a `▶` marker on the selected step.
  - **Global and local cut coordinates** appear directly below the Cut Sequence list while a red line is shown (all in mm):
    - **Global** (`Global X=…` or `Global Y=…` and `(x1,y1)→(x2,y2)`): cut position and both line endpoints measured from the **sheet top-left origin `(0, 0)`**.
    - **Local** (`Local x=…` or `Local y=…` and `(x1,y1)→(x2,y2)`): cut offset and endpoints relative to the **cut workpiece/subpanel's own top-left corner `(0, 0)`**.
    - A third line gives the workpiece's global origin, size (`W×H`), and kerf.
  - Press **Alt+3** to focus the Diagram pane (its Sheets list), then **`→`** to reach the *Cut Sequence* tab bar and **`↓`** to enter the Cut Sequence list; **`↑` / `↓`** in the list steps through cuts one by one with the red line and `Cut k/N` subtitle following along.
  - Press **Esc** in the Cut Sequence list to clear the red line without moving focus. Changing sheets or re-optimizing resets the preview cleanly.
- **Parts on Sheet tab — part highlight and global coordinates**:
  - Highlight or click any row in the parts table (`↑`/`↓` in the table) to draw a bright **gold frame** (`#ffe600`) around that part on the full sheet diagram.
  - The `#part-coords` panel above the table shows all coordinates in the **global sheet coordinate system** (mm from sheet top-left `(0, 0)`): top-left `X` and `Y` from the left/top edges, top-left and bottom-right `(x, y)` corners, `W×H` size, and center point.
  - Press **Esc** in the parts table to clear the highlight. Selecting a red cut line and highlighting a part are **mutually exclusive** — switching between the *Cut Sequence* and *Parts on Sheet* tabs swaps cleanly between them, and none of these actions ever steals focus from what you are typing.

## Shortcuts

| Key | Action |
| --- | --- |
| `F5` / `Ctrl+R` | Optimize |
| `F2` | Cycle pane layout (split / results only / inputs only; handy on narrow terminals) |
| `Alt+1` | Focus **Lumber** pane (first cell of stock table; unhides input pane if hidden) |
| `Alt+2` | Focus **Parts** pane (first cell of parts table; unhides input pane if hidden) |
| `Alt+3` | Focus the **Diagram pane** on its **Sheets list** (unhides results pane if hidden); never focuses the canvas |
| `Alt+4` | Focus **Settings** pane (Kerf field, text selected; unhides input pane if hidden) |
| `Alt+5` | Toggle diagram true-aspect vs stretched scaling |
| `→` in Sheets list, `↓` on tab bar | Move focus **Sheets list → Cut Sequence / Parts on Sheet tab bar → list below** |
| `↑` / `↓` in *Cut Sequence* list | Step through cut steps and draw the selected cut in bright red with global + local mm coordinates (`Esc` clears) |
| `↑` / `↓` in *Parts on Sheet* table | Highlight the part with a gold frame and show its global sheet mm coordinates (`Esc` clears) |
| `Ctrl+Z` | Undo last edit (tables, kerf/trim, dropdowns) |
| `Ctrl+Y` / `Ctrl+Shift+Z` | Redo |
| `Ctrl+D` | Load demo project |
| `Ctrl+S` / `Ctrl+O` | Save / load project JSON via the **file explorer** |
| `Ctrl+E` | Export printable report (`.txt`) or spreadsheet (`.csv`), both in mm, via the file explorer |
| `F1` / `?` (Esc closes) | Help |
| `Delete` | Clear cell (when input tables focused) |
| `Ctrl+X` / `Ctrl+Delete` | Delete table row |
| `Ctrl+Q` | Quit (works everywhere, including inside input fields; unsaved changes are autosaved per open file) |

### Open file & file explorer

- The **Open:** line at the top of the app prints the path of the currently open project file (or `(unsaved project)` if none), plus an `• unsaved changes` marker once you edit it. `--load FILE.json` opens that file at startup.
- Once you open or save a file, **Save (`Ctrl+S`) defaults to overwriting that same file** — the explorer opens in its folder with its name prefilled. `Ctrl+O` and `Ctrl+E` also default to that file's location (`Ctrl+E` uses a `.txt` name).
- **Save / Load / Export** use a proper modal file explorer:
  - `↑` / `↓` browse folders and files (folders first). Project Save/Load shows **only `.json` files**; Export shows `.txt` / `.csv`.
  - `Enter` on a folder opens it; `Enter` on a file selects and confirms it (double-click works too).
  - `Backspace` (or **↑ Parent**) goes up one directory; `Tab` moves to the **Filename** field, where you can also type a full or relative path.
  - **Saving automatically adds `.json`** if you omit the extension (or replaces a different extension with `.json`). Loading rejects non-`.json` filenames.
  - `Esc` or **Cancel** closes the explorer without changing anything.

## Tests

```bash
.venv/bin/pytest -q
```
