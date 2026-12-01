# My Fedora Center

A Fedora system center built with Fedora's Python GTK4 and libadwaita bindings plus the
Python standard library, with no web server and no third-party Python packages. It reads
local system information with standard Fedora tools (such as `systemctl`, `nmcli`,
`journalctl`, `rpm`, `dnf5`, `flatpak`, `fwupdmgr` and UDisks2) without elevated rights.

Changes happen only when you ask, always after a confirmation that lists what will change,
and one at a time: installing updates or firmware, removing software, cleaning up space,
turning repositories on or off, installing codecs, upgrading Fedora, deleting selected Trash
files, controlling your own apps, and starting background recording or Wi-Fi tracking. System
changes go through `pkexec`, so GNOME asks for your password; Flatpak and fwupd ask through
their own permission prompts. Only the online checks you start (Check Online, firmware, new
Fedora versions) contact servers.

## Install the GNOME launcher

Install a launcher for the current user only:

```bash
./bin/install-launcher
```

This writes one entry to `${XDG_DATA_HOME:-$HOME/.local/share}/applications`
and copies the app icon from `data/icons/` to
`${XDG_DATA_HOME:-$HOME/.local/share}/icons/hicolor/scalable/apps`.
Search for **My Fedora Center** in Fedora's Apps menu to launch it. It always
starts this stable project directory, irrespective of the current working
directory.

To remove it safely:

```bash
./bin/install-launcher uninstall
```

Uninstalling removes both the launcher entry and the icon. Running the
installer again replaces the same launcher entry and icon; it does not create
duplicates.

## Install as a Fedora package

`packaging/my-fedora-center.spec` builds a noarch RPM that installs the app to
`/usr/share/my-fedora-center`, a `my-fedora-center` command, the desktop entry, the icon and
AppStream metadata (so it appears in GNOME Software and the Apps menu). To build and install:

```bash
sudo dnf install rpm-build make desktop-file-utils
```

```bash
mkdir -p ~/rpmbuild/SOURCES && git archive --prefix=my-fedora-center-0.3.2/ -o ~/rpmbuild/SOURCES/my-fedora-center-0.3.2.tar.gz HEAD
```

```bash
rpmbuild -ba packaging/my-fedora-center.spec && sudo dnf install ~/rpmbuild/RPMS/noarch/my-fedora-center-0.3.2-*.noarch.rpm
```

`git archive` packs the last commit, so commit your changes first. `make install DESTDIR=/some/dir`
stages the same files without root, for checking. The project has no license file yet; the spec
says `LicenseRef-Unspecified` until one is chosen.

## Launch from a terminal

From this project folder, run:

```bash
python3 -m my_fedora_center.app
```

After changing source code, close any existing **My Fedora Center** window
before launching again. GTK activates the already-running instance when one is
open, so a running older process cannot load newer source files.

The window opens on the **Dashboard**: what may need attention, live tiles for CPU, memory,
drive, battery and network, an activity chart, and insight cards for memory, temperatures,
top processes and daily Wi-Fi usage. The sidebar on the left opens every other page.

## Run focused tests

```bash
python3 -m unittest discover -s tests -v
```

## Optional passive Wi-Fi data tracking

Open **Network & Connectivity** and select **Start Tracking**. Only that explicit action installs and enables My Fedora Center's own `systemd --user` service for future logins. It samples local Wi-Fi interface byte counters every eight seconds and stores aggregate integer-byte measurements privately in `~/.local/state/my-fedora-center/wifi-usage.sqlite3`.

Select **Stop Tracking** to stop and disable that user service. The tracker never sends probes, requests, or telemetry, and it does not change the Wi-Fi connection. Its totals are device interface estimates: local traffic and protocol overhead can be included, while traffic from other devices sharing a hotspot is not counted.

For a tracked network, expand **Usage budget settings** to configure optional daily and billing-cycle allowances. Limits are reminders based on locally measured device traffic, not carrier-billing guarantees. The tracker can issue one local desktop notification per configured threshold (50%, 80%, or 100%) for each network and applicable day or billing cycle; it never disconnects or blocks Wi-Fi.

## Dashboard activity history

While the Dashboard is open, it saves one row per minute with the average and peak CPU
percentage and the average memory percentage to
`~/.local/state/my-fedora-center/activity.sqlite3` (folder `0700`, file `0600`).
Nothing else is stored. While the Dashboard is closed nothing is recorded unless you turn on
**Record activity in the background** in Settings, and rows older than seven days are deleted. Choose **24 hours** or
**7 days** in the Activity card to see it; periods without recordings appear as gaps,
never as zero.

## App controls (Performance → Apps)

Select an app or process to open its side panel, or choose **Open full page** for larger
graphs and its processes. Available controls, for your own processes only:

- **Stop** asks the app to close (like closing its window); **Force Stop** ends it
  immediately and unsaved work is lost. Both ask for confirmation first.
- **Pause / Resume** freezes and unfreezes the app.
- **Restart** stops the app and reopens it from its app entry; if it does not close
  within eight seconds it is not reopened.
- **Lower priority** gives it less CPU time when the computer is busy. Without
  administrator rights this cannot be undone until the app restarts, so it asks first.
- **Limits** cap CPU (share of the whole processor) and memory (a soft ceiling) on the
  app's systemd scope with `systemctl --user set-property --runtime`. They can be removed at
  any time and disappear when the app closes. Helpers that a browser moves outside its
  scope are not limited; the panel says how many.

