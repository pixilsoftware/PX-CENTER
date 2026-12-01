"""Small reusable GTK4 visual foundations for My Fedora Center."""
from __future__ import annotations

import math
import gi
gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gdk, Gtk, GLib, GObject, Pango


# Every page fills the window width; only the shared side margin keeps content off the edges.
PAGE_SIDE_MARGIN = 24


def esc(text: object) -> str:
    """Text for a list row. Rows read their title and subtitle as markup, so a plain "&" or "<" in a name
    (a drive called "Photos & Videos", a page called "Storage & Cleanup") would otherwise blank the whole line."""
    return GLib.markup_escape_text("" if text is None else str(text))


def make_page_container() -> Adw.Bin:
    """Full-width page container (replaces the former fixed-width clamp)."""
    return Adw.Bin(hexpand=True)


def card_columns(width: int, cards: int, most: int, least_width: int, spacing: int) -> int:
    """How many cards sit side by side in a row of this width: as many as fit at their least useful width,
    never more than the page asked for or than there are cards, and always at least one."""
    if cards <= 0: return 1
    fit = (max(width, 0) + spacing) // (least_width + spacing)
    columns = max(1, min(most, cards, fit))
    # Four cards in three columns would leave one alone on its own line; two and two reads better. A last line
    # must hold at least half as many cards as a full one, or the row drops to fewer columns.
    while columns > 1 and cards % columns and cards % columns < (columns + 1) // 2: columns -= 1
    return columns


def card_lines(cards: int, columns: int) -> list[int]:
    """Cards per line. A last line that is short is not left with a hole beside it: its cards share the full width."""
    return [min(columns, cards - start) for start in range(0, cards, columns)]


