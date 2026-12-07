<p align="center">
  <img src="docs/screenshots/hero.png" alt="PX-CENTER: your Fedora computer, at a glance" width="100%">
</p>

<p align="center">
  <a href="https://github.com/pixilsoftware/PX-CENTER/releases/latest"><img src="https://img.shields.io/github/v/release/pixilsoftware/PX-CENTER?label=version&color=FDB900&style=for-the-badge" alt="Latest version"></a>
  <img src="https://img.shields.io/badge/for%20Fedora-44%20%7C%2045-51A2DA?style=for-the-badge" alt="For Fedora 44 and 45">
  <img src="https://img.shields.io/badge/built%20with-GTK%204%20%2B%20libadwaita-4A86CF?style=for-the-badge" alt="Built with GTK 4 and libadwaita">
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-MIT-2EC27E?style=for-the-badge" alt="MIT licence"></a>
</p>

<h3 align="center">One clear window for everything your Fedora computer is doing.</h3>

<p align="center">
  Health, speed, updates, storage, sensors and more, explained in plain words.<br>
  Free and open source. Nothing leaves your computer unless you ask.
</p>

<p align="center">
  <a href="#install"><b>Install</b></a> ·
  <a href="#what-you-get"><b>Features</b></a> ·
  <a href="#safe-by-design"><b>Safe by design</b></a> ·
  <a href="#privacy"><b>Privacy</b></a> ·
  <a href="#terms-of-use"><b>Terms</b></a>
</p>

<p align="center">
  <a href="docs/media/px-center-demo.mp4"><img src="docs/media/px-center-demo.gif" alt="PX-CENTER in 50 seconds" width="100%"></a><br>
  <sub>PX-CENTER in 50 seconds. <a href="docs/media/px-center-demo.mp4">Watch the full-quality video</a>.</sub>
</p>

---

## Install

On Fedora 44 or 45 with GNOME, one command:

```bash
sudo dnf install https://github.com/pixilsoftware/PX-CENTER/releases/latest/download/px-center.rpm
```

