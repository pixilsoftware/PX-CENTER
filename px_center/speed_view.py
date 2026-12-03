"""The Speed Test tab of the Network page: one button, then speed, delay, jitter and lost packets, what they mean for
watching, games and calls, the connection the test went over, and how the speed has changed from test to test."""
from __future__ import annotations

import statistics
import threading
from datetime import datetime, timedelta

import gi
gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, GLib, Gtk

from px_center import speed_test as S
from px_center.charts import TimeSeriesChart
from px_center.design_system import LabeledButton, esc, make_caption, make_insight_card, make_insight_meta

USE_NOTE = ("The test moves about 5 to 60 MB to and from Cloudflare's public speed servers (fewer on a slow line), only when you "
            "press Test. Nothing about you is sent. Lost packets are counted with pings to Cloudflare's 1.1.1.1.")
STAGES = ("Delay", "Download", "Upload", "Lost packets")
STARS_FOR = (("Watching", "video-display-symbolic", S.watching), ("Games", "input-gaming-symbolic", S.gaming), ("Video calls", "camera-video-symbolic", S.calls))


def _figure(value: float | None, digits: int | None = None) -> str:
    """11.5 and 2.49 as measured; whole numbers from 100 up (and for delays, which are whole milliseconds)."""
    if value is None: return "–"
    if digits is None: digits = 0 if value >= 100 else 1 if value >= 10 else 2
    return f"{value:.{digits}f}"


def _when(iso: str, now: datetime | None = None) -> str:
    try: at = datetime.fromisoformat(iso)
    except ValueError: return ""
    now = now or datetime.now()
    day = "today" if at.date() == now.date() else "yesterday" if (now.date() - at.date()).days == 1 else f"{at:%-d %B}"
    return f"{day} at {at:%H:%M}"