class CardRowLayout(Gtk.LayoutManager):
    """Lays cards out side by side with no gaps: every card in a line is as tall as the tallest one, the lines fill the
    full width, and the number of columns follows the width it is given, so it holds on any screen or window size."""

    def __init__(self, columns: int, least_width: int, spacing: int) -> None:
        super().__init__(); self.columns = columns; self.least_width = least_width; self.spacing = spacing

    @staticmethod
    def _cards(widget: Gtk.Widget) -> list[Gtk.Widget]:
        found = []; child = widget.get_first_child()
        while child is not None:
            if child.should_layout(): found.append(child)
            child = child.get_next_sibling()
        return found

    def _plan(self, cards: list[Gtk.Widget], width: int) -> list[tuple[list[Gtk.Widget], int]]:
        """Each line as (its cards, the width each one gets)."""
        # A card that cannot be drawn as narrow as the page's least width counts for what it really needs,
        # so no card is ever handed less room than its own minimum.
        least = max([self.least_width] + [card.measure(Gtk.Orientation.HORIZONTAL, -1)[0] for card in cards])
        columns = card_columns(width, len(cards), self.columns, least, self.spacing); plan = []; start = 0
        for count in card_lines(len(cards), columns):
            plan.append((cards[start:start + count], max(1, (width - self.spacing * (count - 1)) // count))); start += count
        return plan

    def do_get_request_mode(self, _widget: Gtk.Widget) -> Gtk.SizeRequestMode:
        return Gtk.SizeRequestMode.HEIGHT_FOR_WIDTH

    def do_measure(self, widget: Gtk.Widget, orientation: Gtk.Orientation, for_size: int) -> tuple[int, int, int, int]:
        cards = self._cards(widget)
        if not cards: return 0, 0, -1, -1
        if orientation == Gtk.Orientation.HORIZONTAL:
            # The least it needs is one card's own least width (the cards then stack); what it would like is all columns side by side.
            least = max(card.measure(Gtk.Orientation.HORIZONTAL, -1)[0] for card in cards)
            wanted = min(self.columns, len(cards)); return least, max(least, wanted * self.least_width + self.spacing * (wanted - 1)), -1, -1
        width = for_size if for_size > 0 else max(card.measure(Gtk.Orientation.HORIZONTAL, -1)[0] for card in cards)
        least = natural = 0; plan = self._plan(cards, width)
        for line, each in plan:
            sizes = [card.measure(Gtk.Orientation.VERTICAL, max(each, card.measure(Gtk.Orientation.HORIZONTAL, -1)[0])) for card in line]
            least += max(size[0] for size in sizes); natural += max(size[1] for size in sizes)
        gaps = self.spacing * (len(plan) - 1); return least + gaps, natural + gaps, -1, -1

    def do_allocate(self, widget: Gtk.Widget, width: int, height: int, _baseline: int) -> None:
        cards = self._cards(widget)
        if not cards: return
        plan = self._plan(cards, width); heights = []
        for line, each in plan:
            sizes = [card.measure(Gtk.Orientation.VERTICAL, max(each, card.measure(Gtk.Orientation.HORIZONTAL, -1)[0])) for card in line]
            heights.append((max(size[0] for size in sizes), max(size[1] for size in sizes)))
        gaps = self.spacing * (len(plan) - 1)
        natural = sum(tall for _least, tall in heights) + gaps
        top = 0; mirrored = widget.get_direction() == Gtk.TextDirection.RTL
        for (line, each), (least, tall) in zip(plan, heights):
            tall = tall if height >= natural else least   # short of room, a line takes the least its cards can live with
            for index, card in enumerate(line):
                # The last card of a line takes the pixels left over by the division, so the line ends exactly at the edge.
                wide = each if index < len(line) - 1 else width - (each + self.spacing) * (len(line) - 1)
                left = (each + self.spacing) * index
                area = Gdk.Rectangle(); area.x = width - left - wide if mirrored else left; area.y = top; area.width = max(wide, 1); area.height = max(tall, 1)
                card.size_allocate(area, -1)
            top += tall + self.spacing


class CardRow(Gtk.Box):
    """Cards side by side, equal in height, filling the width, and stacking when the window is too narrow for them.
    The one way pages place cards next to each other, so no page is left with a hole beside a shorter card."""

    def __init__(self, columns: int = 2, least_width: int = 340, spacing: int = 16) -> None:
        super().__init__(hexpand=True)
        self.set_layout_manager(CardRowLayout(columns, least_width, spacing))

    def append(self, card: Gtk.Widget) -> None:
        # Whatever a card asked for on its own, in a row it fills its place: that is what makes the row even.
        card.set_valign(Gtk.Align.FILL); card.set_halign(Gtk.Align.FILL); super().append(card)


def make_page_header(title: str, description: str = "") -> Gtk.Box:
    """The top of every page: its name, then one or two sentences on what the page is for. One helper, so the
    distance between the two and the size of the text are the same on every page."""
    header = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
    name = Gtk.Label(label=title, xalign=0, ellipsize=Pango.EllipsizeMode.END); name.add_css_class("dashboard-title"); header.append(name)
    if description:
        about = Gtk.Label(label=description, xalign=0, yalign=0, wrap=True); about.add_css_class("dashboard-subtitle"); header.append(about)
    return header


def collapse_when_hidden(revealer: Gtk.Revealer) -> Gtk.Revealer:
    """A closed revealer takes no room. Left visible it is still a child of the page, so the page's spacing is
    counted on both sides of it and the gap there is twice as wide as everywhere else."""
    def follow(*_args: object) -> None:
        revealer.set_visible(revealer.get_reveal_child() or revealer.get_child_revealed())
    revealer.connect("notify::reveal-child", follow); revealer.connect("notify::child-revealed", follow); follow()
    return revealer


def make_page_banner(title: str, button_label: str) -> Adw.Banner:
    """A banner that takes no room while it has nothing to say. A hidden Adw.Banner is still a child of the page,
    so the page's spacing was counted around it and left a wider gap under the description on those pages."""
    banner = Adw.Banner(title=title, button_label=button_label)
    banner.bind_property("revealed", banner, "visible", GObject.BindingFlags.SYNC_CREATE)
    return banner


def make_insight_card(title: str, meta: Gtk.Widget | None = None) -> Gtk.Box:
    """Card with a title row (and optional right-aligned meta such as a scale or time window)."""
    card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12); card.add_css_class("insight-card")
    header = Gtk.Box(spacing=8)
    heading = Gtk.Label(label=title, xalign=0, hexpand=True, ellipsize=Pango.EllipsizeMode.END); heading.add_css_class("insight-title"); header.append(heading)   # a card's header never forces the window wider
    if meta is not None: header.append(meta)
    card.append(header)
    return card


class ListCard(Gtk.Box):
    """A titled card holding a list of rows: the look every page uses for a list. It takes rows through ``add`` like
    Adw.PreferencesGroup did, so a page of settings is built the same way and looks like the rest of the app."""

    def __init__(self, title: str, description: str = "") -> None:
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=12); self.add_css_class("insight-card")
        heading = Gtk.Label(label=title, xalign=0, wrap=True); heading.add_css_class("insight-title"); self.append(heading)
        if description: self.append(make_caption(description))
        self.rows = Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE); self.rows.add_css_class("boxed-list"); self.append(self.rows)

    def add(self, row: Gtk.Widget) -> None:
        self.rows.append(row)


def make_skeleton(cards: tuple[int, ...] = (3, 5, 3)) -> Gtk.Box:
    """Grey cards with softly pulsing lines, in the place the real cards will take: it shows that the page is
    reading, and roughly what is coming, instead of an empty page or half-built cards."""
    widths = (0.34, 0.92, 0.78, 0.86, 0.6, 0.72)
    box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=18)
    box.update_property([Gtk.AccessibleProperty.LABEL], ["Loading"])
    for lines in cards:
        card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=14); card.add_css_class("insight-card"); card.add_css_class("skeleton-card")
        for index in range(lines):
            # Each line is a share of the card's width, so the shape holds at any window size: the first is a short title.
            row = Gtk.Box(homogeneous=False); share = widths[index % len(widths)]
            bar = Gtk.Box(hexpand=True); bar.add_css_class("skeleton-bar")
            if index == 0: bar.add_css_class("skeleton-title")
            rest = Gtk.Box(hexpand=True)
            grid = Gtk.Grid(column_homogeneous=True, hexpand=True); grid.attach(bar, 0, 0, round(share * 50), 1); grid.attach(rest, round(share * 50), 0, 50 - round(share * 50), 1)
            row.append(grid); card.append(row)
        box.append(card)
    return box


