Name:           px-center
Version:        0.6.3
Release:        1%{?dist}
Summary:        See what needs attention on your Fedora computer
License:        MIT
Source0:        %{name}-%{version}.tar.gz
BuildArch:      noarch
# Formerly My Fedora Center: installing PX-CENTER replaces it.
Obsoletes:      my-fedora-center < 0.5.0
Provides:       my-fedora-center = %{version}-%{release}

BuildRequires:  make
BuildRequires:  desktop-file-utils
BuildRequires:  libappstream-glib
BuildRequires:  python3-devel
Requires:       python3
Requires:       python3-gobject
Requires:       python3-rpm
Requires:       gtk4
Requires:       libadwaita
Requires:       systemd
Requires:       iproute
Requires:       pciutils
# The connection check and the speed test count lost packets with ping.
Requires:       iputils
# Updates, cleanup, repositories and removal; system changes ask for a password through polkit.
Requires:       dnf5
Requires:       polkit
Recommends:     dnf5-plugins
Recommends:     NetworkManager
Recommends:     libnotify
Recommends:     flatpak
Recommends:     fwupd
Recommends:     udisks2
# Reading a drive's health with administrator rights, where the system cannot read it by itself.
Recommends:     smartmontools
# The optional top bar and desktop widgets are a GNOME Shell extension.
Recommends:     gnome-shell
# The Security page reads and changes the firewall; Backup copies with rsync. Both say so when missing.
Recommends:     firewalld
Recommends:     rsync
# Checking RPM Fusion's setup packages against the keys Fedora ships for it.
Recommends:     distribution-gpg-keys

%description
A local system center for Fedora: what may need attention, live performance per
device, apps grouped over their processes with optional controls, sensors and
drive health, storage review and cleanup, updates and firmware, software sources
and codecs, services, startup timing, network usage and journal events.

Reading needs no administrator rights and stays on the computer. Changes such as
installing updates or firmware, removing software, cleaning up, turning on
repositories or upgrading Fedora run only when you ask, after a confirmation that
lists what will change; system changes ask for your password. Online checks
(updates, firmware, new Fedora versions) contact servers only when you start them.

%prep
%autosetup

%build
# Pure Python and data files: nothing to build.

%install
%make_install PREFIX=%{_prefix}
# The modules live outside site-packages, so they are byte-compiled explicitly for faster starts.
%py_byte_compile %{python3} %{buildroot}%{_datadir}/px-center/px_center

%check
desktop-file-validate %{buildroot}%{_datadir}/applications/io.github.pixilsoftware.PXCenter.desktop
appstream-util validate-relax --nonet %{buildroot}%{_datadir}/metainfo/io.github.pixilsoftware.PXCenter.metainfo.xml

%files
%license LICENSE
%doc README.md
%{_bindir}/px-center
%{_datadir}/px-center/
%{_datadir}/applications/io.github.pixilsoftware.PXCenter.desktop
%{_datadir}/icons/hicolor/scalable/apps/io.github.pixilsoftware.PXCenter.svg
%{_datadir}/icons/hicolor/symbolic/apps/io.github.pixilsoftware.PXCenter-symbolic.svg
%{_datadir}/metainfo/io.github.pixilsoftware.PXCenter.metainfo.xml
# Top bar and desktop widgets; each user turns it on in PX-CENTER → Settings.
%{_datadir}/gnome-shell/extensions/px-center@pixilsoftware.github.io/

%changelog
* Thu Dec 03 2026 Pixil Software <noreply@localhost> - 0.6.3-1
- The top bar menu and the desktop widgets use the same Phosphor icons as the app: a thermometer for heat, chips for
  the processor and memory, a graphics card, and arrows both ways for the network.
- Security fixes from outside reviews: installing updates is held to exactly what was shown; RPM Fusion and PX-CENTER's
  own update install only copies checked by the administrator; a real lock between app windows; private log and state
  files from the start; problem reports remove compressed IPv6, short user names, saved network names, emails and IDs.
- Safer system changes: the login screen, sshd, chronyd and crond cannot be stopped from here; kernels are never offered
  for removal without a reliable order; backups refuse links and restores never overwrite a folder.
