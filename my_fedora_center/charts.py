"""Small native cairo charts for the Dashboard.

Palette: categorical slots 1-2 of the dataviz reference palette, validated (validate_palette.js)
against Adwaita card surfaces: light #ffffff and dark #2e2e32, all checks passing.
Text is always drawn in the widget's foreground color, never in a series color.
"""
from __future__ import annotations

from datetime import date, datetime
import math
import os
import weakref
from typing import Callable

import gi
gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
gi.require_version("PangoCairo", "1.0")
from gi.repository import Adw, Gtk, Pango, PangoCairo

from my_fedora_center.dashboard_insights import split_on_gaps

MAX_GAP_SECONDS = 6  # three missed 2-second readings: the line breaks instead of bridging the gap

# Slots 1-5 in the reference order (blue, orange, aqua, yellow, magenta); adjacent pairs validated for
# both modes. Light slots 3-5 sit below 3:1 on white, so every multi-part chart prints names and figures beside it.
PALETTE = {
    False: {"series1": "#2a78d6", "series2": "#eb6834", "series3": "#1baf7a", "series4": "#eda100", "series5": "#e87ba4"},  # light
    True: {"series1": "#3987e5", "series2": "#d95926", "series3": "#199e70", "series4": "#c98500", "series5": "#d55181"},   # dark
}
SERIES_ROLES = ("series1", "series2", "series3", "series4", "series5")

# ---- the look of the charts ------------------------------------------------------------------------
# Chosen by the owner from four drawn directions ("A, rings"): a percentage is a ring that fills, bars are thick capsules,
# both coloured by how near the figure is to its limit; lines are smooth with a soft fill and the present value at their
# end; day columns are rounded with the newest day brought forward. The colours stay the app's own palette.
LOOK = "apple"   # "classic" draws the charts as they were before; kept so the two can be compared
def set_look(look: str) -> None:
    global LOOK
    LOOK = "apple" if look == "apple" else "classic"


def apple() -> bool:
    return LOOK == "apple"


# How near a figure is to its limit, as a colour: fine, getting close, at the limit. The figure beside the bar or ring always
# says the same in words or numbers; colour is never the only signal.
# The app's own colours: its green and its amber from the chart palette above (slots 3 and 4), and GNOME's red for "at the limit".
TONES = {"good": (PALETTE[False]["series3"], PALETTE[True]["series3"]), "warn": (PALETTE[False]["series4"], PALETTE[True]["series4"]),
         "bad": ("#e01b24", "#ed333b")}   # (light, dark)


def tone_color(tone: str | None) -> tuple[float, float, float]:
    """The colour of a bar, ring, line or column: green, orange or red for its tone; the calm neutral colour for a figure
    that has no tone (a size, a count), so green is only ever seen where something was judged to be fine."""
    dark = Adw.StyleManager.get_default().get_dark()
    return _hex(TONES[tone][1 if dark else 0]) if tone in TONES else _hex(NEUTRAL[1 if dark else 0])


def tone_for(percent: float | None, warn: float = 75.0, bad: float = 90.0, low_is_bad: bool = False) -> str | None:
    """"good", "warn" or "bad" for a percentage of something that fills up (a drive, memory, a processor). With
    ``low_is_bad`` the scale is turned round, for something that runs out (a battery's charge): warn and bad are then the
    levels at or below which it is running low."""
    if percent is None: return None
    if low_is_bad: return "bad" if percent <= bad else "warn" if percent <= warn else "good"
    return "bad" if percent >= bad else "warn" if percent >= warn else "good"


def grid_ink() -> float:
    """How strong the guide lines are: there to read a height against, not to be looked at."""
    return 0.07 if apple() else 0.12


def trace(cr, spots: list[tuple[float, float]], start: bool = True) -> None:
    """Add the line through ``spots`` to the path. Classic: straight joins. Trial: a smooth curve that passes through every
    reading and never rises above or dips below the readings next to it (so a curve cannot show a value that was not measured)."""
    if not spots: return
    (cr.move_to if start else cr.line_to)(*spots[0])
    if not apple() or len(spots) < 3:
        for spot in spots[1:]: cr.line_to(*spot)
        return
    count = len(spots); widths = [spots[i + 1][0] - spots[i][0] for i in range(count - 1)]
    slopes = [((spots[i + 1][1] - spots[i][1]) / widths[i]) if widths[i] > 0 else 0.0 for i in range(count - 1)]
    tangents = [slopes[0]] + [0.0 if slopes[i - 1] * slopes[i] <= 0 else (slopes[i - 1] + slopes[i]) / 2 for i in range(1, count - 1)] + [slopes[-1]]
    for i in range(count - 1):   # keep the curve between its two readings (Fritsch and Carlson's limit)
        if slopes[i] == 0: tangents[i] = tangents[i + 1] = 0.0; continue
        a, b = tangents[i] / slopes[i], tangents[i + 1] / slopes[i]; size = a * a + b * b
        if size > 9: scale = 3 / math.sqrt(size); tangents[i] = scale * a * slopes[i]; tangents[i + 1] = scale * b * slopes[i]
    for i in range(count - 1):
        (x0, y0), (x1, y1) = spots[i], spots[i + 1]; third = widths[i] / 3
        cr.curve_to(x0 + third, y0 + tangents[i] * third, x1 - third, y1 - tangents[i + 1] * third, x1, y1)



def _hex(value: str) -> tuple[float, float, float]:
    value = value.lstrip("#")
    return tuple(int(value[index:index + 2], 16) / 255 for index in (0, 2, 4))