Then open **PX-CENTER** from the app menu. The first time, a small window lists anything Fedora keeps for you to
allow (such as reading the processor's power) and sets up the top bar extension; log out and back in once for the top
bar and the widgets.

From then on, **Settings → This version → Check for Updates** brings in new versions. Uninstall with
`sudo dnf remove px-center`.

<sub>If the link does not resolve on your system, open the [latest release](https://github.com/pixilsoftware/PX-CENTER/releases/latest)
and install the `.rpm` file it lists with `sudo dnf install ./<file>.rpm`.</sub>

## Why PX-CENTER

- **Everything in one place.** No more jumping between System Monitor, Software, Disks, Settings and the terminal.
- **Numbers that explain themselves.** Every figure says what it means: "47 °C below its limit", "Fine for online
  play", "1 of these needs a restart".
- **One colour language.** Green is fine, orange is worth a look, red needs you. Nothing else is coloured.
- **Made for GNOME.** GTK 4 and libadwaita, light and dark, and a sidebar that folds away on small screens.

## What you get

### A dashboard that tells you what matters

The processor, memory, drive, battery, heat and graphics as live rings, what needs attention, quick actions, and a
line about the computer itself. Choose and order the tiles you want.

<p align="center"><img src="docs/screenshots/dashboard.png" alt="The dashboard" width="90%"></p>

### An internet speed test, explained

Download, upload, delay when the line is idle and when it is busy, jitter and lost packets, drawn live while the test
runs. Then a verdict you can use: is this connection good for 4K, games and video calls? Every test is kept, so you
can see your speed over time.

<p align="center"><img src="docs/screenshots/speed.png" alt="The speed test" width="90%"></p>

### Sensors, hardware and battery

Every temperature against the part's own limit, processor power and clocks, a day of history, the parts inside your
computer in plain words, and how worn the battery is.

<table>
  <tr>
    <td width="50%"><img src="docs/screenshots/sensors.png" alt="Sensors"></td>
    <td width="50%"><img src="docs/screenshots/hardware.png" alt="Hardware and battery"></td>
  </tr>
</table>

### Updates and storage, without the terminal

See every update with its security advisories and how much it downloads, then install all of them or only the ones
you pick. Find what takes the space on your drive and free it safely.

<table>
  <tr>
    <td width="50%"><img src="docs/screenshots/updates.png" alt="System updates"></td>
    <td width="50%"><img src="docs/screenshots/storage.png" alt="Storage and cleanup"></td>
  </tr>
</table>

### Live figures in the top bar

A small GNOME Shell extension puts the figures you choose in the top bar (processor, memory, speed, the internet used
this session and more) and as widgets on your desktop.

<p align="center"><img src="docs/screenshots/top-bar.png" alt="Figures in the GNOME top bar" width="70%"></p>

### Light or dark, wide or narrow

It follows your GNOME style, and the sidebar folds to a slim rail (<kbd>F9</kbd>) so the page gets the room.

<table>
  <tr>
    <td width="50%"><img src="docs/screenshots/dashboard-light.png" alt="Light style"></td>
    <td width="50%"><img src="docs/screenshots/dashboard-folded.png" alt="The sidebar folded"></td>
  </tr>
</table>

### And more

| Page | What it does |
| --- | --- |
| **Performance** | Every device with its live chart, and apps grouped with their processes |
| **Disk Health** | Each drive's own health report, in plain words |
| **Drivers** | The driver each part uses |
| **Maintenance** | Firmware updates, software sources, codecs, new Fedora versions |
| **Installed Software** | Search, install and remove apps (Flatpak and Fedora packages), and undo a package change |
| **Network** | Data used per network, connection details and a connection check |
| **Security** | The firewall, and who may change the system |
| **Backup** | Dated backups to another drive |
| **Services, Startup, Diagnostics** | Background services, startup apps and time, and the system log |

## Safe by design

- **Reading never needs a password.** Every page works without one.
- **Nothing changes by surprise.** Installing, removing, cleaning up or opening a firewall port runs only when you ask,
  after a window that lists exactly what will change.
- **What you saw is what runs.** If the change Fedora would make is no longer the one you were shown, it stops.
- **System changes ask for your password**, through the same polkit window GNOME uses.

## Privacy

PX-CENTER contacts the internet only when you ask it to: checking for updates or firmware, looking for a new Fedora
version (off unless turned on in Settings), searching for software, running a speed test (with Cloudflare's speed
test servers) and checking for a new PX-CENTER (with GitHub). Optional features that record in the background
(activity history, Wi-Fi data tracking, status for your own phone over Tailscale) are off until you turn them on, and
keep their data in your home folder, readable only by you. There is no tracking and no account.

## When something looks wrong

[Open an issue](https://github.com/pixilsoftware/PX-CENTER/issues/new) and describe what you saw, with your Fedora
version and the PX-CENTER version (Settings → This version). **Issues are public:** do not paste anything personal
into them.

**Diagnostics & Logs → Save Problem Report** makes one file with a picture of every page, the system report, the
app's own errors and the readings the hardware pages use. It leaves out your user name, computer name, addresses and
serial numbers, but its pictures show what was on your screen, which can include your name, your Wi-Fi network and
folder names. Nothing is sent by the app. **Never attach it to a public issue.** If we need it, we will ask, and you
decide whether to share it privately after looking through it.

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
V=$(sed -n 's/^Version:[[:space:]]*//p' packaging/px-center.spec) && mkdir -p ~/rpmbuild/SOURCES && git archive --prefix=px-center-$V/ -o ~/rpmbuild/SOURCES/px-center-$V.tar.gz HEAD && rpmbuild -ba packaging/px-center.spec
```

Run the tests with:

```bash
python3 -B -m unittest discover -s tests
```

## Terms of use

PX-CENTER asks you to accept these terms the first time it opens, and shows them again in **Settings → This version**.

- **Free software, without warranty.** PX-CENTER is free software under the MIT License, provided "as is", without warranty of any kind.
- **In beta.** It is still being tested. It reads your computer and, only when you ask, changes it: installs and removes software, applies updates, cleans up files and changes settings. Any change to a computer can go wrong, including lost data or a computer that does not start.
- **Your decisions.** Every change is shown to you first and runs only when you confirm it. You are responsible for the changes you confirm. Back up anything important before making changes.
- **No liability.** To the fullest extent the law allows, Pixil Software and the people who contribute to PX-CENTER are not liable for any damage, data loss or other harm that comes from using it.
- **Independent.** PX-CENTER is an independent project. It is not affiliated with, endorsed or sponsored by the Fedora Project, Red Hat, the GNOME Foundation or Cloudflare. Their names belong to their owners and are used only to say what PX-CENTER works with.

The full warranty disclaimer and limitation of liability are in the [MIT License](LICENSE).

## License

MIT, © 2026 Pixil Software. See [LICENSE](LICENSE). Contributions are welcome under the same licence; see
[CONTRIBUTING](CONTRIBUTING.md). To report a security problem privately, see [SECURITY](SECURITY.md).

The menu, widget and top bar icons are from [Phosphor Icons](https://phosphoricons.com) (MIT, © 2023 Phosphor Icons); their licence is in
`px_center/icons/LICENSE-phosphor.txt`.

Fedora is a trademark of Red Hat, Inc. GNOME is a trademark of the GNOME Foundation. Cloudflare is a trademark of
Cloudflare, Inc. They are used here only to say what PX-CENTER works with; PX-CENTER is not affiliated with, endorsed or
sponsored by any of them.

<p align="center"><br><img src="data/icons/io.github.pixilsoftware.PXCenter.svg" width="56" alt=""><br><sub>Made by <b>Pixil Software</b></sub></p>