- The phone widget is pasted as fixed code that only reads figures; the top bar keeps working after a failed reading.

* Thu Dec 03 2026 Pixil Software <noreply@localhost> - 0.6.2-1
- Processor power is no longer part of the first-run window's Allow All; it is offered only on the Sensors page, with a
  plain warning about the known attack it opens the door to.
- Installing firmware, installing a new Fedora version and undoing a package change now need a tick saying what they
  risk; stopping or disabling a service says to leave it alone when unsure.
- Problem reports say never to post them publicly.

* Thu Dec 03 2026 Pixil Software <noreply@localhost> - 0.6.1-1
- Terms of use are asked once on first start and shown again in Settings.
- The speed test judges a busy line by the delay it adds, so a small rise is no longer called choking.

* Thu Dec 03 2026 Pixil Software <noreply@localhost> - 0.6.0-1
- Network gains a Speed Test: download, upload, delay idle and busy, jitter and lost packets, with live charts and what
  the connection is good for.
- The sidebar folds to a narrow rail, with new icons; the account shows at the bottom. Mini View is removed.
- The dashboard gains a system line, quick actions, and processor heat and graphics tiles.
- Settings is split into tabs; PX-CENTER can open at login. The top bar can show the internet used this session.
- Settings shows the version, with a button to check for and install a newer one.

* Wed Dec 02 2026 Pixil Software <noreply@localhost> - 0.5.0-1
- My Fedora Center is now PX-CENTER, by Pixil Software: new name, icon, app id, command (px-center) and top bar
  extension. Settings and history are moved over from the old name; the old extension and background services are
  removed from the first-run window.

* Wed Dec 02 2026 PX-CENTER <noreply@localhost> - 0.4.0-1
- A small window when the app opens lists what this computer is missing (processor power, system messages, the top bar
  extension, extensions switched off) and allows it all with one password. Nothing is shown when nothing is missing.
- Settings can turn the window off and open it again with Check Now.

* Wed Dec 02 2026 PX-CENTER <noreply@localhost> - 0.3.2-1
- Sensors: graphics built into the processor are named on the Graphics tile, with where their heat is read.
- Sensor devices with technical driver names get plain titles (Dell fan and sensors, USB-C power).

* Wed Dec 02 2026 PX-CENTER <noreply@localhost> - 0.3.1-1
- Software network interfaces (containers, bridges, tunnels) no longer listed as cables on Performance or in the network summary.
- An empty data-usage chart shows no axis figures.
- Fans named plainly, and a stopped fan is "Not spinning" rather than 0 RPM.

* Wed Dec 02 2026 PX-CENTER <noreply@localhost> - 0.3.0-2
- Published under the MIT license.

* Sun Nov 29 2026 PX-CENTER <noreply@localhost> - 0.3.0-1
- Charts: percentages as rings, thicker bars, smooth lines with the present value at the end, rounded day columns.
- One colour rule in the app and the desktop widgets: green fine, orange worth a look, red act now; plain figures neutral.
- Quick look rows show their state; clearer axis on Data used per day; "On charger" for battery draw.
- Notices package work started outside the app (terminal, software centre): says so, refuses a second change,
  holds back reads that would wait, and reads the lists again when it ends.
- System Updates shows that a check is running and when it finished.
- Top bar and widgets fit small and scaled screens; widgets snap to a grid of slots.

* Wed Nov 25 2026 PX-CENTER <noreply@localhost> - 0.2.0-1
- One look for every page, cards that fill the width at any window size, and grey placeholder cards while a page reads.
- Problem report: one file with a picture of every page, the system report, the app's own errors and the readings the
  hardware pages use, for whoever is helping.
- Processor power: says when Fedora keeps it for administrators, and can open it after a confirmation and the password.
- A phone or mouse battery is no longer shown as the computer's battery.
- Apps inside containers on the Updates page, status of this computer on the owner's phone, repeated log messages grouped.

* Sun Nov 15 2026 PX-CENTER <noreply@localhost> - 0.1.0-1
- First packaged release.
