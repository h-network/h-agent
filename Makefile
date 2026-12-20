PREFIX ?= /usr/local
bindir ?= $(PREFIX)/bin
DESTDIR ?=

.PHONY: all install uninstall test test-offline

all:
	@:

install:
	install -d "$(DESTDIR)$(bindir)"
	install -m 0755 h-app/h-agent "$(DESTDIR)$(bindir)/h-agent"
	install -m 0755 h-app/seedProfile "$(DESTDIR)$(bindir)/seedProfile"
	install -m 0755 h-app/setupConfigDir "$(DESTDIR)$(bindir)/setupConfigDir"
	install -m 0755 h-app/h-agent-profile-lib.sh "$(DESTDIR)$(bindir)/h-agent-profile-lib.sh"
	install -m 0755 h-app/h-agent-capture "$(DESTDIR)$(bindir)/h-agent-capture"

uninstall:
	rm -f "$(DESTDIR)$(bindir)/h-agent"
	rm -f "$(DESTDIR)$(bindir)/seedProfile"
	rm -f "$(DESTDIR)$(bindir)/setupConfigDir"
	rm -f "$(DESTDIR)$(bindir)/h-agent-profile-lib.sh"
	rm -f "$(DESTDIR)$(bindir)/h-agent-capture"

test:
	./h-app/test/ci/h-agent-test
	./h-app/test/ci/grok-test
	./h-app/test/ci/h-agent-capture-test
	./h-app/test/ci/probe-provider-test
	./h-app/test/ci/install-test
	./h-app/test/ci/profile-test

test-offline:
	./h-app/test/offline/lab-test
