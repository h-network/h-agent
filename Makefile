PREFIX ?= /usr/local
bindir ?= $(PREFIX)/bin
DESTDIR ?=
telegram_dir = $(DESTDIR)$(bindir)/h_agent/telegram
telegram_files = $(wildcard examples/telegram/*.mjs sdk/src/*.ts) sdk/package.json sdk/package-lock.json sdk/tsconfig.json

.PHONY: all install uninstall test

all:
	@:

install:
	install -d "$(DESTDIR)$(bindir)"
	install -d "$(DESTDIR)$(bindir)/h_agent"
	install -m 0644 h-app/h_agent/*.py "$(DESTDIR)$(bindir)/h_agent/"
	install -d "$(telegram_dir)/examples/telegram" "$(telegram_dir)/sdk/src"
	install -m 0644 examples/telegram/*.mjs "$(telegram_dir)/examples/telegram/"
	install -m 0644 sdk/package.json sdk/package-lock.json sdk/tsconfig.json "$(telegram_dir)/sdk/"
	install -m 0644 sdk/src/*.ts "$(telegram_dir)/sdk/src/"
	install -m 0644 h-app/h-agent-lean-*.sh h-app/h-agent-lean-grok-*.md h-app/h-agent-local-*.sh h-app/h-agent-mcp-*.sh "$(DESTDIR)$(bindir)/"
	install -m 0755 h-app/h-agent "$(DESTDIR)$(bindir)/h-agent"
	install -m 0755 h-app/seedAccount "$(DESTDIR)$(bindir)/seedAccount"
	install -m 0755 h-app/h-agent-tuning.sh "$(DESTDIR)$(bindir)/h-agent-tuning.sh"
	install -m 0755 h-app/seedProfile "$(DESTDIR)$(bindir)/seedProfile"
	install -m 0755 h-app/setupConfigDir "$(DESTDIR)$(bindir)/setupConfigDir"
	install -m 0755 h-app/h-agent-profile-lib.sh "$(DESTDIR)$(bindir)/h-agent-profile-lib.sh"
	install -m 0755 h-app/h-agent-capture "$(DESTDIR)$(bindir)/h-agent-capture"

uninstall:
	rm -f $(foreach file,$(telegram_files),"$(telegram_dir)/$(file)")
	-rmdir "$(telegram_dir)/examples/telegram" "$(telegram_dir)/examples" "$(telegram_dir)/sdk/src" "$(telegram_dir)/sdk" "$(telegram_dir)"
	rm -f $(foreach file,$(wildcard h-app/h_agent/*.py),"$(DESTDIR)$(bindir)/h_agent/$(notdir $(file))")
	-rmdir "$(DESTDIR)$(bindir)/h_agent"
	rm -f $(foreach file,$(wildcard h-app/h-agent-lean-*.sh h-app/h-agent-lean-grok-*.md h-app/h-agent-local-*.sh h-app/h-agent-mcp-*.sh),"$(DESTDIR)$(bindir)/$(notdir $(file))")
	rm -f "$(DESTDIR)$(bindir)/h-agent"
	rm -f "$(DESTDIR)$(bindir)/seedAccount"
	rm -f "$(DESTDIR)$(bindir)/h-agent-tuning.sh"
	rm -f "$(DESTDIR)$(bindir)/seedProfile"
	rm -f "$(DESTDIR)$(bindir)/setupConfigDir"
	rm -f "$(DESTDIR)$(bindir)/h-agent-profile-lib.sh"
	rm -f "$(DESTDIR)$(bindir)/h-agent-capture"

test:
	./h-app/test/h-agent-test
	./h-app/test/grok-test
	./h-app/test/codex-mcp-test
	./h-app/test/agy-mcp-test
	./h-app/test/local-codex-test
	./h-app/test/local-grok-test
	./h-app/test/h-agent-capture-test
	./h-app/test/probe-provider-test
	./h-app/test/install-test
	./h-app/test/profile-test
	./h-app/test/accounts-test
	./h-app/test/tuning-test
	PYTHONPATH=h-app python3 -B -m unittest discover -s h-app/test -p 'test_*.py'
	python3 -B -m unittest discover -s benchmarks
	./h-app/test/clean-container/run.sh --host
