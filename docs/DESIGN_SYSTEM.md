# Design system

The current reference for how My Fedora Center looks and how its numbers are shown. It
replaces the earlier "Stage 1" notes, which described ring charts, a fixed 1080 px content
width and card grids that are no longer used.

## Layout

- **Navigation.** An `Adw.NavigationSplitView` sidebar groups the pages (Overview, System,
  Software, Diagnostics, App). Below 720sp the sidebar becomes its own page with a back button.
- **Width.** Every page fills the window (`make_page_container()`, an `Adw.Bin`); only the shared
  side margin `PAGE_SIDE_MARGIN` (24 px) keeps content off the edges.
- **Breakpoints** live on the window and are explicit, never left to wrapping. Only one
  `Adw.Breakpoint` applies at a time (the last matching one), so each carries every setter it needs:
  - `max-width: 1500sp` — Dashboard "medium" layout; the Apps side panel floats over the table.
  - `max-width: 1100sp` — Dashboard "narrow" layout; Apps hides the PID and Swap columns.
  - `max-width: 720sp` — the navigation sidebar collapses as well.
- **Page actions** sit in the content header (`header_action`), labelled, one per page.
- **Cards.** `make_insight_card(title, meta)` gives every chart the same frame: a title, an optional
  right-aligned meta (scale, time window, source) and a caption underneath.

## Charts (`my_fedora_center/charts.py`)

All charts are native cairo drawings with an image accessibility role and a text description
generated from their data, a hover tooltip, and theme-aware colours.

| Data | Form | Widget |
|---|---|---|
| One value against its whole (drive used, battery, signal) | Meter | `MeterBar` |
| Several values on one shared scale (temperatures, processes, sizes) | Ranked bars | `MeterList` |
| One whole split into parts (memory, startup phases, service states) | Segmented bar + legend with figures | `SegmentedBar` + `LegendList` |
| A trend in a tile | Sparkline | `Sparkline` |
| Values over time (percent or rates) | Lines, direct-labelled at the end | `TimeSeriesChart` |
| Daily totals | Columns; hollow tick for a day with no record | `ColumnChart` |

Rules that hold everywhere:

- **Never invent data.** A first sample has no rate yet (shown as "…" or "Measuring", not 0). A day
  without a record is a hollow tick, not a zero column. Missing values never become zero.
- **Gaps are gaps.** Lines break where readings stopped (`split_on_gaps`); a saved-history chart
  spans the whole chosen window so a few minutes of data are not stretched across it.
- **One axis per chart.** Rates scale to their data; percentages are 0–100%. Axis labels are measured
  so they are never clipped.
- **Text uses text colours**, never a series colour. Every multi-part chart prints names and figures.
- **Captions explain the number** in one plain sentence (`dashboard_insights.py`), and say what a
  number cannot tell (for example, that a busy log source is not necessarily a problem).

## Colour

Categorical slots 1–5 of the dataviz reference palette (blue, orange, aqua, yellow, magenta),
validated with `validate_palette.js` against Adwaita card surfaces (light `#ffffff`, dark `#2e2e32`).
Every check passes in both modes; three light-mode slots sit below 3:1 contrast, so any chart that
uses them shows names and figures beside it. The neutral remainder (free memory, inactive) uses the
foreground colour at low opacity. Status (attention) rows pair an icon with text, never colour alone.

## Controls

Actions that change something follow one pattern (`app_controls_view.ControlsBox`):

- Anything that can lose work asks first in an `Adw.AlertDialog` that names the target and the
  consequence; the default response is Cancel.
- A control that is not allowed is shown turned off with its reason (owned by the system, part of
  the desktop session, or this app itself), never hidden silently.
- Results appear as a toast; the page resamples afterwards.

## Customizable Dashboard

Tiles and cards are placed by `card_placements` and `tile_placements` in
`dashboard_insights.py` from the order the person chose. Rows are filled left to right, and the
last card of a row widens to the edge, so any selection forms a full rectangle (the tests try
every subset). In the wide layout the attention panel, when shown, is a column beside the other
cards. With the original order, a narrow window still shows attention first.

## Outside the window

The Mini View and the GNOME Shell extension show the same figures in the same words as the
Dashboard (`quick_readings.describe`, `readings.js describe`): missing values read
"Unavailable" or "…", never 0. Desktop widgets are dark translucent cards so they stay readable
on any wallpaper.

## Icons

Symbolic icons come from the Adwaita theme only; `tests/test_icon_names.py` fails if a name used in
the code is missing from the installed theme. The app icon is `data/icons/io.github.myfedoracenter.Dashboard.svg`.
