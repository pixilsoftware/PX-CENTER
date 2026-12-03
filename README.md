<p align="center"><img src="data/icons/io.github.pixilsoftware.PXCenter.svg" width="128" alt="PX-CENTER"></p>

# PX-CENTER

A system center for Fedora, by Pixil Software. One window that tells you what needs attention on your computer and
what its numbers mean, with live figures in the GNOME top bar and as desktop widgets.

Everything is read on your computer without a password, and nothing is sent anywhere. Changes (installing updates,
removing software, cleaning up, opening a firewall port) run only when you ask, after a window that lists exactly
what will change, and system changes ask for your password.

## Install

On Fedora 44 or 45 with GNOME:

```bash
sudo dnf install https://github.com/pixilsoftware/PX-CENTER/releases/latest/download/px-center.rpm
```

If that link does not resolve on your system, open the [latest release](https://github.com/pixilsoftware/PX-CENTER/releases/latest)
and install the `.rpm` file it lists with `sudo dnf install ./<file>.rpm`.

Then open **PX-CENTER** from the app menu. The first time, a small window lists anything Fedora keeps for you to
allow (such as reading the processor's power) and sets up the top bar extension; log out and back in once for the top
bar and the widgets.

Upgrading is the same command. Uninstall with `sudo dnf remove px-center`.

## What it shows

- **Dashboard**: the processor, memory, drive and battery as rings coloured by how they stand, what may need
  attention, live activity, temperatures, the busiest apps, data used per day and a week of history.
- **Performance**: every device with its live chart, and apps grouped with their processes.
- **Hardware & Battery, Sensors, Disk Health, Drivers**: the parts, their temperatures and limits, battery wear,
  each drive's own health report, and the driver each part uses.
- **Storage & Cleanup, Maintenance**: what takes the space, what can be freed safely, firmware updates, software
  sources and codecs, new Fedora versions.
- **System Updates, Installed Software**: updates with their security advisories, searching and installing apps
  (Flatpak and Fedora packages), removing them, undoing a package change.
- **Network, Security, Backup, Services, Startup, Diagnostics & Logs**: data used per network, the firewall and
  who may change the system, dated backups to another drive, background services, startup time and the system log.

Colour on every chart means one thing: **green** all is well, **orange** worth a look, **red** act now. Figures that
carry no judgement (a size, a rate) use one calm neutral colour.

## Top bar and desktop widgets

A small GNOME Shell extension shows the figures you choose in the top bar and as widgets on your desktop. Choose
what shows in **Settings** or from the top bar menu. Widgets snap to a grid; drag one onto another to swap them, and
right-click a widget to switch between large and small.

## When something looks wrong

**Diagnostics & Logs → Save Problem Report** makes one file with a picture of every page, the system report, the
app's own errors and the readings the hardware pages use. It leaves out your user name, computer name, addresses and
serial numbers; the pictures may still show names you see on screen, so look through it before you send it. Nothing
is sent by the app.

## Build from source

```bash
git clone https://github.com/pixilsoftware/PX-CENTER.git && cd PX-CENTER
```

```bash
./bin/px-center
```

It needs Python 3, PyGObject, GTK 4 and libadwaita, all present on Fedora Workstation. To build the package:

```bash
sudo dnf install rpm-build make desktop-file-utils libappstream-glib python3-devel
```

```bash
mkdir -p ~/rpmbuild/SOURCES && git archive --prefix=px-center-0.6.0/ -o ~/rpmbuild/SOURCES/px-center-0.6.0.tar.gz HEAD && rpmbuild -ba packaging/px-center.spec
```

Run the tests with:

```bash
python3 -B -m unittest discover -s tests
```

## Privacy

PX-CENTER contacts the internet only when you ask it to: checking online for updates or firmware, looking for a new
Fedora version (off unless turned on in Settings), and searching for software. Optional features that record in the
background (activity history, Wi-Fi data tracking, status for your own phone over Tailscale) are off until you turn
them on, and keep their data in your home folder, readable only by you.

## Beta

PX-CENTER is in beta and still being tested. Use it at your own risk: Pixil Software is not responsible for any results or
damage that come from using it. Every change to the computer is listed and asked for first.

## License

MIT, © 2026 Pixil Software. See [LICENSE](LICENSE).

The menu icons are from [Phosphor Icons](https://phosphoricons.com) (MIT, © 2023 Phosphor Icons); their licence is in
`px_center/icons/LICENSE-phosphor.txt`.
