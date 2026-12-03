PREFIX ?= /usr
DESTDIR ?=
APP_ID = io.github.Kim2091.taskmon
LIBDIR = $(PREFIX)/lib/taskmon

.PHONY: install uninstall run

install:
	install -Dm644 taskmon.py $(DESTDIR)$(LIBDIR)/taskmon.py
	install -Dm644 sampler.py $(DESTDIR)$(LIBDIR)/sampler.py
	install -Dm644 apps.py $(DESTDIR)$(LIBDIR)/apps.py
	install -dm755 $(DESTDIR)$(PREFIX)/bin
	printf '#!/bin/sh\nexec python3 %s/taskmon.py "$$@"\n' '$(LIBDIR)' > $(DESTDIR)$(PREFIX)/bin/taskmon
	chmod 755 $(DESTDIR)$(PREFIX)/bin/taskmon
	install -Dm644 $(APP_ID).desktop $(DESTDIR)$(PREFIX)/share/applications/$(APP_ID).desktop

uninstall:
	rm -rf $(DESTDIR)$(LIBDIR)
	rm -f $(DESTDIR)$(PREFIX)/bin/taskmon
	rm -f $(DESTDIR)$(PREFIX)/share/applications/$(APP_ID).desktop

run:
	python3 taskmon.py
