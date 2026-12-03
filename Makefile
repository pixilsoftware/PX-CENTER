# Install PX-CENTER system-wide (used by packaging/px-center.spec) or into DESTDIR for testing.
PREFIX ?= /usr
DESTDIR ?=
APP_ID = io.github.pixilsoftware.PXCenter
DATADIR = $(DESTDIR)$(PREFIX)/share
LIBDIR = $(DATADIR)/px-center
EXTENSION_UUID = px-center@pixilsoftware.github.io
EXTENSIONDIR = $(DATADIR)/gnome-shell/extensions/$(EXTENSION_UUID)

.PHONY: install uninstall check

install:
	install -d $(LIBDIR)/px_center $(DESTDIR)$(PREFIX)/bin $(DATADIR)/applications $(DATADIR)/icons/hicolor/scalable/apps $(DATADIR)/metainfo
	install -m 0644 px_center/*.py $(LIBDIR)/px_center/
	install -d $(LIBDIR)/px_center/icons
	install -m 0644 px_center/icons/* $(LIBDIR)/px_center/icons/
	printf '#!/usr/bin/sh\n# Run the installed PX-CENTER.\ncd %s/share/px-center && exec /usr/bin/python3 -m px_center.app "$$@"\n' "$(PREFIX)" > $(DESTDIR)$(PREFIX)/bin/px-center
	chmod 0755 $(DESTDIR)$(PREFIX)/bin/px-center
	install -m 0644 data/$(APP_ID).desktop $(DATADIR)/applications/$(APP_ID).desktop
	install -m 0644 data/icons/$(APP_ID).svg $(DATADIR)/icons/hicolor/scalable/apps/$(APP_ID).svg
	install -d $(DATADIR)/icons/hicolor/symbolic/apps
	install -m 0644 data/icons/$(APP_ID)-symbolic.svg $(DATADIR)/icons/hicolor/symbolic/apps/$(APP_ID)-symbolic.svg
	install -m 0644 data/$(APP_ID).metainfo.xml $(DATADIR)/metainfo/$(APP_ID).metainfo.xml
	install -d $(EXTENSIONDIR)
	install -m 0644 shell-extension/$(EXTENSION_UUID)/* $(EXTENSIONDIR)/

uninstall:
	rm -rf $(LIBDIR) $(EXTENSIONDIR)
	rm -f $(DESTDIR)$(PREFIX)/bin/px-center $(DATADIR)/applications/$(APP_ID).desktop \
	      $(DATADIR)/icons/hicolor/scalable/apps/$(APP_ID).svg $(DATADIR)/icons/hicolor/symbolic/apps/$(APP_ID)-symbolic.svg $(DATADIR)/metainfo/$(APP_ID).metainfo.xml

check:
	desktop-file-validate data/$(APP_ID).desktop
	/usr/bin/python3 -B -m unittest discover -s tests