class SpeedTestView(Gtk.Box):
    def __init__(self, tester: S.SpeedTest | None = None) -> None:
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=16)
        self.tester = tester or S.SpeedTest(); self._cancel = threading.Event(); self.running = False; self.result: S.Result | None = None

        # The speed, large, with the button beside it.
        self.hero = make_insight_card("Internet speed", None); self.hero.add_css_class("hero-card")
        self.when = make_insight_meta("Not tested yet"); self.hero.get_first_child().append(self.when)
        # The two figures, and the button beside them, or under them in a narrow window.
        row = Gtk.FlowBox(selection_mode=Gtk.SelectionMode.NONE, max_children_per_line=2, min_children_per_line=1, column_spacing=24, row_spacing=12)
        figures = Gtk.Box(spacing=32)
        self.down = self._big(figures, "↓ Download"); self.up = self._big(figures, "↑ Upload"); row.append(figures)
        self.button = LabeledButton("Test Speed", "ph-arrows-clockwise-symbolic"); self.button.add_css_class("suggested-action")
        self.button.set_valign(Gtk.Align.CENTER); self.button.set_halign(Gtk.Align.END); self.button.connect("clicked", self._clicked); row.append(self.button)
        self.hero.append(row)
        # While it runs: the four stages lighting up in turn, what is happening now, and how much is left.
        self.running_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10); self.running_box.set_visible(False)
        self.stages = Gtk.Box(spacing=8)
        self.stage_pills = []
        for name in STAGES:
            pill = Gtk.Label(label=name); pill.add_css_class("speed-stage"); self.stages.append(pill); self.stage_pills.append(pill)
        self.running_box.append(self.stages)
        line = Gtk.Box(spacing=12)
        self.now_doing = Gtk.Label(label="Starting…", xalign=0, hexpand=True); self.now_doing.add_css_class("speed-now"); line.append(self.now_doing)
        self.left = Gtk.Label(label="", xalign=1); self.left.add_css_class("speed-left"); line.append(self.left)
        self.running_box.append(line)
        self.progress = Gtk.ProgressBar(); self.progress.add_css_class("speed-progress"); self.running_box.append(self.progress)
        self.hero.append(self.running_box)
        self.headline = make_caption("Press Test Speed to measure how fast and how steady this connection is. It takes about half a minute.")
        self.hero.append(self.headline); self.append(self.hero)

        # Four figures on how steady the line is.
        # In pairs, so they are four in a row or two and two, never three and one left alone.
        self.figures = Gtk.FlowBox(selection_mode=Gtk.SelectionMode.NONE, homogeneous=True, max_children_per_line=2, min_children_per_line=1,
                                   column_spacing=14, row_spacing=14)
        self.tiles = {key: self._tile(title, unit) for key, title, unit in (("idle", "Delay, line idle", "ms"), ("loaded", "Delay, line busy", "ms"),
                                                                          ("jitter", "Jitter", "ms"), ("loss", "Packets lost", "%"))}
        keys = list(self.tiles)
        for first, second in (keys[0:2], keys[2:4]):
            pair = Gtk.Box(spacing=14, homogeneous=True); pair.append(self.tiles[first]); pair.append(self.tiles[second]); self.figures.append(pair)
        self.append(self.figures)

        # What happened during the test, as Cloudflare's own page draws it: the speed file by file, and the delay with
        # the line idle against the delay while it was busy.
        self.during = Gtk.FlowBox(selection_mode=Gtk.SelectionMode.NONE, homogeneous=True, max_children_per_line=2, min_children_per_line=1, column_spacing=16, row_spacing=16)
        speed_card = make_insight_card("Speed during the test", make_insight_meta("Each file, in Mbit/s"))
        self.speed_chart = TimeSeriesChart(maximum=None, formatter=lambda value: f"{value:.0f} Mbit/s", height=180); self.speed_chart.max_gap = 10 ** 9
        speed_card.append(self.speed_chart); self.speed_caption = make_caption(""); speed_card.append(self.speed_caption); self.during.append(speed_card)
        delay_card = make_insight_card("Delay, idle and busy", make_insight_meta("Each request, in ms"))
        self.delay_chart = TimeSeriesChart(maximum=None, formatter=lambda value: f"{value:.0f} ms", height=180); self.delay_chart.max_gap = 10 ** 9
        delay_card.append(self.delay_chart); self.delay_caption = make_caption(""); delay_card.append(self.delay_caption); self.during.append(delay_card)
        self.during.set_visible(False); self.append(self.during)

        # What it is good for.
        good = make_insight_card("What this connection is good for", make_insight_meta("From the figures above"))
        self.verdicts = Gtk.FlowBox(selection_mode=Gtk.SelectionMode.NONE, homogeneous=True, max_children_per_line=3, min_children_per_line=1,
                                    column_spacing=14, row_spacing=14)
        self.verdict_parts = {}
        for title, icon, _rule in STARS_FOR:
            box = Gtk.Box(spacing=12); box.add_css_class("live-tile")
            image = Gtk.Image.new_from_icon_name(icon); image.set_pixel_size(22); image.add_css_class("live-tile-icon"); image.set_valign(Gtk.Align.START); box.append(image)
            words = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=3, hexpand=True)
            name = Gtk.Label(label=title, xalign=0); name.add_css_class("summary-title"); words.append(name)
            stars = Gtk.Label(label="☆☆☆☆☆", xalign=0); stars.add_css_class("speed-stars"); words.append(stars)
            why = Gtk.Label(label="Not tested yet", xalign=0, wrap=True, max_width_chars=26, width_chars=18); why.add_css_class("metric-detail"); words.append(why)   # a set width, so three fit side by side
            box.append(words); self.verdicts.append(box); self.verdict_parts[title] = (stars, why)
        good.append(self.verdicts); self.append(good)

        # The connection and the history, side by side.
        bottom = Gtk.FlowBox(selection_mode=Gtk.SelectionMode.NONE, homogeneous=True, max_children_per_line=2, min_children_per_line=1, column_spacing=16, row_spacing=16)
        where = make_insight_card("Your connection")
        rows = Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE); rows.add_css_class("boxed-list")
        self.provider = Adw.ActionRow(title="Provider", subtitle="–"); self.server = Adw.ActionRow(title="Test server", subtitle="–")
        self.address = Adw.ActionRow(title="Public address", subtitle="Hidden"); self.address.set_subtitle_selectable(True)
        self.show_address = Gtk.Button(label="Show", valign=Gtk.Align.CENTER, sensitive=False); self.show_address.add_css_class("flat")
        self.show_address.connect("clicked", self._toggle_address); self.address.add_suffix(self.show_address)
        for row_widget in (self.provider, self.server, self.address): rows.append(row_widget)
        where.append(rows); bottom.append(where)
        history = make_insight_card("Speed over time", make_insight_meta("Saved tests"))
        self.chart = TimeSeriesChart(maximum=None, formatter=lambda value: f"{value:.0f} Mbit/s", height=190); self.chart.max_gap = 10 ** 9
        history.append(self.chart); self.history_caption = make_caption(""); history.append(self.history_caption); bottom.append(history)
        self.append(bottom)
        self.append(make_caption(USE_NOTE))
        saved = S.load_history()
        if saved: self._show(saved[-1], saved)
        else: self._show_history(saved)

    # ---- pieces ------------------------------------------------------------------------------------------------------
    @staticmethod
    def _big(row: Gtk.Box, title: str) -> Gtk.Label:
        column = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        name = Gtk.Label(label=title, xalign=0); name.add_css_class("metric-label"); column.append(name)
        line = Gtk.Box(spacing=6); value = Gtk.Label(label="–"); value.add_css_class("hero-value"); line.append(value)
        unit = Gtk.Label(label="Mbit/s", valign=Gtk.Align.END); unit.add_css_class("insight-meta"); unit.set_margin_bottom(8); line.append(unit)
        column.append(line); row.append(column); return value

    @staticmethod
    def _tile(title: str, unit: str) -> Gtk.Box:
        tile = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4); tile.add_css_class("live-tile")
        name = Gtk.Label(label=title, xalign=0); name.add_css_class("metric-label"); tile.append(name)
        line = Gtk.Box(spacing=6); tile.value = Gtk.Label(label="–"); tile.value.add_css_class("live-tile-value"); line.append(tile.value)
        measure = Gtk.Label(label=unit, valign=Gtk.Align.END); measure.add_css_class("insight-meta"); measure.set_margin_bottom(4); line.append(measure); tile.append(line)
        tile.note = Gtk.Label(label="", xalign=0, wrap=True); tile.note.add_css_class("metric-detail"); tile.append(tile.note)
        return tile

    # ---- running ------------------------------------------------------------------------------------------------------
    def _clicked(self, *_args) -> None:
        if self.running: self._cancel.set(); self.button.set_sensitive(False); return
        self.running = True; self._cancel.clear()
        self._set_button("Stop", "media-playback-stop-symbolic"); self.progress.set_fraction(0); self.now_doing.set_label("Starting…"); self.left.set_label("")
        self.running_box.set_visible(True); self._started = GLib.get_monotonic_time() / 1e6; self._stage(0)
        self._live = {"down": [], "up": [], "idle": [], "loaded": []}; self.down.set_label("–"); self.up.set_label("–")
        for tile in self.tiles.values(): tile.value.set_label("–"); tile.note.set_label("Measuring…")
        self.speed_chart.set_series([]); self.delay_chart.set_series([]); self.during.set_visible(True)
        self.speed_caption.set_label("Each file appears here as it arrives."); self.delay_caption.set_label("Solid line: the line idle. Dashed line: while the files move.")
        self.when.set_label("Testing now…")
        self.headline.set_label("Measuring. Anything else downloading or uploading meanwhile lowers the figures, so it is best left alone for half a minute.")
        self.tester.on_sample = lambda kind, seconds, value: GLib.idle_add(self._sample, kind, seconds, value)
        def work() -> None:
            try: result, problem = self.tester.run(lambda fraction, words: GLib.idle_add(self._progress, fraction, words), self._cancel.is_set), None
            except S.Cancelled: result, problem = None, "Stopped. Nothing was saved."
            except (OSError, ValueError): result, problem = None, "Cloudflare's speed servers could not be reached, so nothing was measured. Check the internet connection and try again."
            GLib.idle_add(self._finished, result, problem)
        threading.Thread(target=work, daemon=True).start()

    def _set_button(self, label: str, icon: str) -> None:
        self.button.set_label(label); self.button.get_child().set_icon_name(icon)

    def _progress(self, fraction: float, words: str) -> bool:
        """The bar, what is happening now, and the time left, worked out from how long the part done so far took."""
        if not self.running: return GLib.SOURCE_REMOVE
        self.progress.set_fraction(fraction); self.now_doing.set_label(words)
        stage = 0 if words.startswith(("Finding", "Measuring")) else 1 if words.startswith("Download") else 2 if words.startswith("Upload") else 3
        self._stage(stage)
        spent = GLib.get_monotonic_time() / 1e6 - self._started
        if fraction >= 0.99: self.left.set_label("100%")
        elif fraction > 0.08 and spent > 3:
            remaining = max(1, round(spent / fraction - spent))
            self.left.set_label(f"{fraction * 100:.0f}% · about {remaining} s left" if remaining < 90 else f"{fraction * 100:.0f}% · about {round(remaining / 60)} min left")
        else: self.left.set_label(f"{fraction * 100:.0f}% · working out the time left")
        return GLib.SOURCE_REMOVE

    def _stage(self, active: int) -> None:
        for index, pill in enumerate(self.stage_pills):
            for state in ("done", "active"): pill.remove_css_class(state)
            if index < active: pill.add_css_class("done"); pill.set_label(f"✓ {STAGES[index]}")
            else: pill.set_label(STAGES[index])
            if index == active: pill.add_css_class("active")

    def _sample(self, kind: str, seconds: float, value: float) -> bool:
        """One reading during the test: the charts grow, and the big figures show the latest speed."""
        if not self.running or kind not in self._live: return GLib.SOURCE_REMOVE
        self._live[kind].append((seconds, value))
        start = datetime.now() - timedelta(seconds=self._live[kind][-1][0])
        at = lambda trace: [(start + timedelta(seconds=moment), number) for moment, number in trace]
        if kind in ("down", "up"):
            (self.down if kind == "down" else self.up).set_label(_figure(value))
            self.speed_chart.set_series([("Download", "series1", at(self._live["down"])), ("Upload", "series2", at(self._live["up"]))])
        else:
            self.delay_chart.set_series([("Idle", "series1", at(self._live["idle"])), ("Busy", "series2", at(self._live["loaded"]))])
            if kind == "idle": self.tiles["idle"].value.set_label(_figure(statistics.median(v for _s, v in self._live["idle"]), 0))
            else: self.tiles["loaded"].value.set_label(_figure(statistics.median(v for _s, v in self._live["loaded"]), 0))
        return GLib.SOURCE_REMOVE

    def _finished(self, result: S.Result | None, problem: str | None) -> bool:
        self.running = False; self.button.set_sensitive(True); self._set_button("Test Again", "ph-arrows-clockwise-symbolic"); self.running_box.set_visible(False)
        self.tester.on_sample = lambda *_a: None
        if result is None:
            self.headline.set_label(problem or "")
            if self.result is not None: self._show(self.result, S.load_history() or [self.result])   # back to the last real result
            else: self.when.set_label("Not tested yet"); self.during.set_visible(False)
            if problem: self.headline.set_label(problem)
            return GLib.SOURCE_REMOVE
        try: S.save_result(result)
        except OSError: pass   # shown anyway; it only misses the history
        self._show(result, S.load_history() or [result])
        return GLib.SOURCE_REMOVE

    # ---- showing ------------------------------------------------------------------------------------------------------
    def _show(self, r: S.Result, history: list[S.Result]) -> None:
        self.result = r; self._set_button("Test Again", "ph-arrows-clockwise-symbolic")
        self.when.set_label(f"Measured {_when(r.when)}" + (f" · Cloudflare, {r.server.split(',')[0]}" if r.server else ""))
        self.down.set_label(_figure(r.download)); self.up.set_label(_figure(r.upload)); self.headline.set_label(S.headline(r))
        notes = S.quality_notes(r)
        for key, tile in self.tiles.items():
            value = getattr(r, key); tile.value.set_label(_figure(value, 1 if key == "loss" else 0))   # delays in whole ms
            for tone in ("good", "caution", "bad"): tile.value.remove_css_class(f"health-{tone}")
            if key in notes: tone, note = notes[key]; tile.value.add_css_class(f"health-{tone}"); tile.note.set_label(note)
            else: tile.note.set_label("Not measured")
        for title, _icon, rule in STARS_FOR:
            verdict = rule(r); stars, why = self.verdict_parts[title]
            stars.set_label("★" * verdict.stars + "☆" * (5 - verdict.stars))
            for count in range(1, 6): stars.remove_css_class(f"stars-{count}")
            stars.add_css_class(f"stars-{verdict.stars}"); why.set_label(verdict.why)
        self.provider.set_subtitle(esc(r.provider or "Not reported")); self.server.set_subtitle(esc(r.server or "Not reported"))
        self.address.set_subtitle("Hidden"); self.show_address.set_label("Show"); self.show_address.set_sensitive(bool(r.address))
        self._show_history(history); self._show_trace(r)

    def _show_trace(self, r: S.Result) -> None:
        """The charts of what happened during the test; hidden for a test saved before they were kept."""
        if not (r.download_trace or r.upload_trace or r.idle_trace): self.during.set_visible(False); return
        try: start = datetime.fromisoformat(r.when)
        except ValueError: start = datetime.now()
        at = lambda trace: [(start + timedelta(seconds=float(seconds)), float(value)) for seconds, value in trace]
        self.speed_chart.set_series([("Download", "series1", at(r.download_trace)), ("Upload", "series2", at(r.upload_trace))])
        self.delay_chart.set_series([("Idle", "series1", at(r.idle_trace)), ("Busy", "series2", at(r.loaded_trace))])
        files = len(r.download_trace) + len(r.upload_trace)
        self.speed_caption.set_label(f"{files} files moved. Small ones never reach full speed, so the figure above is from the largest files.")
        self.delay_caption.set_label("Solid: idle. Dashed: busy. On a steady connection the dashed line stays close to the solid one; far above it, calls and games lag whenever something downloads."
                                     if r.loaded_trace else "The delay while busy was not measured.")
        self.during.set_visible(True)

    def _toggle_address(self, *_args) -> None:
        shown = self.show_address.get_label() == "Hide"
        self.address.set_subtitle("Hidden" if shown else esc(self.result.address if self.result else ""))
        self.show_address.set_label("Show" if shown else "Hide")

    def _show_history(self, history: list[S.Result]) -> None:
        points = []
        for item in history:
            try: points.append((datetime.fromisoformat(item.when), item))
            except ValueError: pass
        self.chart.set_series([("Download", "series1", [(at, item.download) for at, item in points if item.download is not None]),
                               ("Upload", "series2", [(at, item.upload) for at, item in points if item.upload is not None])])
        downs = [item.download for _at, item in points if item.download is not None]
        self.chart.set_visible(len(downs) >= 2)   # one test is not a line yet
        self.history_caption.set_label("Each test is kept on this computer. Test again another time to see how the speed changes." if len(downs) < 2 else
                                       f"Download has been between {min(downs):.1f} and {max(downs):.1f} Mbit/s over the last {len(downs)} tests.")
