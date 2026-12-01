# Final UI/UX Polish Backlog

This was the approved reference for the project-wide visual polish. **Status: applied (November 2026)** — see the summary at the end. The current design reference is `docs/DESIGN_SYSTEM.md`.

## Product direction

Use an Apple Human Interface Guidelines-inspired approach that feels native on Fedora GNOME: simple hierarchy, excellent readability, consistent spacing, discoverable controls, minimal noise, meaningful feedback, and clear system status. This is inspiration, not a macOS reproduction.

## Liquid Glass interpretation

Explore restrained translucency, soft layering, gentle highlights, subtle material depth, controlled transparency, and refined separation. Stay within GTK4/libadwaita capabilities; avoid fragile imitation, expensive blur, or animation. Accessibility, contrast, readability, and native performance take priority.

## Components and icons

Use generously rounded cards, soft container boundaries, comfortable padding, consistent corner radii, and rounded solid-fill primary buttons. Keep destructive actions visually distinct. Prefer one coherent family of monochrome filled/symbolic icons with consistent weight and sizing. Preserve recognizable original application icons where they identify processes.

## Accurate visualization

Prefer explanatory visuals over dense numbers when they materially help: donut charts for part-to-whole, progress bars for utilization, compact live graphs for real changing measurements, and trends only when genuine history exists. Never invent measurements, percentages, progress, or history; never rely on color alone.

## Experience standards

Keep the interface English-only and Fedora GNOME-native. Use human-readable explanations, predictable navigation, useful empty/loading/error states, minimal clicks, progressive technical detail, responsive behavior, and confirmations for dangerous operations. Do not add browser UI frameworks or dependencies solely for visuals.

## Application

These directions were applied after explicit authorization for the Final UI/UX Polish phase:
sidebar navigation, full-width pages, insight cards with captions, native charts (meters, ranked
bars, segmented bars, time series and daily columns) that follow the accurate-visualization rules
above, labelled page actions, consistent Adwaita icons, and confirmation dialogs for the few
actions that change the system. Restrained materials were kept to plain card surfaces; no blur
or glass imitation was added.

## Final QA notes, resolved

- Dashboard system information is now a single line under the insight grid, so the former
  three-tile layout question no longer applies.
- A `0.0 °C` sensor keeps its raw reading and is marked "likely off"; duplicate sensor names are
  numbered rather than guessed.
- Generic placeholder icons were replaced only with Adwaita icons that exist on the system; unknown
  processes keep a neutral fallback.

## Real-world checks (Fedora 44, 15 Nov 2026)

Run on the live system against targets created for the check, never against the user's own apps
or files.

- **App controls** on a Calculator started in its own `app-gnome-…scope`: pause (state `T`),
  resume, CPU limit 10% and memory ceiling 512 MB (read back through `current_limits`), both
  removed, priority lowered to nice 5, stop (exits in about 0.1 s). All succeeded without root.
- **Trash**: one test file sent to Trash with `gio trash` was the only target selected; it and its
  `.trashinfo` were removed, and the other Trash items were untouched.
- **Check Online** (`dnf5 --refresh`, Flatpak): finished in about 36 s, read-only.
- **Background recorder**: enabled from the app's own manager, wrote new minutes to the history
  and its alert state, then disabled with its unit removed, back to the original state.
- **Notifications** reach the desktop through `notify-send`.
- **Screen reader (AT-SPI)**: every button, switch and menu item on the opening page has a name and
  all 18 charts have descriptions; the remaining unnamed images are 16 px icons beside text. The
  app was announced as "app.py"; it now sets its program and application names.
