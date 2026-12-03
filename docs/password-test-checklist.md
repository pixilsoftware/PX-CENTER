# Password test checklist

These steps change the system and ask for a password, so the automatic tests never run them for real. Run them once
on a real Fedora computer before calling a release finished. Write down what happened at each step (it worked, the
message it showed, or a screenshot), then save a problem report from **Diagnostics & Logs → Save Problem Report**.

Before you start: the app is up to date (**Settings → About**), nothing else is installing software (GNOME Software
is closed and no `dnf` is running in a terminal).

## 1. First-run window

1. Open **Settings → When the app opens → Permissions and top bar → Check Now**.
2. If something is listed, press **Allow All** and type the password once.
3. Expected: every row shows Done, or says why not. Log out and back in. Processor power shows on the Sensors page,
   and the system log shows on Diagnostics & Logs.

## 2. Processor power, off and on

1. On **Sensors**, press **Stop Showing Processor Power…** and **Turn Off**, then on again with
   **Show Processor Power…**.
2. Expected: one password question each time. The tile says Not allowed after turning it off and shows watts after
   turning it on.

## 3. Install from Installed Software

1. On **Installed Software**, search for a small app that is not installed (for example `gnome-chess`), choose the
   Fedora package, and press **Install…**.
2. Expected: a window lists exactly what will be installed. After the password, the app appears in the list and in
   the app menu.
3. Open it on the same page and press **Remove…**. Expected: the window names only that app.
4. In **Show output**, the line `PX-CENTER: checking that this still does what was shown…` comes before dnf's own
   lines: the change was checked against what the window showed before it ran.

## 4. Undo a package change

1. On **System Updates**, under **Recent package changes**, pick the removal from step 3 (or another small change).
2. Press **Undo…**. Expected: the window says what undoing would do before anything changes. Confirm, type the
   password, and check that the app is back in the app menu.
3. Pick a large system update and press **Undo…**. Expected: it explains why that cannot be undone and changes nothing.

## 5. Firewall allow and block

1. On **Security**, find a service in the firewall list that is blocked (for example a media server) and press
   **Allow…**.
2. Expected: a window names the service and its ports. After the password, the row shows Allowed.
3. Press **Block…** on the same row. Expected: back to Blocked. In a terminal,
   `firewall-cmd --list-services` shows the same as the page.

## 6. Eject a drive

1. Plug in a USB stick. On **Storage & Cleanup**, press **Eject** on it.
2. Expected: it finishes writing, the drive disappears from the list, and it is safe to unplug.

## 7. App inside a container

Only if the computer has an app installed inside a toolbox or distrobox container.

1. On **System Updates**, look for the container apps section and update them.
2. Expected: the window names the container and the app. After it finishes, the app still opens from the app menu.

## 8. System updates

1. On **System Updates**, press **Install All** when updates are waiting.
2. Expected: one password question, progress while it runs, and the list is empty at the end. If a restart is
   needed, the page says so.

## 9. A change that goes on after logging out

Steps that need the password run as a short-lived system service, so they finish even if you log out or the desktop
stops.

1. Start a large change (step 8 with many updates, or install a big app such as `libreoffice` on Installed Software)
   and type the password.
2. While it runs, log out, then log back in.
3. Expected: in a terminal, `systemctl list-units 'px-center-step-*'` shows it still running (or it has finished).
   Open PX-CENTER: it says the earlier change is still running and starts nothing on top of it. When it ends,
   `dnf5 history list` shows it finished, and the log in `~/.local/state/px-center/` has the whole output.

## 10. Updating PX-CENTER itself (Settings → This version)

Only possible once a release newer than the installed one is on GitHub.

1. Settings → This version → Check for Updates. It should say which version is out and its size.
2. Press "Update to …". The window lists "Update px-center …" and asks for the password.
3. The log first says "PX-CENTER: checking that this still does what was shown…", then dnf upgrades the package.
4. Close PX-CENTER and open it again: the version under "by Pixil Software" is the new one.

Tried in a test machine (0.5.0 from GitHub to a locally built 0.5.1, through the same check): it worked. Not yet tried with a
real password on a real desktop.