# Colour on a chart means one thing only: how a figure stands. Green, all is well; orange, worth a look; red, act now.
# What has no such meaning (cache, a folder, a part of a whole) is drawn in grey, a lighter grey for each further part.
# The older role names are kept so every chart keeps working, each one sent to the colour of what it meant.
MUTED = {"muted1": ("#77767b", "#9a9996"), "muted2": ("#9a9996", "#77767b"), "muted3": ("#c0bfbc", "#5e5c64")}   # (light, dark)
# A figure that carries no judgement (a size, a count, a rate) is drawn in one calm colour that is not a state: a soft slate
# blue. Green, orange and red are kept for figures that can be fine or not, so each of them keeps its meaning.
NEUTRAL = ("#5e81ac", "#81a1c1")   # (light, dark)
ROLE_TONE = {"series1": "neutral", "series2": "neutral", "series3": "muted1", "series4": "muted2", "series5": "muted3"}


def series_color(role: str) -> tuple[float, float, float]:
    dark = Adw.StyleManager.get_default().get_dark()
    if apple():
        role = ROLE_TONE.get(role, role)
        if role in TONES: return _hex(TONES[role][1 if dark else 0])
        if role in MUTED: return _hex(MUTED[role][1 if dark else 0])
        if role == "neutral": return _hex(NEUTRAL[1 if dark else 0])
    return _hex(PALETTE[dark][role])


def _rounded_rect(cr, x: float, y: float, width: float, height: float, radius: float) -> None:
    radius = max(0.0, min(radius, width / 2, height / 2))
    cr.new_sub_path()
    cr.arc(x + width - radius, y + radius, radius, -math.pi / 2, 0)
    cr.arc(x + width - radius, y + height - radius, radius, 0, math.pi / 2)
    cr.arc(x + radius, y + height - radius, radius, math.pi / 2, math.pi)
    cr.arc(x + radius, y + radius, radius, math.pi, 3 * math.pi / 2)
    cr.close_path()


def _fade(cr, color: tuple[float, float, float], x0: float, y0: float, x1: float, y1: float, start: float, end: float) -> None:
    """Set a linear fade of one colour as the source (from alpha `start` at x0,y0 to `end` at x1,y1)."""
    if apple() and y0 == y1: start = end = 1.0   # a bar along its length is one plain colour; only the area under a line fades
    import cairo
    gradient = cairo.LinearGradient(x0, y0, x1, y1)
    gradient.add_color_stop_rgba(0, *color, start); gradient.add_color_stop_rgba(1, *color, end)
    cr.set_source(gradient)


def _top_rounded_column(cr, x: float, baseline: float, width: float, height: float, radius: float = 4) -> None:
    """Column anchored square on the baseline with a rounded data end."""
    radius = max(0.0, min(radius, width / 2, height))
    top = baseline - height
    cr.move_to(x, baseline); cr.line_to(x, top + radius)
    cr.arc(x + radius, top + radius, radius, math.pi, 3 * math.pi / 2)
    cr.arc(x + width - radius, top + radius, radius, 3 * math.pi / 2, 2 * math.pi)
    cr.line_to(x + width, baseline); cr.close_path()


def follow_theme(widget: Gtk.Widget) -> None:
    """Redraw on light/dark changes, connected only while the widget is shown. A removed chart
    disconnects, so it can be freed: charts are replaced every few seconds on live pages."""
    manager = Adw.StyleManager.get_default()
    def realized(shown: Gtk.Widget) -> None:
        ref = weakref.ref(shown)
        shown._theme_handler = manager.connect("notify::dark", lambda *_args: ref() is not None and ref().queue_draw())
    def unrealized(shown: Gtk.Widget) -> None:
        handler = getattr(shown, "_theme_handler", None)
        if handler: manager.disconnect(handler); shown._theme_handler = None
    widget.connect("realize", realized); widget.connect("unrealize", unrealized)


class Chart(Gtk.DrawingArea):
    """Base: theme-aware redraws, foreground ink, text helpers and a hover tooltip."""

    def __init__(self, height: int) -> None:
        super().__init__(content_height=height, hexpand=True, accessible_role=Gtk.AccessibleRole.IMG)
        self.add_css_class("chart")
        # Handlers reach the chart through the arguments GTK passes, never through a captured self:
        # a captured self is a reference cycle through C that keeps every replaced chart alive.
        self.set_draw_func(lambda area, cr, width, height: area.draw(cr, width, height))
        self.set_has_tooltip(True); self.connect("query-tooltip", lambda widget, x, y, keyboard, tooltip: widget._on_query_tooltip(widget, x, y, keyboard, tooltip))
        self.hover_x: float | None = None
        motion = Gtk.EventControllerMotion()
        motion.connect("motion", lambda controller, x, y: controller.get_widget()._on_motion(controller, x, y))
        motion.connect("leave", lambda controller: controller.get_widget()._on_leave(controller)); self.add_controller(motion)
        follow_theme(self)

    def _on_motion(self, _controller, x: float, _y: float) -> None:
        self.hover_x = x; self.queue_draw()

    def _on_leave(self, _controller) -> None:
        self.hover_x = None; self.queue_draw()

    def describe(self, text: str) -> None:
        """What a screen reader announces for this chart (charts are drawn pixels otherwise)."""
        self.update_property([Gtk.AccessibleProperty.LABEL], [text or "Chart with no data yet"])

    def ink(self, cr, alpha: float = 1.0) -> None:
        color = self.get_color(); cr.set_source_rgba(color.red, color.green, color.blue, alpha)

    def text(self, cr, value: str, x: float, y: float, *, align: str = "left", alpha: float = 0.6, valign: str = "top") -> tuple[int, int]:
        layout = self.create_pango_layout(value)
        width, height = layout.get_pixel_size()
        dx = {"left": 0, "center": -width / 2, "right": -width}[align]
        dy = {"top": 0, "middle": -height / 2, "bottom": -height}[valign]
        self.ink(cr, alpha); cr.move_to(x + dx, y + dy); PangoCairo.show_layout(cr, layout)
        return width, height

    def tooltip_at(self, x: float, y: float, width: int, height: int) -> str | None:
        return None

    def _on_query_tooltip(self, _widget, x: int, y: int, _keyboard: bool, tooltip: Gtk.Tooltip) -> bool:
        text = self.tooltip_at(x, y, self.get_width(), self.get_height())
        if not text: return False
        tooltip.set_text(text); return True


    def draw(self, cr, width: int, height: int) -> None:  # pragma: no cover - overridden
        pass


