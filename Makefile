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
	install -m 0755 h-app/h-agent-launch-profile.sh "$(DESTDIR)$(bindir)/h-agent-launch-profile.sh"
	install -m 0755 h-app/h-agent-capture "$(DESTDIR)$(bindir)/h-agent-capture"

uninstall:
	rm -f "$(DESTDIR)$(bindir)/h-agent"
	rm -f "$(DESTDIR)$(bindir)/seedProfile"
	rm -f "$(DESTDIR)$(bindir)/setupConfigDir"
	rm -f "$(DESTDIR)$(bindir)/h-agent-profile-lib.sh"
	rm -f "$(DESTDIR)$(bindir)/h-agent-launch-profile.sh"
	rm -f "$(DESTDIR)$(bindir)/h-agent-capture"

test:
	./tests/ci/h-agent-test
	./tests/ci/grok-test
	./tests/ci/h-agent-capture-test
	./tests/ci/probe-provider-test
	./tests/ci/install-test
	./tests/ci/profile-test

test-offline:
	./tests/offline/lab-test
