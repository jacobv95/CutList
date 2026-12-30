"""Terminal half-block canvas for rendering cut layouts to scale."""

from __future__ import annotations

import math

from rich.style import Style
from rich.text import Text
from textual.widget import Widget

from cutlist.models import Cut, CutStep, Leaf, PlacedPart, SheetPlan, node_parts_count
from cutlist.units import MM, format_length

PART_COLORS = [
    "#4cc9f0",  # cyan
    "#80ed99",  # mint green
    "#ffd166",  # amber yellow
    "#b388eb",  # lavender
    "#ff9f68",  # peach orange
    "#64dfdf",  # aqua
    "#ff6b6b",  # coral red
    "#a9e34b",  # lime
    "#74c0fc",  # sky blue
    "#e599f7",  # orchid
    "#f2cc8f",  # sand
    "#f72585",  # magenta
]

BG = "#161a22"              # diagram canvas background outside the sheet frame
KERF_COLOR = "#000000"      # pure black: saw kerf channels AND edge trim band
TRIM_COLOR = KERF_COLOR     # trim uses the exact same color as kerfs
LUMBER_BG = "#8a7352"       # lumber wood background color — used ONLY for offcuts
OFFCUT_FG = "#1e160b"       # dark text drawn on lumber-colored offcuts
DIM_FG = "#9fb0c8"          # ruler tick labels and axis lines
RULER_BG = "#161a22"
CUT_LINE_COLOR = "#ff0000"  # bright red active cut line
PART_HIGHLIGHT_COLOR = "#ffe600"  # bright gold frame around the selected part


def _luminance(hex_color: str) -> float:
    h = hex_color.lstrip("#")
    r, g, b = (int(h[i : i + 2], 16) / 255.0 for i in (0, 2, 4))
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def text_color_for(bg_hex: str) -> str:
    return "#10131a" if _luminance(bg_hex) > 0.42 else "#ffffff"