def format_percent(value: float) -> str:
    """Whole percents, with one decimal below 10% so a small scale never labels two lines the same."""
    return f"{value:.1f}%" if 0 < abs(value) < 10 and round(value) != value else f"{value:.0f}%"


class Sparkline(Chart):
    """Single-series trend for a stat tile: 2px line over a faint area, fixed 0..maximum scale."""

    def __init__(self, maximum: float | None = 100.0, formatter: Callable[[float], str] = lambda value: format_percent(value)) -> None:
        super().__init__(34)
        self.points: list[tuple[datetime, float]] = []; self.maximum = maximum; self.formatter = formatter

    def set_points(self, points: list[tuple[datetime, float]]) -> None:
        self.points = points; self.queue_draw()
        if points:
            peak = max(value for _at, value in points)
            self.describe(f"Trend since {points[0][0]:%H:%M}: latest {self.formatter(points[-1][1])}, highest {self.formatter(peak)}")
        else:
            self.describe("Trend: collecting readings")

    def _scale(self) -> float:
        if self.maximum: return self.maximum
        return max([value for _at, value in self.points] + [1.0]) * 1.15

    def _places(self) -> list[float]:
        """Where each reading sits from left (0) to right (1). A pause in the readings (the page was not open) takes no more
        room than one ordinary step, so this small trend is always one unbroken line; it has no time axis to keep true."""
        places = [0.0]
        for (before, _a), (after, _b) in zip(self.points, self.points[1:]):
            places.append(places[-1] + max(0.001, min((after - before).total_seconds(), MAX_GAP_SECONDS)))
        return [place / places[-1] for place in places] if places[-1] > 0 else places

    def draw(self, cr, width: int, height: int) -> None:
        if len(self.points) < 2:
            self.ink(cr, 0.15); cr.set_line_width(1); cr.move_to(0, height - 1.5); cr.line_to(width, height - 1.5); cr.stroke(); return
        red, green, blue = series_color("series1"); scale = self._scale()
        spots = [(width * place, height - 2 - (height - 4) * min(value, scale) / scale) for place, (_at, value) in zip(self._places(), self.points)]
        cr.move_to(spots[0][0], height); trace(cr, spots, start=False)
        cr.line_to(spots[-1][0], height); cr.close_path(); _fade(cr, (red, green, blue), 0, 0, 0, height, 0.30, 0.0 if apple() else 0.02); cr.fill()
        trace(cr, spots)
        cr.set_source_rgb(red, green, blue); cr.set_line_width(2.2 if apple() else 2); cr.set_line_join(1); cr.set_line_cap(1); cr.stroke()

    def tooltip_at(self, x, y, width, height):
        if len(self.points) < 2: return "Collecting readings…"
        target = x / max(1, width)
        _place, (at, value) = min(zip(self._places(), self.points), key=lambda item: abs(item[0] - target))
        return f"{at:%H:%M:%S} · {self.formatter(value)}"


