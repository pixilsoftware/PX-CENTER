# Builds the source RPM for Fedora COPR ("make_srpm" build method).
# COPR calls: make -f .copr/Makefile srpm outdir=<dir> spec=<spec>
SPEC = packaging/px-center.spec
VERSION = $(shell sed -n 's/^Version:[[:space:]]*//p' $(SPEC))

srpm:
	dnf -y install git rpm-build
	git config --global --add safe.directory '*'
	mkdir -p $(outdir)
	git archive --prefix=px-center-$(VERSION)/ -o $(outdir)/px-center-$(VERSION).tar.gz HEAD
	rpmbuild -bs $(SPEC) --define "_sourcedir $(outdir)" --define "_srcrpmdir $(outdir)"