class LoadingBody(Gtk.Stack):
    """Everything on a page below its header, with a skeleton in its place until the first figures arrive.
    A later refresh keeps the figures already shown, so the skeleton is seen once, when the page is first read."""

    def __init__(self, content: Gtk.Box, after: Gtk.Widget, cards: tuple[int, ...] = (3, 5, 3), waiting: bool = True) -> None:
        super().__init__(transition_type=Gtk.StackTransitionType.CROSSFADE, transition_duration=180, vhomogeneous=False, hhomogeneous=True)
        self.body = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=content.get_spacing())
        child = after.get_next_sibling()
        while child is not None:
            following = child.get_next_sibling(); content.remove(child); self.body.append(child); child = following
        self.add_named(make_skeleton(cards), "loading"); self.add_named(self.body, "body")
        self.loaded = not waiting; self.set_visible_child_name("loading" if waiting else "body")
        content.append(self)

    def start(self) -> None:
        """Shows the skeleton again, for a page that reads only when asked and has nothing on it yet."""
        if not self.loaded: self.set_visible_child_name("loading")

    def done(self) -> None:
        self.loaded = True; self.set_visible_child_name("body")


def make_insight_meta(text: str = "") -> Gtk.Label:
    label = Gtk.Label(label=text, xalign=1, ellipsize=Pango.EllipsizeMode.END); label.add_css_class("insight-meta")
    return label


def make_caption(text: str = "") -> Gtk.Label:
    """One plain sentence under a chart that says what the numbers mean."""
    label = Gtk.Label(label=text, xalign=0, wrap=True, max_width_chars=40); label.add_css_class("insight-caption")
    return label


def normalized_percentage(value: float | int | None) -> float | None:
    """Return an honest 0..100 percentage, or None for unavailable/invalid data."""
    if value is None:
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) and 0 <= number <= 100 else None


def percentage_of(part: int | float | None, total: int | float | None) -> float | None:
    if part is None or total is None:
        return None
    try:
        return normalized_percentage(float(part) * 100 / float(total)) if float(total) > 0 else None
    except (TypeError, ValueError, ZeroDivisionError):
        return None


class LabeledButton(Gtk.Button):
    """Button that shows an icon and its text together.

    Gtk.Button(label=..., icon_name=...) silently drops the label, because
    setting icon_name replaces the button's child with an image.
    """

    def __init__(self, label: str, icon_name: str) -> None:
        super().__init__()
        self._content = Adw.ButtonContent(label=label, icon_name=icon_name)
        self.set_child(self._content)
        self._update_accessible_label(label)

    def set_label(self, label: str) -> None:
        self._content.set_label(label)
        self._update_accessible_label(label)

    def get_label(self) -> str:
        return self._content.get_label()

    def _update_accessible_label(self, label: str) -> None:
        self.update_property([Gtk.AccessibleProperty.LABEL], [label])


def make_row_icon_button(label: str, icon_name: str) -> Gtk.Button:
    """Compact icon-only row action that still exposes its purpose as a tooltip and accessible name."""
    button = Gtk.Button(icon_name=icon_name, tooltip_text=label)
    button.update_property([Gtk.AccessibleProperty.LABEL], [label])
    return button


def make_surface_card() -> Gtk.Box:
    card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
    card.add_css_class("glass-card")
    return card


def make_detail_expander(title: str, content: Gtk.Widget) -> Gtk.Expander:
    expander = Gtk.Expander(label=title, use_underline=False)
    expander.add_css_class("technical-details"); expander.set_child(content)
    return expander


def make_control_flow(max_children: int = 4) -> Gtk.FlowBox:
    """A compact, wrapping control strip for filters and explicit actions."""
    flow = Gtk.FlowBox(
        selection_mode=Gtk.SelectionMode.NONE,
        column_spacing=10,
        row_spacing=10,
        min_children_per_line=1,
        max_children_per_line=max_children,
    )
    flow.set_valign(Gtk.Align.START)
    flow.add_css_class("control-flow")
    return flow


def hold(item: Gtk.ListItem, *links) -> None:
    """Remember a row's bindings (or (object, handler) pairs) on its own widget until unbind.

    Kept on the widget, not in a dict keyed by id(item): Python may hand out a new wrapper for the
    same row, so an id() key can miss on unbind and leave the reused row tied to its old entry."""
    release(item); item.get_child()._mfc_links = links


def release(item: Gtk.ListItem) -> None:
    child = item.get_child()
    for link in getattr(child, "_mfc_links", ()):
        if isinstance(link, tuple): link[0].disconnect(link[1])
        else: link.unbind()
    if child is not None: child._mfc_links = ()