class TimeSeriesChart(Chart):
    """Lines over time on one shared axis (0-100% by default, or an automatic scale for rates),
    direct-labeled at the line ends, with a crosshair."""

    LEFT, RIGHT, TOP, BOTTOM = 52, 150, 10, 24  # LEFT is a minimum; draw() widens it to fit the axis labels

    def __init__(self, maximum: float | None = 100.0, formatter: Callable[[float], str] = lambda value: format_percent(value), height: int = 220) -> None:
        super().__init__(height)
        self.maximum = maximum; self.formatter = formatter; self._left = self.LEFT  # maximum None = scale to the data (one unit for every series)
        self.series: list[tuple[str, str, list[tuple[datetime, float]]]] = []
        self.max_gap = MAX_GAP_SECONDS  # per-minute history uses a wider gap than live 2-second readings

    def line_color(self, role: str, points) -> tuple[float, float, float]:
        """A role of "level" (or a percentage chart's own lines) is coloured by where the newest reading stands; others by their role."""
        if apple() and (role == "level" or (self.maximum == 100.0 and role in ("series1", "series2"))):
            return tone_color(tone_for(points[-1][1] if points else None))
        return series_color(role)

    def set_series(self, series: list[tuple[str, str, list[tuple[datetime, float]]]], window: tuple[datetime, datetime] | None = None) -> None:
        """window: the full time span to show (e.g. the last 24 hours), so sparse data is not stretched across it."""
        self.series = series; self.window = window; self.queue_draw()
        parts = [f"{name} latest {self.formatter(points[-1][1])}, peak {self.formatter(max(value for _at, value in points))}" for name, _role, points in series if points]
        self.describe("Over time. " + "; ".join(parts) if parts else "Over time: collecting readings")

    def _range(self) -> tuple[datetime, datetime] | None:
        if getattr(self, "window", None) and any(points for _name, _role, points in self.series):
            return self.window
        times = [at for _name, _role, points in self.series for at, _value in points]
        if len(times) < 2 or min(times) == max(times): return None
        return min(times), max(times)

    def _x(self, at: datetime, start: datetime, end: datetime, width: int) -> float:
        span = (end - start).total_seconds()
        return self._left + (width - self._left - self.RIGHT) * (at - start).total_seconds() / span

    def _scale(self) -> float:
        if self.maximum: return self.maximum
        values = [value for _name, _role, points in self.series for _at, value in points]
        return max(values + [1.0]) * 1.15

    def _y(self, value: float, height: int) -> float:
        scale = self._scale()
        return self.TOP + (height - self.TOP - self.BOTTOM) * (1 - max(0.0, min(scale, value)) / scale)

    def draw(self, cr, width, height):
        plot_right = width - self.RIGHT
        scale = self._scale()
        widest = max(self.create_pango_layout(self.formatter(scale * fraction)).get_pixel_size()[0] for fraction in (0, 0.5, 1))
        self._left = max(self.LEFT, widest + 14)  # rate labels ("10.5 MB/s") are wider than percentages
        for fraction in (0, 0.5, 1):  # recessive grid with labels
            y = self._y(scale * fraction, height)
            self.ink(cr, grid_ink() if fraction else (0.18 if apple() else 0.3)); cr.set_line_width(1); cr.move_to(self._left, round(y) + 0.5); cr.line_to(plot_right, round(y) + 0.5); cr.stroke()
            self.text(cr, self.formatter(scale * fraction), self._left - 8, y, align="right", valign="middle")
        bounds = self._range()
        if bounds is None:
            self.text(cr, "Collecting readings…", (self._left + plot_right) / 2, height / 2, align="center", valign="middle"); return
        start, end = bounds
        span = (end - start).total_seconds()
        clock = "%H:%M:%S" if span < 120 else "%H:%M" if span < 86400 else "%a %H:%M"  # seconds for short spans, day names for long
        self.text(cr, start.strftime(clock), self._left, height - self.BOTTOM + 6)
        self.text(cr, end.strftime(clock), plot_right, height - self.BOTTOM + 6, align="right")
        label_slots: list[float] = []
        drawn = 0
        single = sum(1 for _name, _role, points in self.series if len(points) >= 2) <= 1   # one line: its area may be filled strongly
        for name, role, points in self.series:
            if len(points) < 2: continue
            red, green, blue = self.line_color(role, points); cr.set_source_rgb(red, green, blue)
            dashed = apple() and drawn > 0; drawn += 1   # several lines in the same colours: the second and later are dashed
            segments = split_on_gaps(points, self.max_gap)
            # Time without readings (the page or the computer was not on) is crossed by a thin, faint line: the trend stays
            # one line to the eye, and the faintness says nothing was measured there. No area is filled under it.
            cr.set_source_rgba(red, green, blue, 0.38); cr.set_line_width(1.3); cr.set_line_cap(1)
            for before, after in zip(segments, segments[1:]):
                cr.move_to(self._x(before[-1][0], start, end, width), self._y(before[-1][1], height))
                cr.line_to(self._x(after[0][0], start, end, width), self._y(after[0][1], height)); cr.stroke()
            cr.set_source_rgb(red, green, blue)
            for segment in segments:
                if len(segment) == 1:
                    at, value = segment[0]; cr.arc(self._x(at, start, end, width), self._y(value, height), 2, 0, 2 * math.pi); cr.fill(); continue
                floor = self._y(0, height)
                spots = [(self._x(at, start, end, width), self._y(value, height)) for at, value in segment]
                cr.move_to(spots[0][0], floor); trace(cr, spots, start=False)
                cr.line_to(spots[-1][0], floor); cr.close_path()
                _fade(cr, (red, green, blue), 0, self.TOP, 0, floor, (0.26 if single else 0.10) if apple() else 0.20, 0.0); cr.fill()
                cr.set_source_rgb(red, green, blue)
                trace(cr, spots)
                if dashed: cr.set_dash([7, 5])
                cr.set_line_width(2.4); cr.set_line_join(1); cr.set_line_cap(1); cr.stroke(); cr.set_dash([])
            last_at, last = points[-1]
            label_y = self._y(last, height)
            apart = 28 if apple() else 16   # a pill is taller than a line of text
            step = -apart if label_y > (height - self.BOTTOM) - 24 else apart  # near the floor, move up so the label stays visible
            while any(abs(label_y - used) < apart for used in label_slots): label_y += step
            label_slots.append(label_y)
            cr.set_source_rgba(red, green, blue, 0.22); cr.arc(plot_right, self._y(last, height), 8, 0, 2 * math.pi); cr.fill()
            cr.set_source_rgb(red, green, blue); cr.arc(plot_right, self._y(last, height), 4, 0, 2 * math.pi); cr.fill()
            if apple():   # the newest reading as a ringed dot
                cr.set_source_rgba(1, 1, 1, 0.95); cr.set_line_width(1.6); cr.arc(plot_right, self._y(last, height), 4, 0, 2 * math.pi); cr.stroke()
            if apple():
                # The present value sits at the end of its own line, on a pill of the line's colour: which line a figure belongs to
                # is read from the colour, with the name beside it.
                layout = self.create_pango_layout(f"{name} {self.formatter(last)}"); wide, tall = layout.get_pixel_size()
                _rounded_rect(cr, plot_right + 12, label_y - tall / 2 - 4, wide + 18, tall + 8, (tall + 8) / 2); cr.set_source_rgb(red, green, blue); cr.fill()
                dark_text = 0.299 * red + 0.587 * green + 0.114 * blue > 0.62    # black on a light colour, white on a strong one
                cr.set_source_rgba(*((0, 0, 0, 0.86) if dark_text else (1, 1, 1, 1))); cr.move_to(plot_right + 21, label_y - tall / 2); PangoCairo.show_layout(cr, layout)
                continue
            self.text(cr, f"{name} {self.formatter(last)}", plot_right + 10, label_y, valign="middle", alpha=0.85)
        if self.hover_x is not None and self._left <= self.hover_x <= plot_right:
            self.ink(cr, 0.35); cr.set_line_width(1); cr.move_to(round(self.hover_x) + 0.5, self.TOP); cr.line_to(round(self.hover_x) + 0.5, height - self.BOTTOM); cr.stroke()

    def tooltip_at(self, x, y, width, height):
        bounds = self._range()
        if bounds is None or not (self._left <= x <= width - self.RIGHT): return None
        start, end = bounds
        target = start + (end - start) * ((x - self._left) / max(1, width - self._left - self.RIGHT))
        parts = []
        for name, _role, points in self.series:
            if not points: continue
            at, value = min(points, key=lambda item: abs((item[0] - target).total_seconds()))
            if abs((at - target).total_seconds()) > self.max_gap: return f"{target:%a %H:%M} · no readings (Dashboard was not open)"
            parts.append(f"{name} {self.formatter(value)}")
        return f"{target:%a %H:%M:%S} · " + " · ".join(parts)