Controls are turned off, with the reason shown, for processes owned by the system, for
your desktop session (for example gnome-shell, whose stopping would log you out) and for
My Fedora Center itself.

## Widgets

- **Customize the Dashboard.** Choose **Customize** on the Dashboard to show, hide and reorder
  its tiles and cards. Cards always fill the width, so hiding one never leaves a gap. Choices
  are saved in the settings file.
- **Mini View.** A small window with CPU, memory, network, battery, temperature and drive
  figures, refreshed every 2 seconds. Open it with the button beside the sidebar title,
  with Ctrl+M, from the app icon's right-click menu, or with `my-fedora-center --mini`. GNOME
  does not let apps keep themselves on top; right-click its title bar and choose
  **Always on Top**.
- **Top bar and desktop widgets.** These come from the GNOME Shell extension in
  `shell-extension/`. Install it from **Settings → Top bar and desktop widgets** (or it is
  already present when installed as a package), then log out and back in: GNOME on Wayland
  loads new extensions at login. Choose there whether the top bar shows CPU and memory and
  which desktop widgets show; the top bar menu can also hide or show the widgets. Drag the
  widgets to move them. The extension reads only `/proc`, the battery and the CPU's own
  thermal zone, so it never wakes a sleeping graphics card or disk.

## Disk Health and Sensors

- **Disk Health** (System → Disk Health) shows each drive's own SMART report through UDisks2,
  without administrator rights: a status of Good, Caution or Bad, the share of rated write
  life left, temperature with the drive's own limits, hours powered on, data read and written,
  unsafe shutdowns and every SMART value. The rules are in `disk_health.py`: Bad when the drive
  raises a critical warning, runs out of spare blocks or of rated life (or, for SATA, predicts
  its own failure); Caution for media errors or damaged sectors, 90% of rated life used, or
  running at its warning temperature. Error-log entries alone are not counted. A short
  self-test can be started from the page; the system may ask for your password. USB sticks
  and most USB adapters share no health data.
- **Sensors** (System → Sensors) lists every hwmon reading (temperatures, fans, voltages,
  power, current), processor power from Intel RAPL and the clock of each CPU, with minimum
  and maximum since the page opened. It refreshes every 2 seconds only while open. A device
  that is asleep, such as a discrete GPU, is listed but not read, so it is not woken up.

## Checks when the app opens

A few seconds after the window opens, My Fedora Center fills the Dashboard's **Quick look**
once: updates from the metadata already on this computer (`dnf5 --cacheonly`, `flatpak
--cached`, so nothing is downloaded or installed), the last startup time from
`systemd-analyze`, and errors and critical events from this boot's journal. The results also
appear on the Updates, Startup Check and Diagnostics pages. Turn this off in **Settings → When
the app opens**; **Check Online** on the Updates page is still the only check that contacts
your update servers.

## Installing updates

Each update shows its app icon (or an icon for its kind: library, kernel, firmware, driver …),
the installed and the new version, download and installed size, a one-line description, its
type and severity from Fedora's advisories (Security · Critical, Bug fix, Enhancement) and a
Restart badge when it usually needs one. The summary adds the total download, a breakdown by
type and where updates come from; the list can be searched, filtered (security, bug fixes,
apps, needs a restart) and sorted by name, size or type, and **Select Security Updates**
ticks every security fix. All of this is read from local data during the check.


On **System Updates**, **Install All** installs every available update, and **Install
Selected** only the ones ticked in the lists ("Select all" covers the folded rows too). After a
confirmation, Fedora packages are installed with `pkexec dnf5 upgrade` (GNOME asks for your
password) and Flatpak apps with `flatpak update`. Output appears live on the page and is kept
in `~/.local/state/my-fedora-center/update-install.log`. Each step runs in its own session and
writes to that file, so closing the window cannot break a transaction half way; the app asks
before closing while an install runs. Afterwards it checks, from local data only, whether a
restart is needed and offers **Restart Now**.

## Maintenance (Software → Maintenance)

- **Firmware**: updates for the BIOS/UEFI, drives and docks from your device makers through
  fwupd, with release notes; **Check Online** downloads fresh firmware information.
- **Free up space**: older kernels (the running one and the newest are always kept), packages
  nothing needs anymore, Flatpak runtimes no app uses (Flatpak's own list), downloaded package
  files and old system logs. Each shows its size and exactly what goes before you confirm.
- **Software sources and codecs**: turn on RPM Fusion (its documented release packages), show all
  Flathub apps, install multimedia codecs and hardware video decoding for this computer's
  graphics in one transaction, and turn package repositories on or off.
- **Fedora version**: checks fedoraproject.org (on request) for a newer Fedora, downloads it with
  `dnf5 system-upgrade download` and upgrades during a restart. Updates can also be prepared now
  and installed during the next restart (**Install Fedora packages during the next restart** in
  the install confirmation, ticked automatically for system components such as the kernel).

Every change runs through the same task panel: confirmation first, `pkexec` (or Flatpak and
fwupd's own permission prompts), live output, a log in `~/.local/state/my-fedora-center/`, and
Try Again or Restart Now when relevant. **Installed Software** can also remove apps: it first
asks dnf (with `--assumeno`, so nothing changes) what would go, and Fedora refuses to remove
packages the system needs. Click any update for its advisory: what it fixes, CVEs and bug
reports, and a link to Fedora's update page. With the background recorder on, you are also
notified when a drive reports a problem and when important security updates are waiting.
