"""The "Check Connection" section of the Network page: is the internet working, and how fast is it."""
from __future__ import annotations

import threading

import gi
gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, GLib, Gtk

from my_fedora_center.design_system import LabeledButton, make_caption, make_insight_card, make_insight_meta, esc
from my_fedora_center.network_tools import CHECK_HOST, SPEED_BYTES, SPEED_HOST, SPEED_SECONDS, ConnectionCheck, SpeedResult, check_connection, measure_download
from my_fedora_center.storage_cleanup import format_bytes

STEP_ICONS = {True: ("object-select-symbolic", "health-good"), False: ("dialog-warning-symbolic", "health-attention"), None: ("content-loading-symbolic", "health-unknown")}


class NetworkToolsMixin:
    """Adds the connection check and the speed measurement; both run only when their button is pressed."""

    def _build_tools(self) -> None:
        check = make_insight_card("Is the internet working?", make_insight_meta("Checks step by step, from this computer outwards"))
        self.check_verdict = Gtk.Label(label="Not checked yet.", xalign=0, wrap=True); self.check_verdict.add_css_class("summary-title"); check.append(self.check_verdict)
        self.check_advice = make_caption(""); self.check_advice.set_visible(False); check.append(self.check_advice)
        self.check_steps = Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE); self.check_steps.add_css_class("boxed-list"); self.check_steps.set_visible(False); check.append(self.check_steps)
        self.check_button = LabeledButton("Check Now", "network-transmit-receive-symbolic"); self.check_button.add_css_class("suggested-action"); self.check_button.set_halign(Gtk.Align.START)
        self.check_button.connect("clicked", self._run_check); check.append(self.check_button)
        check.append(make_caption(f"It sends a few test messages to your router and to {CHECK_HOST}, the address Fedora itself uses to notice a sign-in page. Nothing about you is sent."))
        self.tools_view.append(check)

        speed = make_insight_card("Download speed", make_insight_meta("A rough figure, measured now"))
        self.speed_value = Gtk.Label(label="Not measured yet.", xalign=0, wrap=True); self.speed_value.add_css_class("summary-title"); speed.append(self.speed_value)
        self.speed_detail = make_caption(""); self.speed_detail.set_visible(False); speed.append(self.speed_detail)
        self.speed_button = LabeledButton("Measure Speed", "folder-download-symbolic"); self.speed_button.set_halign(Gtk.Align.START)
        self.speed_button.connect("clicked", self._run_speed); speed.append(self.speed_button)
        speed.append(make_caption(f"Downloads up to {format_bytes(SPEED_BYTES)} of test data from {SPEED_HOST}, for at most {SPEED_SECONDS} seconds. "
                                  "That data counts towards a limited allowance, such as a phone hotspot."))
        self.tools_view.append(speed)

    # ---- connection check ---------------------------------------------------------------
    def _run_check(self, *_args: object) -> None:
        self.check_button.set_sensitive(False); self.check_verdict.set_label("Checking…"); self.check_advice.set_visible(False)
        def work():
            try: result = check_connection()
            except Exception as error:   # the button must come back whatever happens
                result = ConnectionCheck(False, "The check could not be finished.", f"Try again. ({error})", ())
            GLib.idle_add(self._show_check, result)
        threading.Thread(target=work, daemon=True).start()

    def _show_check(self, result: ConnectionCheck) -> bool:
        self.check_button.set_sensitive(True); self.check_button.set_label("Check Again")
        self.check_verdict.set_label(result.verdict)
        for name in ("health-good", "health-attention"): self.check_verdict.remove_css_class(name)
        self.check_verdict.add_css_class("health-good" if result.working else "health-attention")
        self.check_advice.set_label(result.advice); self.check_advice.set_visible(bool(result.advice))
        child = self.check_steps.get_first_child()
        while child: following = child.get_next_sibling(); self.check_steps.remove(child); child = following
        for step in result.steps:
            icon_name, css = STEP_ICONS[step.ok]
            row = Adw.ActionRow(title=esc(step.name), subtitle=esc(step.text)); row.set_subtitle_lines(2)
            icon = Gtk.Image.new_from_icon_name(icon_name); icon.add_css_class(css); row.add_prefix(icon)
            row.update_property([Gtk.AccessibleProperty.LABEL], [f"{step.name}: {'passed' if step.ok else 'not tried' if step.ok is None else 'problem'}. {step.text}"])
            self.check_steps.append(row)
        self.check_steps.set_visible(bool(result.steps))
        return GLib.SOURCE_REMOVE

    # ---- speed --------------------------------------------------------------------------
    def _run_speed(self, *_args: object) -> None:
        self.speed_button.set_sensitive(False); self.speed_value.set_label("Measuring…"); self.speed_detail.set_visible(False)
        def work():
            try: result, error = measure_download(), None
            except Exception as failure:
                result, error = None, str(failure)
            GLib.idle_add(self._show_speed, result, error)
        threading.Thread(target=work, daemon=True).start()

    def _show_speed(self, result: SpeedResult | None, error: str | None) -> bool:
        self.speed_button.set_sensitive(True); self.speed_button.set_label("Measure Again")
        if result is None:
            self.speed_value.set_label("The speed could not be measured."); self.speed_detail.set_label(error or ""); self.speed_detail.set_visible(bool(error))
            return GLib.SOURCE_REMOVE
        self.speed_value.set_label(result.text)
        self.speed_detail.set_label(f"Measured over {result.seconds:.1f} seconds; it used {format_bytes(result.bytes_used)} of data. "
                                    "Speeds change from minute to minute, and other devices on the same network share it.")
        self.speed_detail.set_visible(True)
        return GLib.SOURCE_REMOVE