def nice_ceiling(value: float) -> float:
    """The smallest round number at or above ``value`` (1, 1.5, 2, 2.5, 3, 4, 5, 6, 8 times a power of ten), so that it and its
    half read as plain figures on an axis."""
    if value <= 0: return 1.0
    power = 10 ** math.floor(math.log10(value))
    for step in (1, 1.5, 2, 2.5, 3, 4, 5, 6, 8, 10):
        if step * power >= value - 1e-9: return step * power
    return 10 * power


class ColumnChart(Chart):
    """Daily totals as columns on a zero baseline; days without a record show as a small hollow tick."""

    LEFT, RIGHT, TOP, BOTTOM = 56, 8, 10, 24   # LEFT is a minimum; draw() widens it to fit the axis figures
    _left = LEFT

    def __init__(self, formatter: Callable[[int], str]) -> None:
        super().__init__(190)
        self.days: list[tuple[date, int | None]] = []; self.formatter = formatter
        self.reference: tuple[str, int] | None = None
        self.reference_side = "right"
        self.level: Callable[[float], str | None] | None = None   # value -> "good"/"warn"/"bad"; None: every column counts as fine

    def set_days(self, days: list[tuple[date, int | None]], reference: tuple[str, int] | None = None) -> None:
        self.days = days; self.reference = reference; self.queue_draw()
        recorded = [(day, value) for day, value in days if value is not None]
        if recorded:
            busiest_day, busiest = max(recorded, key=lambda item: item[1])
            self.describe(f"Daily totals for {len(days)} days, {len(recorded)} with records. Busiest {busiest_day:%b %-d}: {self.formatter(busiest)}.")
        else:
            self.describe("Daily totals: no records")

    def _maximum(self) -> int:
        values = [value for _day, value in self.days if value] + ([self.reference[1]] if self.reference else [])
        return max(values) if values else 1

    def _slot(self, width: int) -> float:
        return (width - self._left - self.RIGHT) / max(1, len(self.days))

    def draw(self, cr, width, height):
        baseline = height - self.BOTTOM; plot_height = baseline - self.TOP
        maximum = self._maximum() * (1.24 if apple() and len(self.days) <= 10 else 1.1)   # room above the tallest column for its figure
        if self.formatter(100).endswith("%"): maximum = min(maximum, 100.0)   # a share of the whole: the axis never promises more than all of it
        elif apple(): maximum = nice_ceiling(maximum)   # round figures on the axis ("1.5 GB", "750 MB"), not "1.3 GB" and "635.8 MB"
        # The axis figures are measured, and the plot starts after the widest of them: a fixed margin cut "635.8 MB" to "35.8 MB".
        widest = max(self.create_pango_layout(self.formatter(int(maximum * fraction))).get_pixel_size()[0] for fraction in (0.5, 1.0))
        self._left = max(self.LEFT, widest + 14)
        recorded = any(value for _day, value in self.days)   # nothing yet: no scale to read ("1.0 B" over nothing said nothing)
        for fraction in (0.5, 1.0):  # recessive grid
            y = baseline - plot_height * fraction
            self.ink(cr, grid_ink()); cr.set_line_width(1); cr.move_to(self._left, round(y) + 0.5); cr.line_to(width - self.RIGHT, round(y) + 0.5); cr.stroke()
            if recorded: self.text(cr, self.formatter(int(maximum * fraction)), self._left - 8, y, align="right", valign="middle")
        self.ink(cr, 0.3); cr.move_to(self._left, baseline + 0.5); cr.line_to(width - self.RIGHT, baseline + 0.5); cr.stroke()
        if not self.days: return
        slot = self._slot(width); bar = max(2.0, slot - 2)  # 2px surface gap between adjacent bars
        if apple(): bar = max(4.0, min(slot * 0.70, 44.0))   # separate columns with air between them, never slabs that touch
        newest_recorded = max((index for index, (_day, value) in enumerate(self.days) if value is not None), default=None)
        red, green, blue = series_color("series1")
        hovered = int((self.hover_x - self._left) // slot) if self.hover_x is not None and self.hover_x >= self._left else None
        for index, (_day, value) in enumerate(self.days):
            x = self._left + index * slot + (slot - bar) / 2
            if value is None:
                if apple(): self.ink(cr, 0.28); cr.arc(x + bar / 2, baseline - 4, 1.6, 0, 2 * math.pi); cr.fill(); continue   # no record: a small dot
                self.ink(cr, 0.3); cr.set_line_width(1); cr.rectangle(x + bar / 2 - 1.5, baseline - 5.5, 3, 3); cr.stroke(); continue
            alpha = 1.0 if hovered in (None, index) else 0.55
            tall = max(2.0, plot_height * value / maximum)
            if apple():
                # On a chart of a few days (a week) the newest day is what the caption talks about: it is drawn at full strength
                # with its figure, and the earlier days stand back. On a long chart every column counts the same.
                few = len(self.days) <= 10; newest = index == newest_recorded
                strength = alpha if not few else (1.0 if (hovered == index or (hovered is None and newest)) else 0.62)
                red, green, blue = tone_color(self.level(value) if self.level else None)
                cr.set_source_rgba(red, green, blue, strength); _top_rounded_column(cr, x, baseline, bar, tall, radius=min(bar / 2, 9)); cr.fill()
                if few and (hovered == index or (hovered is None and newest)):
                    foot = baseline - tall - 4   # the figure stands on its column, or just above the reference line when that would cross it
                    if self.reference:
                        line = baseline - plot_height * self.reference[1] / maximum
                        if foot - 16 <= line <= foot + 2: foot = line - 4
                    self.text(cr, self.formatter(value), x + bar / 2, foot, align="center", valign="bottom", alpha=0.95)
                continue
            _fade(cr, (red, green, blue), 0, baseline - tall, 0, baseline, alpha, alpha * 0.55); _top_rounded_column(cr, x, baseline, bar, tall); cr.fill()
        if self.reference:
            label, limit = self.reference; y = baseline - plot_height * limit / maximum
            self.ink(cr, 0.55); cr.set_line_width(1); cr.set_dash([4, 3]); cr.move_to(self._left, round(y) + 0.5); cr.line_to(width - self.RIGHT, round(y) + 0.5); cr.stroke(); cr.set_dash([])
            # The label sits where the columns are usually short: at the right by default, at the left when today (the last column) is the tall one.
            if apple():
                # Named beside the axis, where no column or figure stands; left out when it would sit on an axis figure
                # (the caption under the chart gives the typical day in words either way).
                if all(abs(y - (baseline - plot_height * fraction)) > 13 for fraction in (0.5, 1.0)) and baseline - y > 13:
                    self.text(cr, label.split()[0].lower(), self._left - 8, y, align="right", valign="middle", alpha=0.8)
            elif self.reference_side == "left": self.text(cr, label, self._left + 4, y - 2, align="left", valign="bottom")
            else: self.text(cr, label, width - self.RIGHT, y - 2, align="right", valign="bottom")
        last = len(self.days) - 1
        for index in sorted({0, len(self.days) // 2, last}):
            day = self.days[index][0]
            # The last date ends at the plot's right edge: centred on its narrow column it was cut off ("Nov 1" for Nov 16).
            if index == last and last > 0: self.text(cr, f"{day:%b %-d}", width - self.RIGHT, baseline + 6, align="right")
            else: self.text(cr, f"{day:%b %-d}", self._left + index * slot + slot / 2, baseline + 6, align="center")

    def tooltip_at(self, x, y, width, height):
        if not self.days or x < self._left: return None
        index = int((x - self._left) // self._slot(width))
        if not 0 <= index < len(self.days): return None
        day, value = self.days[index]
        return f"{day:%a %b %-d} · " + (self.formatter(value) if value is not None else "no record (tracking was off)")


class MeterBar(Chart):
    """One ratio against its whole: neutral track, one-hue fill with a rounded data end."""

    def __init__(self, height: int = 8) -> None:
        if apple() and height == 8: height = 12   # a capsule thick enough to read as a quantity, not as a rule
        super().__init__(height); self.set_size_request(24, height)
        self.fraction: float | None = None; self.description = ""; self.warn = False   # warn: drawn in the second colour (near a limit)
        self.tone: str | None = None   # "good", "warn" or "bad": how near its limit; None for a quantity that has no limit

    def set_fraction(self, fraction: float | None, description: str = "") -> None:
        self.fraction = None if fraction is None else max(0.0, min(1.0, fraction)); self.description = description; self.queue_draw()
        self.describe(description or (f"{self.fraction * 100:.0f}%" if self.fraction is not None else "Unavailable"))

    def draw(self, cr, width, height):
        self.ink(cr, 0.14); _rounded_rect(cr, 0, 0, width, height, height / 2); cr.fill()
        if self.fraction:
            color = series_color("series2" if self.warn else "series1"); filled = max(height, width * self.fraction)
            if apple(): color = tone_color(self.tone or ("warn" if self.warn else None))
            _fade(cr, color, 0, 0, filled, 0, 0.62, 1.0); _rounded_rect(cr, 0, 0, filled, height, height / 2); cr.fill()

    def tooltip_at(self, x, y, width, height):
        return self.description or None


class RingGauge(Chart):
    """One percentage as a ring that fills from the top, clockwise: the form for "how full" at a glance."""

    def __init__(self, size: int = 64, thickness: float = 9.0) -> None:
        super().__init__(size); self.set_hexpand(False); self.set_content_width(size); self.set_size_request(size, size)
        self.set_valign(Gtk.Align.CENTER); self.thickness = thickness
        self.fraction: float | None = None; self.tone: str | None = None; self.description = ""

    def set_fraction(self, fraction: float | None, description: str = "", tone: str | None = None) -> None:
        self.fraction = None if fraction is None else max(0.0, min(1.0, fraction)); self.tone = tone; self.description = description; self.queue_draw()
        self.describe(description or (f"{self.fraction * 100:.0f}%" if self.fraction is not None else "Unavailable"))

    def draw(self, cr, width, height):
        radius = min(width, height) / 2 - self.thickness / 2 - 1; centre_x, centre_y = width / 2, height / 2
        if radius <= 0: return
        cr.new_path(); cr.set_line_width(self.thickness); cr.set_line_cap(1)
        if self.fraction is None:   # nothing to show: an empty track, not a ring at zero
            self.ink(cr, 0.12); cr.arc(centre_x, centre_y, radius, 0, 2 * math.pi); cr.stroke(); return
        red, green, blue = tone_color(self.tone)
        cr.set_source_rgba(red, green, blue, 0.22); cr.arc(centre_x, centre_y, radius, 0, 2 * math.pi); cr.stroke()
        if self.fraction > 0:
            cr.new_path(); cr.set_source_rgb(red, green, blue)
            cr.arc(centre_x, centre_y, radius, -math.pi / 2, -math.pi / 2 + 2 * math.pi * min(self.fraction, 0.9999)); cr.stroke()

    def tooltip_at(self, x, y, width, height):
        return self.description or None


class SegmentedBar(Chart):
    """One whole split into parts, 2px surface gaps between blocks; remainder drawn as the neutral track."""

    def __init__(self) -> None:
        super().__init__(28)
        self.parts: list[tuple[str, int, str | None]] = []; self.total = 0; self.formatter: Callable[[int], str] = str

    def set_parts(self, parts: list[tuple[str, int, str | None]], total: int, formatter: Callable[[int], str]) -> None:
        self.parts = parts; self.total = total; self.formatter = formatter; self.queue_draw()
        if total:
            self.describe("; ".join(f"{label} {formatter(value)} ({value * 100 / total:.0f}%)" for label, value, _role in parts))

    def _spans(self, width: int) -> list[tuple[float, float]]:
        spans, x = [], 0.0
        for _label, value, _role in self.parts:
            span = width * value / self.total if self.total else 0; spans.append((x, span)); x += span
        return spans

    def draw(self, cr, width, height):
        if not self.total: return
        cr.save(); _rounded_rect(cr, 0, 0, width, height, height / 2 if apple() else 9); cr.clip()
        for (x, span), (_label, _value, role) in zip(self._spans(width), self.parts):
            if span <= 0: continue
            if role is None: self.ink(cr, 0.14)
            else: cr.set_source_rgb(*series_color(role))
            cr.rectangle(x, 0, max(0.0, span - 2), height); cr.fill()  # 2px gap to the next block
        cr.restore()

    def tooltip_at(self, x, y, width, height):
        for (start, span), (label, value, _role) in zip(self._spans(width), self.parts):
            if start <= x < start + span:
                return f"{label} · {self.formatter(value)} ({value * 100 / self.total:.0f}%)"
        return None


def legend_swatch(role: str | None) -> Gtk.DrawingArea:
    """Small color key for a legend row; neutral role draws the track color."""
    area = Gtk.DrawingArea(content_width=10, content_height=10); area.set_valign(Gtk.Align.CENTER)
    def draw(widget, cr, width, height):
        if role is None:
            color = widget.get_color(); cr.set_source_rgba(color.red, color.green, color.blue, 0.25)
        else:
            cr.set_source_rgb(*series_color(role))
        _rounded_rect(cr, 0, 0, width, height, 3); cr.fill()
    area.set_draw_func(draw)
    follow_theme(area)
    return area


def line_swatch(dashed: bool = False) -> Gtk.DrawingArea:
    """Legend key for a line on a chart whose lines share their colours: a short solid or dashed stroke, so the key says
    which line is which by its pattern, the same way the chart draws it."""
    area = Gtk.DrawingArea(content_width=22, content_height=10); area.set_valign(Gtk.Align.CENTER)
    def draw(widget, cr, width, height):
        color = widget.get_color(); cr.set_source_rgba(color.red, color.green, color.blue, 0.85)
        if dashed: cr.set_dash([5, 3])
        cr.set_line_width(2.4); cr.set_line_cap(1); cr.move_to(1.5, height / 2); cr.line_to(width - 1.5, height / 2); cr.stroke()
    area.set_draw_func(draw); follow_theme(area)
    return area


def state_stripe(role: str | None) -> Gtk.DrawingArea:
    """A thin vertical bar in a category's chart colour, so a list row matches its chart segment."""
    area = Gtk.DrawingArea(content_width=4); area.set_vexpand(True); area.set_valign(Gtk.Align.FILL)
    def draw(widget, cr, width, height):
        if role is None:
            color = widget.get_color(); cr.set_source_rgba(color.red, color.green, color.blue, 0.25)
        else:
            cr.set_source_rgb(*series_color(role))
        _rounded_rect(cr, 0, 0, width, height, 2); cr.fill()
    area.set_draw_func(draw)
    follow_theme(area)
    return area


class MeterList(Gtk.Grid):
    """Name, bar and figure per row, bars aligned on one shared scale (the meter-list form)."""

    def __init__(self) -> None:
        super().__init__(column_spacing=12, row_spacing=10)

    def set_rows(self, rows: list[tuple[str, float, str, str]]) -> None:
        """rows: (name, fraction of the shared scale, figure text, tooltip[, mark]). mark is True (near a limit) or a tone,
        "good", "warn" or "bad", and colours the bar; the figure text must say why (colour is never the only signal)."""
        child = self.get_first_child()
        while child:
            following = child.get_next_sibling(); self.remove(child); child = following
        for index, (name, fraction, figure, description, *rest) in enumerate(rows):
            label = Gtk.Label(label=name, xalign=0, ellipsize=Pango.EllipsizeMode.END, max_width_chars=32); label.add_css_class("meter-name"); label.set_tooltip_text(name)
            bar = MeterBar(); bar.set_valign(Gtk.Align.CENTER); mark = rest[0] if rest else None
            bar.warn = mark is True; bar.tone = mark if isinstance(mark, str) else None; bar.set_fraction(fraction, description)
            value = Gtk.Label(label=figure, xalign=1); value.add_css_class("meter-figure")
            self.attach(label, 0, index, 1, 1); self.attach(bar, 1, index, 1, 1); self.attach(value, 2, index, 1, 1)


class LegendList(Gtk.Grid):
    """Swatch, name and figure per part: the legend for a segmented bar, with figures always visible."""

    def __init__(self) -> None:
        super().__init__(column_spacing=8, row_spacing=6)

    def set_parts(self, parts: list[tuple[str, str | None, str]]) -> None:
        """parts: (name, color role or None for the neutral remainder, figure text)."""
        child = self.get_first_child()
        while child:
            following = child.get_next_sibling(); self.remove(child); child = following
        for index, (name, role, figure) in enumerate(parts):
            label = Gtk.Label(label=name, xalign=0, hexpand=True); label.add_css_class("legend-label")
            value = Gtk.Label(label=figure, xalign=1); value.add_css_class("meter-figure")
            self.attach(legend_swatch(role), 0, index, 1, 1); self.attach(label, 1, index, 1, 1); self.attach(value, 2, index, 1, 1)


class RangeMeter(Chart):
    """A reading on a shared scale: the bar is now, a faint band behind it spans the minimum to the
    maximum seen, and a tick marks the device's own limit. Orange within 10 units of that limit."""

    WARN_MARGIN = 10.0

    def __init__(self) -> None:
        super().__init__(14)
        self.value: float | None = None; self.low: float | None = None; self.high: float | None = None
        self.limit: float | None = None; self.scale = 100.0; self.unit = "°C"

    def set_reading(self, value: float | None, low: float | None, high: float | None, limit: float | None, scale: float, unit: str = "°C") -> None:
        self.value, self.low, self.high, self.limit, self.scale, self.unit = value, low, high, limit, scale, unit
        self.queue_draw()
        if value is not None:
            text = f"{value:.0f} {unit}"
            if low is not None and high is not None: text += f", ranged {low:.0f} to {high:.0f}"
            if limit: text += f", limit {limit:.0f}"
            self.describe(text)

    def warn(self) -> bool:
        return self.value is not None and self.limit is not None and self.value >= self.limit - self.WARN_MARGIN

    def draw(self, cr, width: int, height: int) -> None:
        bar = 10 if apple() else 8; y = (height - bar) / 2
        x_of = lambda value: width * max(0.0, min(1.0, value / self.scale)) if self.scale else 0
        self.ink(cr, 0.10); _rounded_rect(cr, 0, y, width, bar, bar / 2); cr.fill()
        role = "series2" if self.warn() else "series1"; colour = series_color(role)
        if apple():   # coloured by the room left to the part's own limit, or to the top of the scale where it reports none
            room = (self.limit if self.limit else self.scale) - (self.value or 0.0)
            colour = tone_color(None if self.value is None else "bad" if room <= self.WARN_MARGIN else "warn" if room <= 2.5 * self.WARN_MARGIN else "good")
        if self.low is not None and self.high is not None and self.high > self.low:
            cr.set_source_rgba(*colour, 0.30); _rounded_rect(cr, x_of(self.low), y, max(2, x_of(self.high) - x_of(self.low)), bar, bar / 2); cr.fill()
        if self.value is not None:
            filled = max(bar, x_of(self.value)); _fade(cr, colour, 0, 0, filled, 0, 0.62, 1.0); _rounded_rect(cr, 0, y, filled, bar, bar / 2); cr.fill()
        if self.limit and self.limit <= self.scale:
            self.ink(cr, 0.55); cr.rectangle(x_of(self.limit) - 1, 0, 2, height); cr.fill()

    def tooltip_at(self, x, y, width, height):
        if self.value is None: return None
        text = f"Now {self.value:.1f} {self.unit}"
        if self.low is not None and self.high is not None: text += f" · lowest {self.low:.1f} · highest {self.high:.1f}"
        if self.limit: text += f" · limit {self.limit:.0f} {self.unit}"
        return text


class ClockBars(Chart):
    """One column per logical CPU on a shared 0–maximum clock scale, labelled underneath."""

    def __init__(self) -> None:
        super().__init__(120)
        self.values: list[tuple[str, float]] = []; self.maximum = 1.0

    def set_values(self, values: list[tuple[str, float]], maximum: float) -> None:
        self.values = values; self.maximum = max(maximum, max((value for _n, value in values), default=1.0), 1.0); self.queue_draw()
        if values:
            self.describe("; ".join(f"{name} {value:,.0f} MHz" for name, value in values) + f"; scale up to {self.maximum:,.0f} MHz")

    def _columns(self, width: int) -> tuple[float, float]:
        count = max(1, len(self.values)); gap = 6.0
        return (width - gap * (count - 1)) / count, gap

    def draw(self, cr, width: int, height: int) -> None:
        if not self.values: return
        label_height = 18; baseline = height - label_height; column, gap = self._columns(width)
        top = 16  # room for the maximum's label
        self.ink(cr, 0.12); cr.rectangle(0, baseline, width, 1); cr.fill()
        cr.set_dash([3, 3]); self.ink(cr, 0.22); cr.set_line_width(1); cr.move_to(0, top + 0.5); cr.line_to(width, top + 0.5); cr.stroke(); cr.set_dash([])
        self.text(cr, f"{self.maximum / 1000:.1f} GHz maximum", width, top - 2, align="right", valign="bottom", alpha=0.55)
        for index, (name, value) in enumerate(self.values):
            x = index * (column + gap)
            hovered = self.hover_x is not None and x <= self.hover_x <= x + column
            cr.set_source_rgba(*series_color("series1"), 1.0 if hovered or self.hover_x is None else 0.55)
            _top_rounded_column(cr, x, baseline, column, max(2, (baseline - top) * value / self.maximum)); cr.fill()
            self.text(cr, name.replace("CPU ", ""), x + column / 2, baseline + 3, align="center", alpha=0.6)

    def tooltip_at(self, x, y, width, height):
        column, gap = self._columns(width)
        index = int(x // (column + gap))
        if 0 <= index < len(self.values):
            name, value = self.values[index]; return f"{name}: {value:,.0f} MHz of {self.maximum:,.0f}"
        return None
