# Install My Fedora Center system-wide (used by packaging/my-fedora-center.spec) or into DESTDIR for testing.
PREFIX ?= /usr
DESTDIR ?=
APP_ID = io.github.myfedoracenter.Dashboard
DATADIR = $(DESTDIR)$(PREFIX)/share
LIBDIR = $(DATADIR)/my-fedora-center
EXTENSION_UUID = my-fedora-center@myfedoracenter.github.io
EXTENSIONDIR = $(DATADIR)/gnome-shell/extensions/$(EXTENSION_UUID)

.PHONY: install uninstall check

install:
	install -d $(LIBDIR)/my_fedora_center $(DESTDIR)$(PREFIX)/bin $(DATADIR)/applications $(DATADIR)/icons/hicolor/scalable/apps $(DATADIR)/metainfo
	install -m 0644 my_fedora_center/*.py $(LIBDIR)/my_fedora_center/
	printf '#!/usr/bin/sh\n# Run the installed My Fedora Center.\ncd %s/share/my-fedora-center && exec /usr/bin/python3 -m my_fedora_center.app "$$@"\n' "$(PREFIX)" > $(DESTDIR)$(PREFIX)/bin/my-fedora-center
	chmod 0755 $(DESTDIR)$(PREFIX)/bin/my-fedora-center
	install -m 0644 data/$(APP_ID).desktop $(DATADIR)/applications/$(APP_ID).desktop
	install -m 0644 data/icons/$(APP_ID).svg $(DATADIR)/icons/hicolor/scalable/apps/$(APP_ID).svg
	install -m 0644 data/$(APP_ID).metainfo.xml $(DATADIR)/metainfo/$(APP_ID).metainfo.xml
	install -d $(EXTENSIONDIR)
	install -m 0644 shell-extension/$(EXTENSION_UUID)/* $(EXTENSIONDIR)/

uninstall:
	rm -rf $(LIBDIR) $(EXTENSIONDIR)
	rm -f $(DESTDIR)$(PREFIX)/bin/my-fedora-center $(DATADIR)/applications/$(APP_ID).desktop \
	      $(DATADIR)/icons/hicolor/scalable/apps/$(APP_ID).svg $(DATADIR)/metainfo/$(APP_ID).metainfo.xml

check:
	desktop-file-validate data/$(APP_ID).desktop
	/usr/bin/python3 -B -m unittest discover -s tests