class CutDiagram(Widget):
    """Draws a single sheet's cut layout scaled to fit while preserving aspect ratio."""

    DEFAULT_CSS = """
    CutDiagram {
        background: #161a22;
        width: 100%;
        height: 100%;
        border: none;
        padding: 0;
    }
    """

    # Display-only canvas: it must never receive focus via Tab, arrows, click, or hotkeys.
    can_focus = False

    def __init__(self, **kwargs) -> None:
        super().__init__(**kwargs)
        self.sheet: SheetPlan | None = None
        self.unit: str = MM
        self.stretch: bool = False
        self.kerf_mm: float = 0.0
        self.trim_mm: float = 0.0
        self._cache_key = None
        self._cache_lines: list[Text] = []
        self._pl_colors: list[str] = []
        self.highlighted_cut: CutStep | None = None
        self.cut_label: str = ""
        self.highlighted_part_index: int | None = None
        self._cut_pixel_spans: dict[tuple, tuple[str, int, int, int]] = {}
        self._update_border_subtitle()
        self.tooltip = "Diagram pane · Alt+3: focus sheets list · Alt+5: stretch/aspect"

    @property
    def highlighted_part(self) -> PlacedPart | None:
        if self.sheet is not None and self.highlighted_part_index is not None:
            if 0 <= self.highlighted_part_index < len(self.sheet.placements):
                return self.sheet.placements[self.highlighted_part_index]
        return None

    def _update_border_subtitle(self) -> None:
        hp = self.highlighted_part
        if hp is not None and not self.cut_label:
            p_lbl = hp.part_label + (f" #{hp.instance}" if hp.instance > 1 else "")
            self.border_subtitle = f"Part {p_lbl} · Alt+5: {'aspect' if self.stretch else 'stretch'}"
        elif self.cut_label:
            self.border_subtitle = f"{self.cut_label} · Alt+5: {'aspect' if self.stretch else 'stretch'}"
        elif self.stretch:
            self.border_subtitle = "Stretched · Alt+5: true aspect"
        else:
            self.border_subtitle = "True aspect · Alt+5: stretch"

    def set_sheet(
        self,
        sheet: SheetPlan | None,
        unit: str = MM,
        kerf: float | None = None,
        trim: float | None = None,
    ) -> None:
        if sheet is not self.sheet:
            self.highlighted_cut = None
            self.cut_label = ""
            self.highlighted_part_index = None
            self._update_border_subtitle()
        self.sheet = sheet
        self.unit = MM
        if sheet is not None:
            self.kerf_mm = float(kerf) if kerf is not None else self._infer_kerf(sheet)
            self.trim_mm = float(trim) if trim is not None else max(0.0, sheet.usable_x)
        else:
            self.kerf_mm = float(kerf) if kerf is not None else 0.0
            self.trim_mm = float(trim) if trim is not None else 0.0
        self._update_border_subtitle()
        self._pl_colors = self._compute_placement_colors(sheet) if sheet is not None else []
        self._cache_key = None
        self.refresh()

    def set_cut_highlight(self, step: CutStep | None, label: str = "") -> None:
        """Highlight a single cut step with a bright red line (never moves focus)."""
        self.highlighted_cut = step
        self.cut_label = label if step is not None else ""
        if step is not None:
            self.highlighted_part_index = None
        self._update_border_subtitle()
        self._cache_key = None
        self.refresh()

    def set_part_highlight(self, part: int | PlacedPart | None) -> None:
        """Highlight a placed part with a bright gold frame (never moves focus).

        ``part`` may be a placement index into ``self.sheet.placements``, a
        ``PlacedPart`` instance, or ``None`` to clear. Mutually exclusive with the
        red cut line highlight.
        """
        idx: int | None = None
        if part is not None and self.sheet is not None:
            if isinstance(part, int):
                if 0 <= part < len(self.sheet.placements):
                    idx = part
            else:
                for i, p in enumerate(self.sheet.placements):
                    if p is part or (
                        p.part_uid == part.part_uid
                        and abs(p.x - part.x) < 1e-6
                        and abs(p.y - part.y) < 1e-6
                        and p.instance == part.instance
                    ):
                        idx = i
                        break
        self.highlighted_part_index = idx
        if idx is not None:
            self.highlighted_cut = None
            self.cut_label = ""
        self._update_border_subtitle()
        self._cache_key = None
        self.refresh()

    @staticmethod
    def _cut_key(x: float, y: float, w: float, h: float, direction: str, offset: float) -> tuple:
        return (round(x, 3), round(y, 3), round(w, 3), round(h, 3), direction, round(offset, 3))

    @classmethod
    def _step_cut_key(cls, step: CutStep) -> tuple:
        return cls._cut_key(step.workpiece_x, step.workpiece_y, step.workpiece_w, step.workpiece_h, step.direction, step.offset)

    @staticmethod
    def _infer_kerf(sheet: SheetPlan) -> float:
        # Infer kerf from a pair of touching neighbours if settings were not passed in.
        ps = sheet.placements
        for a in ps:
            for b in ps:
                gx = b.x - (a.x + a.w)
                if 0 < gx <= 20 and abs(min(a.y + a.h, b.y + b.h) - max(a.y, b.y)) > 1:
                    return gx
                gy = b.y - (a.y + a.h)
                if 0 < gy <= 20 and abs(min(a.x + a.w, b.x + b.w) - max(a.x, b.x)) > 1:
                    return gy
        return 0.0

    @staticmethod
    def _compute_placement_colors(sheet: SheetPlan) -> list[str]:
        """Assign palette colors so touching or overlapping neighbours always contrast."""
        ps = sheet.placements
        n = len(ps)
        colors: list[str | None] = [None] * n

        def adjacent(a, b) -> bool:
            ax0, ay0, ax1, ay1 = a.x, a.y, a.x + a.w, a.y + a.h
            bx0, by0, bx1, by1 = b.x, b.y, b.x + b.w, b.y + b.h
            overlap_x = min(ax1, bx1) - max(ax0, bx0)
            overlap_y = min(ay1, by1) - max(ay0, by0)
            gap_x = max(bx0 - ax1, ax0 - bx1)
            gap_y = max(by0 - ay1, ay0 - by1)
            touching = (gap_x <= 30.0 and overlap_y > 1.0) or (gap_y <= 30.0 and overlap_x > 1.0)
            overlapping = overlap_x > 0.5 and overlap_y > 0.5
            return touching or overlapping

        order = sorted(range(n), key=lambda i: -(ps[i].w * ps[i].h))
        for i in order:
            used = {
                colors[j]
                for j in range(n)
                if colors[j] is not None and adjacent(ps[i], ps[j])
            }
            start = ps[i].color_index % len(PART_COLORS)
            chosen = None
            for k in range(len(PART_COLORS)):
                cand = PART_COLORS[(start + k) % len(PART_COLORS)]
                if cand not in used:
                    chosen = cand
                    break
            colors[i] = chosen or PART_COLORS[start]
        return [c for c in colors if c is not None]

    def _sheet_pixel_size(self, px_w: int, px_h: int, sw: float, sh: float) -> tuple[int, int, float, float]:
        """Sheet pixel size (spw, sph, scale_x, scale_y) fitting inside (px_w, px_h).

        ``sph`` is always an even number of half-block pixels so the sheet covers
        whole character rows exactly (no half-empty row above/below the rulers).
        """
        scale_x = (px_w / sw) if sw > 0 else 1.0
        scale_y = (px_h / sh) if sh > 0 else 1.0
        if not self.stretch:
            scale_x = scale_y = min(scale_x, scale_y)
        spw = max(2, min(px_w, int(round(sw * scale_x))))
        sph = max(4, min(px_h, int(round(sh * scale_y))))
        sph = max(2, (sph // 2) * 2)
        if sph > px_h:
            sph = max(2, (px_h // 2) * 2)
        return spw, sph, (spw / sw if sw > 0 else 1.0), (sph / sh if sh > 0 else 1.0)

    def _usable_pixel_bounds(
        self, sw: float, sh: float, spw: int, sph: int, scale_x: float, scale_y: float
    ) -> tuple[int, int, int, int]:
        """Pixel rectangle (tx0, ty0, tx1, ty1) of the usable blank inside the sheet."""
        assert self.sheet is not None
        l_mm = max(0.0, self.sheet.usable_x)
        t_mm = max(0.0, self.sheet.usable_y)
        r_mm = max(0.0, sw - (self.sheet.usable_x + self.sheet.usable_w))
        b_mm = max(0.0, sh - (self.sheet.usable_y + self.sheet.usable_h))

        tx0 = max(0, min(spw, int(round(l_mm * scale_x))))
        ty0 = max(0, min(sph, int(round(t_mm * scale_y))))
        tx1 = max(0, min(spw, int(round((self.sheet.usable_x + self.sheet.usable_w) * scale_x))))
        ty1 = max(0, min(sph, int(round((self.sheet.usable_y + self.sheet.usable_h) * scale_y))))
        # A positive trim smaller than a pixel must still be visible (>= 1 px strip).
        if l_mm > 1e-6 and spw >= 4:
            tx0 = max(1, tx0)
        if r_mm > 1e-6 and spw >= 4:
            tx1 = min(spw - 1, tx1)
        if t_mm > 1e-6 and sph >= 4:
            ty0 = max(1, ty0)
        if b_mm > 1e-6 and sph >= 4:
            ty1 = min(sph - 1, ty1)
        tx0 = max(0, min(spw - 1, tx0))
        tx1 = max(tx0 + 1, min(spw, tx1))
        ty0 = max(0, min(sph - 1, ty0))
        ty1 = max(ty0 + 1, min(sph, ty1))
        return tx0, ty0, tx1, ty1

    def _nest_free_rects(self, ux: float, uy: float, uw: float, uh: float, kerf: float) -> list[tuple[float, float, float, float]]:
        """Pairwise-disjoint leftover lumber rectangles (excluding part kerf allowances)."""
        assert self.sheet is not None
        ux_end, uy_end = ux + uw, uy + uh
        free: list[tuple[float, float, float, float]] = [(ux, uy, uw, uh)] if uw > 1e-6 and uh > 1e-6 else []
        eps = 1e-4
        for p in self.sheet.placements:
            rx0, ry0 = p.x, p.y
            rx1 = min(ux_end, p.x + p.w + kerf)
            ry1 = min(uy_end, p.y + p.h + kerf)
            new_free: list[tuple[float, float, float, float]] = []
            for (fx, fy, fw, fh) in free:
                fx_end, fy_end = fx + fw, fy + fh
                ix0, iy0 = max(fx, rx0), max(fy, ry0)
                ix1, iy1 = min(fx_end, rx1), min(fy_end, ry1)
                if ix1 <= ix0 + eps or iy1 <= iy0 + eps:
                    new_free.append((fx, fy, fw, fh))
                    continue
                if iy0 > fy + eps:
                    new_free.append((fx, fy, fw, iy0 - fy))
                if iy1 < fy_end - eps:
                    new_free.append((fx, iy1, fw, fy_end - iy1))
                if ix0 > fx + eps:
                    new_free.append((fx, iy0, ix0 - fx, iy1 - iy0))
                if ix1 < fx_end - eps:
                    new_free.append((ix1, iy0, fx_end - ix1, iy1 - iy0))
            free = [r for r in new_free if r[2] > eps and r[3] > eps]
        return free

    def _rasterize_pixels(
        self, sw: float, sh: float, spw: int, sph: int, scale_x: float, scale_y: float
    ) -> tuple[list[list[str]], dict[int, tuple[int, int, int, int]], list[tuple]]:
        """Paint sheet pixels and return (pbuf, part_pixel_rects, offcut_boxes).

        Color conventions:
        - Kerf channels and edge trim are pure black (``KERF_COLOR``).
        - Offcuts (leftover uncut lumber) use the lumber background color (``LUMBER_BG``).
        - Parts use contrasting palette colors, strictly inside the usable blank.
        """
        assert self.sheet is not None
        tx0, ty0, tx1, ty1 = self._usable_pixel_bounds(sw, sh, spw, sph, scale_x, scale_y)
        self._cut_pixel_spans = {}

        # Everything starts as pure black kerf/trim; offcuts and parts paint over interior only.
        pbuf = [[KERF_COLOR for _ in range(spw)] for _ in range(sph)]

        part_rects: dict[int, tuple[int, int, int, int]] = {}
        offcut_boxes: list[tuple] = []
        pl_index = {id(p): i for i, p in enumerate(self.sheet.placements)}

        def fill_usable(rx0: int, ry0: int, rx1: int, ry1: int, color: str) -> None:
            # Hard clamp to the usable blank so trim pixels are never overwritten.
            rx0 = max(tx0, min(tx1, rx0))
            rx1 = max(tx0, min(tx1, rx1))
            ry0 = max(ty0, min(ty1, ry0))
            ry1 = max(ty0, min(ty1, ry1))
            for yy in range(ry0, ry1):
                row = pbuf[yy]
                for xx in range(rx0, rx1):
                    row[xx] = color

        def draw_free(lw: float, lh: float, rx0: int, ry0: int, rx1: int, ry1: int) -> None:
            fill_usable(rx0, ry0, rx1, ry1, LUMBER_BG)
            if lw >= 40 and lh >= 40 and (rx1 - rx0) >= 2 and (ry1 - ry0) >= 2:
                offcut_boxes.append((lw * lh, lw, lh, max(tx0, rx0), max(ty0, ry0), min(tx1, rx1), min(ty1, ry1)))

        def split_span(span_px: int, frac: float, want_kerf: bool, first_has: bool, second_has: bool) -> tuple[int, int]:
            """Split span_px into (first_px, kerf_px) with uniform kerf_px in {0, 1}."""
            k = 1 if (want_kerf and span_px >= 2) else 0
            avail = max(0, span_px - k)
            frac_c = max(0.0, min(1.0, frac))
            f = int(round(avail * frac_c))
            if avail >= 2 and first_has and second_has:
                f = max(1, min(avail - 1, f))
            elif avail >= 1 and first_has and not second_has:
                f = max(1, f)
            elif avail >= 1 and second_has and not first_has:
                f = min(avail - 1, f)
            f = max(0, min(avail, f))
            return f, k

        def visit(node: object, rx0: int, ry0: int, rx1: int, ry1: int) -> None:
            if isinstance(node, Leaf):
                if node.kind == "part" and node.placement is not None:
                    pl = node.placement
                    idx = pl_index.get(id(pl))
                    col = (
                        self._pl_colors[idx]
                        if idx is not None and idx < len(self._pl_colors)
                        else PART_COLORS[pl.color_index % len(PART_COLORS)]
                    )
                    fill_usable(rx0, ry0, rx1, ry1, col)
                    if idx is not None and rx1 > rx0 and ry1 > ry0:
                        part_rects[idx] = (max(tx0, rx0), max(ty0, ry0), min(tx1, rx1), min(ty1, ry1))
                elif node.kind == "free":
                    draw_free(node.w, node.h, rx0, ry0, rx1, ry1)
                return
            if not isinstance(node, Cut) or rx1 <= rx0 or ry1 <= ry0:
                return
            first_has = node_parts_count(node.first) > 0
            second_has = node_parts_count(node.second) > 0
            key = self._cut_key(node.x, node.y, node.w, node.h, node.direction, node.offset)
            if node.direction == "V":
                denom = node.w - node.kerf
                frac = node.offset / denom if denom > 1e-9 else (node.offset / node.w if node.w > 0 else 0.5)
                fw_px, k_px = split_span(rx1 - rx0, frac, node.kerf > 0, first_has, second_has)
                kx0 = rx0 + fw_px
                kx1 = kx0 + k_px
                fill_usable(kx0, ry0, kx1, ry1, KERF_COLOR)
                col_px = max(tx0, min(tx1 - 1, kx0 + (k_px // 2 if k_px > 1 else 0)))
                self._cut_pixel_spans[key] = ("V", col_px, max(ty0, min(ty1, ry0)), max(ty0, min(ty1, ry1)))
                visit(node.first, rx0, ry0, kx0, ry1)
                visit(node.second, kx1, ry0, rx1, ry1)
            else:
                denom = node.h - node.kerf
                frac = node.offset / denom if denom > 1e-9 else (node.offset / node.h if node.h > 0 else 0.5)
                fh_px, k_px = split_span(ry1 - ry0, frac, node.kerf > 0, first_has, second_has)
                ky0 = ry0 + fh_px
                ky1 = ky0 + k_px
                fill_usable(rx0, ky0, rx1, ky1, KERF_COLOR)
                row_px = max(ty0, min(ty1 - 1, ky0 + (k_px // 2 if k_px > 1 else 0)))
                self._cut_pixel_spans[key] = ("H", row_px, max(tx0, min(tx1, rx0)), max(tx0, min(tx1, rx1)))
                visit(node.first, rx0, ry0, rx1, ky0)
                visit(node.second, rx0, ky1, rx1, ry1)

        if self.sheet.root is not None:
            visit(self.sheet.root, tx0, ty0, tx1, ty1)
        else:
            # Nesting (non-guillotine) layout:
            # 1. Paint leftover lumber rectangles (kerf allowance excluded) in lumber color.
            # 2. Paint parts on top, separated by a 1-px black kerf channel.
            ux, uy, uw, uh = self.sheet.usable_x, self.sheet.usable_y, self.sheet.usable_w, self.sheet.usable_h
            free_mm = self._nest_free_rects(ux, uy, uw, uh, self.kerf_mm)
            for (fx, fy, fw, fh) in free_mm:
                fx0 = max(tx0, min(tx1, int(round(fx * scale_x))))
                fy0 = max(ty0, min(ty1, int(round(fy * scale_y))))
                fx1 = max(tx0, min(tx1, int(round((fx + fw) * scale_x))))
                fy1 = max(ty0, min(ty1, int(round((fy + fh) * scale_y))))
                for yy in range(fy0, fy1):
                    for xx in range(fx0, fx1):
                        pbuf[yy][xx] = LUMBER_BG
                if fw >= 40 and fh >= 40 and (fx1 - fx0) >= 2 and (fy1 - fy0) >= 2:
                    offcut_boxes.append((fw * fh, fw, fh, fx0, fy0, fx1, fy1))

            rects = []
            for p in self.sheet.placements:
                x0 = max(tx0, min(tx1 - 1, int(round(p.x * scale_x)))) if spw > 0 else 0
                y0 = max(ty0, min(ty1 - 1, int(round(p.y * scale_y)))) if sph > 0 else 0
                x1 = max(x0 + 1, min(tx1, int(round((p.x + p.w) * scale_x)))) if spw > 0 else 0
                y1 = max(y0 + 1, min(ty1, int(round((p.y + p.h) * scale_y)))) if sph > 0 else 0
                rects.append([x0, y0, x1, y1])

            kerf_lines: list[tuple[str, int, int, int]] = []
            order = sorted(range(len(rects)), key=lambda i: (rects[i][1], rects[i][0]))
            for j in order:
                pj = self.sheet.placements[j]
                for i in range(len(rects)):
                    if i == j:
                        continue
                    pi = self.sheet.placements[i]
                    ri = rects[i]
                    rj = rects[j]
                    gap_x = pj.x - (pi.x + pi.w)
                    ovy_mm = min(pi.y + pi.h, pj.y + pj.h) - max(pi.y, pj.y)
                    if -0.5 <= gap_x <= 20.0 and ovy_mm > 1.0 and ri[2] <= rj[0] + 2 and ri[0] < rj[0]:
                        target_x0 = ri[2] + 1
                        if target_x0 <= rj[0] and tx0 <= target_x0 <= tx1 - 1:
                            rj[0] = target_x0
                            rj[2] = min(tx1, max(rj[0] + 1, rj[2]))
                    gap_y = pj.y - (pi.y + pi.h)
                    ovx_mm = min(pi.x + pi.w, pj.x + pj.w) - max(pi.x, pj.x)
                    if -0.5 <= gap_y <= 20.0 and ovx_mm > 1.0 and ri[3] <= rj[1] + 2 and ri[1] < rj[1]:
                        target_y0 = ri[3] + 1
                        if target_y0 <= rj[1] and ty0 <= target_y0 <= ty1 - 1:
                            rj[1] = target_y0
                            rj[3] = min(ty1, max(rj[1] + 1, rj[3]))

            for r in rects:
                r[0] = max(tx0, min(tx1 - 1, r[0]))
                r[1] = max(ty0, min(ty1 - 1, r[1]))
                r[2] = max(r[0] + 1, min(tx1, r[2]))
                r[3] = max(r[1] + 1, min(ty1, r[3]))

            for idx, (x0, y0, x1, y1) in enumerate(rects):
                p = self.sheet.placements[idx]
                col = (
                    self._pl_colors[idx]
                    if idx < len(self._pl_colors)
                    else PART_COLORS[p.color_index % len(PART_COLORS)]
                )
                for yy in range(y0, y1):
                    for xx in range(x0, x1):
                        pbuf[yy][xx] = col
                part_rects[idx] = (x0, y0, x1, y1)

            # Paint explicit 1-px black kerf lines on the gaps created between kerf neighbours.
            for i, pi in enumerate(self.sheet.placements):
                ra = rects[i]
                for j, pj in enumerate(self.sheet.placements):
                    if i == j:
                        continue
                    rb = rects[j]
                    gap_x = pj.x - (pi.x + pi.w)
                    ovy = min(ra[3], rb[3]) - max(ra[1], rb[1])
                    if abs(gap_x - self.kerf_mm) < 0.5 and ovy > 0 and rb[0] - ra[2] == 1:
                        kerf_lines.append(("V", ra[2], max(ra[1], rb[1]), min(ra[3], rb[3])))
                    gap_y = pj.y - (pi.y + pi.h)
                    ovx = min(ra[2], rb[2]) - max(ra[0], rb[0])
                    if abs(gap_y - self.kerf_mm) < 0.5 and ovx > 0 and rb[1] - ra[3] == 1:
                        kerf_lines.append(("H", ra[3], max(ra[0], rb[0]), min(ra[2], rb[2])))
            for direction, pos, a0, a1 in kerf_lines:
                if direction == "V" and 0 <= pos < spw:
                    for yy in range(max(0, a0), min(sph, a1)):
                        pbuf[yy][pos] = KERF_COLOR
                elif direction == "H" and 0 <= pos < sph:
                    for xx in range(max(0, a0), min(spw, a1)):
                        pbuf[pos][xx] = KERF_COLOR

        offcut_boxes.sort(key=lambda b: -b[0])
        return pbuf, part_rects, offcut_boxes

    def on_resize(self) -> None:
        self._cache_key = None
        self.refresh()

    def toggle_stretch(self) -> None:
        self.stretch = not self.stretch
        self._update_border_subtitle()
        self._cache_key = None
        self.refresh()

    def render(self) -> Text:
        w, h = self.size.width, self.size.height
        if w <= 0 or h <= 0:
            return Text("")
        key = (
            w, h, id(self.sheet), self.unit, self.stretch, self.kerf_mm, self.trim_mm,
            tuple(self._pl_colors), self._sheet_version(),
            self._step_cut_key(self.highlighted_cut) if self.highlighted_cut is not None else None,
            self.highlighted_part_index,
        )
        if self._cache_key == key and self._cache_lines:
            return self._lines_to_text()

        grid = self._build_grid(w, h)
        self._cache_key = key
        self._cache_lines = self._grid_to_lines(grid)
        return self._lines_to_text()

    def _build_grid(self, w: int, h: int) -> list[list[tuple[str, str | None, str | None]]]:
        # Sheet content occupies columns [left_pad, left_pad + spw) and rows
        # [top_pad, top_pad + sheet_rows) with NO gaps between it and its axis frame.
        left_pad = 8
        top_pad = 2          # row 0 = length labels, row 1 = horizontal axis line
        right_pad = 3        # room for right border corner at left_pad + spw
        bottom_pad = 2       # row below sheet = bottom axis line, plus 1 margin row
        avail_cw = max(4, w - left_pad - right_pad)
        avail_ch = max(1, h - top_pad - bottom_pad)
        px_w = avail_cw
        px_h = avail_ch * 2

        grid: list[list[tuple[str, str | None, str | None]]] = [
            [(" ", None, RULER_BG) for _ in range(w)] for _ in range(h)
        ]

        if self.sheet is None:
            msg = "No sheet selected — press F5 to optimize"
            if w > len(msg) + 4 and h > 2:
                x0 = (w - len(msg)) // 2
                for i, ch in enumerate(msg):
                    grid[h // 2][x0 + i] = (ch, DIM_FG, BG)
            return grid

        sw = self.sheet.stock.length
        sh = self.sheet.stock.width
        spw, sph, scale_x, scale_y = self._sheet_pixel_size(px_w, px_h, sw, sh)
        sheet_rows = max(1, sph // 2)

        pbuf, part_rects, offcut_boxes = self._rasterize_pixels(sw, sh, spw, sph, scale_x, scale_y)
        tx0, ty0, tx1, ty1 = self._usable_pixel_bounds(sw, sh, spw, sph, scale_x, scale_y)

        # Project sheet pixels onto half-block cells. Since sph is even, every row in
        # [top_pad, top_pad + sheet_rows) has both halves inside the sheet.
        for cy in range(sheet_rows):
            ty = cy * 2
            by = cy * 2 + 1
            row = top_pad + cy
            if row >= h:
                break
            for cx in range(min(avail_cw, spw)):
                col = left_pad + cx
                if col >= w:
                    continue
                tc = pbuf[ty][cx] if ty < sph else BG
                bc = pbuf[by][cx] if by < sph else BG
                if tc == bc:
                    grid[row][col] = (" ", None, tc)
                else:
                    grid[row][col] = ("▀", tc, bc)

        # Part labels on character rows lying entirely inside the part rectangle.
        for idx, p in enumerate(self.sheet.placements):
            if idx not in part_rects:
                continue
            ix0, iy0, ix1, iy1 = part_rects[idx]
            if ix1 <= ix0 or iy1 <= iy0:
                continue
            r_first = max(0, (iy0 + 1) // 2)
            r_last_excl = max(0, iy1 // 2)
            cy0 = top_pad + r_first
            cy1 = top_pad + r_last_excl
            cx0 = left_pad + ix0
            cx1 = left_pad + ix1
            bw = cx1 - cx0
            bh = cy1 - cy0
            if bw < 4 or bh < 1:
                continue

            color = (
                self._pl_colors[idx]
                if idx < len(self._pl_colors)
                else PART_COLORS[p.color_index % len(PART_COLORS)]
            )
            fg = text_color_for(color)
            label = p.part_label.strip() or "Part"
            grain = p.grain_symbol()
            dims = f"{format_length(p.w, self.unit)}×{format_length(p.h, self.unit)}"

            if bh >= 3:
                cand_lines = [label, dims] + ([grain] if grain else [])
            elif bh == 2:
                head = f"{label} {grain}" if grain else label
                cand_lines = [head if len(head) <= bw else label, dims]
            else:
                head = f"{label} {grain}" if grain else label
                cand_lines = [head]

            lines: list[str] = []
            for idx2, s in enumerate(cand_lines):
                if len(s) <= bw:
                    lines.append(s)
                elif idx2 == 0 and bw >= 4:
                    lines.append(s[: bw - 1] + "…")
            if not lines:
                continue

            n_lines = min(len(lines), bh)
            start_r = cy0 + max(0, (bh - n_lines) // 2)
            for i in range(n_lines):
                s = lines[i]
                tx = cx0 + max(1, (bw - len(s)) // 2) if bw > 4 else cx0
                for j, ch in enumerate(s):
                    rr, cc = start_r + i, tx + j
                    if cy0 <= rr < cy1 and cx0 < cc < cx1 and 0 <= rr < h and 0 <= cc < w:
                        grid[rr][cc] = (ch, fg, color)

        # Offcut labels on lumber-colored offcut regions (largest first, up to 4 that fit).
        placed_offcut_labels = 0
        for (_, fw_mm, fh_mm, rx0, ry0, rx1, ry1) in offcut_boxes:
            if placed_offcut_labels >= 4:
                break
            cx0 = left_pad + rx0
            cx1 = left_pad + rx1
            cy0 = top_pad + max(0, (ry0 + 1) // 2)
            cy1 = top_pad + max(0, ry1 // 2)
            bw = cx1 - cx0
            bh = cy1 - cy0
            if bw < 6 or bh < 1:
                continue
            dims = f"{format_length(fw_mm, self.unit)}×{format_length(fh_mm, self.unit)}"
            tag = f"offcut {dims}" if bw >= len(dims) + 9 else dims
            if bw < len(tag) + 2:
                continue
            r = cy0 + bh // 2
            if not (0 <= r < h):
                continue
            c = cx0 + max(1, (bw - len(tag)) // 2)
            if c <= cx0 or c + len(tag) >= cx1 or c + len(tag) > w:
                continue
            if all(0 <= cc < w and grid[r][cc][2] == LUMBER_BG and grid[r][cc][0] == " " for cc in range(c - 1, c + len(tag) + 1)):
                for j, ch in enumerate(tag):
                    grid[r][c + j] = (ch, OFFCUT_FG, LUMBER_BG)
                placed_offcut_labels += 1

        # ---- Coordinate axis frame: touches the sheet edges directly (origin = ┌) ----
        axis_top = top_pad - 1
        axis_left = left_pad - 1
        axis_right = min(w - 1, left_pad + spw)
        axis_bottom = min(h - 1, top_pad + sheet_rows)
        last_sheet_row = min(h - 1, axis_bottom - 1)

        if axis_bottom - axis_top >= 2 and axis_right > axis_left:
            # Horizontal axis lines (top and bottom of the sheet).
            for c in range(axis_left, axis_right + 1):
                top_ch = "┌" if c == axis_left else ("┐" if c == axis_right else "─")
                bot_ch = "└" if c == axis_left else ("┘" if c == axis_right else "─")
                if 0 <= axis_top < h:
                    grid[axis_top][c] = (top_ch, DIM_FG, RULER_BG)
                if 0 <= axis_bottom < h and axis_bottom != axis_top:
                    grid[axis_bottom][c] = (bot_ch, DIM_FG, RULER_BG)
            # Vertical axis lines immediately adjacent to the sheet columns.
            for r in range(axis_top + 1, axis_bottom):
                if 0 <= r < h:
                    if 0 <= axis_left < w:
                        grid[r][axis_left] = ("│", DIM_FG, RULER_BG)
                    if 0 <= axis_right < w:
                        grid[r][axis_right] = ("│", DIM_FG, RULER_BG)

            # Top ruler (partial lengths along X): ticks on axis_top, labels on row above.
            last_end = axis_left - 1
            for frac in (0.25, 0.5, 0.75, 1.0):
                label = format_length(sw * frac, self.unit)
                if frac == 1.0:
                    tick_c = axis_right
                    tick_char = "┐"
                    start_c = tick_c - len(label) + 1
                else:
                    target_x = left_pad + frac * spw
                    tick_c = max(axis_left + 1, min(axis_right - 1, int(math.floor(target_x))))
                    tick_char = "┬"
                    start_c = tick_c - len(label) // 2
                if 0 <= tick_c <= axis_right and 0 <= axis_top < h:
                    grid[axis_top][tick_c] = (tick_char, DIM_FG, RULER_BG)
                if start_c > last_end and start_c >= axis_left and start_c + len(label) <= w - 1:
                    for j, ch in enumerate(label):
                        if 0 <= start_c + j < w:
                            grid[axis_top - 1][start_c + j] = (ch, DIM_FG, RULER_BG)
                    last_end = start_c + len(label)

            # Origin labels: X "0" directly above ┌, Y "0" directly left of ┌.
            if axis_top - 1 >= 0 and 0 <= axis_left < w:
                grid[axis_top - 1][axis_left] = ("0", DIM_FG, RULER_BG)
            label_room = max(1, axis_left - 1)
            s0 = "0".rjust(label_room)
            for j, ch in enumerate(s0):
                if 0 <= j < w and axis_top < h:
                    grid[axis_top][j] = (ch, DIM_FG, RULER_BG)

            # Left ruler (partial widths along Y): ticks on axis_left, labels to its left.
            used_rows: set[int] = {axis_top, axis_bottom}
            for frac in (0.25, 0.5, 0.75, 1.0):
                label = format_length(sh * frac, self.unit)
                if frac == 1.0:
                    row = axis_bottom
                    marker = "└"
                else:
                    # Screen Y of this width fraction (in character units from top edge):
                    target_y = top_pad + frac * sheet_rows
                    row = int(math.floor(target_y))
                    row = max(top_pad, min(last_sheet_row, row))
                    if row in used_rows:
                        continue
                    marker = "┤"
                used_rows.add(row)
                s = label.rjust(label_room)
                for j, ch in enumerate(s[:label_room]):
                    if 0 <= j < w and 0 <= row < h:
                        grid[row][j] = (ch, DIM_FG, RULER_BG)
                if 0 <= row < h and 0 <= axis_left < w:
                    grid[row][axis_left] = (marker, DIM_FG, RULER_BG)

        # Bright gold frame around the selected part (Parts on Sheet tab).
        if self.highlighted_part_index is not None and self.highlighted_part_index in part_rects:
            ix0, iy0, ix1, iy1 = part_rects[self.highlighted_part_index]
            if ix1 > ix0 and iy1 > iy0:
                for py in range(iy0, iy1):
                    self._set_pixel_color(grid, left_pad, top_pad, py, ix0, h, w, PART_HIGHLIGHT_COLOR)
                    self._set_pixel_color(grid, left_pad, top_pad, py, ix1 - 1, h, w, PART_HIGHLIGHT_COLOR)
                for px in range(ix0, ix1):
                    self._set_pixel_color(grid, left_pad, top_pad, iy0, px, h, w, PART_HIGHLIGHT_COLOR)
                    self._set_pixel_color(grid, left_pad, top_pad, iy1 - 1, px, h, w, PART_HIGHLIGHT_COLOR)

        # Bright red cut line for the currently selected cut-sequence step, drawn
        # last so it sits cleanly over parts/offcut labels without touching rulers.
        if self.highlighted_cut is not None:
            span = self._cut_pixel_spans.get(self._step_cut_key(self.highlighted_cut))
            if span is None:
                span = self._fallback_cut_span(self.highlighted_cut, tx0, ty0, tx1, ty1, scale_x, scale_y)
            if span is not None:
                direction, pos, a0, a1 = span
                if direction == "V":
                    for py in range(max(0, a0), min(sph, a1)):
                        self._set_halfblock_pixel(grid, left_pad, top_pad, py, pos, h, w)
                else:
                    for px in range(max(0, a0), min(spw, a1)):
                        self._set_halfblock_pixel(grid, left_pad, top_pad, pos, px, h, w)

        return grid

    def _fallback_cut_span(
        self, step: CutStep, tx0: int, ty0: int, tx1: int, ty1: int, scale_x: float, scale_y: float
    ) -> tuple[str, int, int, int] | None:
        """Compute red-line pixel span directly from mm coordinates (fallback)."""
        if tx1 <= tx0 or ty1 <= ty0 or self.sheet is None:
            return None
        # Edge-trim cuts run across the full sheet edge, including the trim corners.
        is_trim = step.kerf <= 1e-6 and (
            step.first_desc.startswith("Trim (") or step.second_desc.startswith("Trim (")
        )
        if is_trim:
            full_w = max(tx1, int(round(self.sheet.stock.length * scale_x)))
            full_h = max(ty1, int(round(self.sheet.stock.width * scale_y)))
            if step.direction == "V":
                col = max(0, min(full_w - 1, int(round((step.workpiece_x + step.offset) * scale_x))))
                y0 = max(0, min(full_h - 1, int(round(step.workpiece_y * scale_y))))
                y1 = max(y0 + 1, min(full_h, int(round((step.workpiece_y + step.workpiece_h) * scale_y))))
                return ("V", col, y0, y1)
            row = max(0, min(full_h - 1, int(round((step.workpiece_y + step.offset) * scale_y))))
            x0 = max(0, min(full_w - 1, int(round(step.workpiece_x * scale_x))))
            x1 = max(x0 + 1, min(full_w, int(round((step.workpiece_x + step.workpiece_w) * scale_x))))
            return ("H", row, x0, x1)
        if step.direction == "V":
            cx_mm = step.workpiece_x + step.offset + max(0.0, step.kerf) / 2.0
            col = max(tx0, min(tx1 - 1, int(round(cx_mm * scale_x))))
            y0 = max(ty0, min(ty1, int(round(step.workpiece_y * scale_y))))
            y1 = max(y0 + 1, min(ty1, int(round((step.workpiece_y + step.workpiece_h) * scale_y))))
            return ("V", col, y0, y1)
        cy_mm = step.workpiece_y + step.offset + max(0.0, step.kerf) / 2.0
        row = max(ty0, min(ty1 - 1, int(round(cy_mm * scale_y))))
        x0 = max(tx0, min(tx1, int(round(step.workpiece_x * scale_x))))
        x1 = max(x0 + 1, min(tx1, int(round((step.workpiece_x + step.workpiece_w) * scale_x))))
        return ("H", row, x0, x1)

    @staticmethod
    def _set_pixel_color(
        grid: list[list[tuple[str, str | None, str | None]]],
        left_pad: int,
        top_pad: int,
        py: int,
        px: int,
        h: int,
        w: int,
        color: str,
    ) -> None:
        gr = top_pad + (py // 2)
        gc = left_pad + px
        if not (0 <= gr < h and 0 <= gc < w):
            return
        ch, fg, bg = grid[gr][gc]
        if ch == "▀":
            tc, bc = fg, bg
        elif ch == " ":
            tc = bc = bg if bg is not None else BG
        else:
            # Draw solid color across text label cells so the outline/line stays unbroken.
            tc = bc = color
        if py % 2 == 0:
            tc = color
        else:
            bc = color
        if tc == bc:
            grid[gr][gc] = (" ", None, tc)
        else:
            grid[gr][gc] = ("▀", tc, bc)

    @classmethod
    def _set_halfblock_pixel(
        cls,
        grid: list[list[tuple[str, str | None, str | None]]],
        left_pad: int,
        top_pad: int,
        py: int,
        px: int,
        h: int,
        w: int,
    ) -> None:
        cls._set_pixel_color(grid, left_pad, top_pad, py, px, h, w, CUT_LINE_COLOR)

    def _sheet_version(self) -> tuple:
        if self.sheet is None:
            return ()
        return (len(self.sheet.placements), self.sheet.index, self.sheet.stock.uid)

    def _grid_to_lines(self, grid: list[list[tuple[str, str | None, str | None]]]) -> list[Text]:
        lines: list[Text] = []
        for row in grid:
            t = Text(no_wrap=True, overflow="ignore")
            cur_style = None
            buf = []
            for (ch, fg, bg) in row:
                st = Style(color=fg, bgcolor=bg)
                if st != cur_style and buf:
                    t.append("".join(buf), style=cur_style)
                    buf = []
                cur_style = st
                buf.append(ch)
            if buf:
                t.append("".join(buf), style=cur_style)
            lines.append(t)
        return lines

    def _lines_to_text(self) -> Text:
        out = Text(no_wrap=True, overflow="ignore")
        for i, ln in enumerate(self._cache_lines):
            if i > 0:
                out.append("\n")
            out.append_text(ln)
        return out
