PREFIX ?= /usr/local
bindir ?= $(PREFIX)/bin
completiondir ?= $(PREFIX)/share/bash-completion/completions
python_modules := h_agent_run.py h_agent_adapters.py h_agent_context.py h_agent_session_info.py h_agent_dialogue.py h_agent_account.py \
	h_agent_client.py h_agent_setup.py h_agent_voice.py h_agent_messages.py h_agent_telegram.py h_agent_profile.py \
	h_agent_attachments.py h_agent_serve.py h_agent_serve_cli.py h_agent_serve_options.py h_agent_manage.py h_agent_pair.py h_agent_dataset.py h_agent_dataset_cli.py
DESTDIR ?=

.PHONY: all install uninstall test test-offline

all:
	@:

install:
	install -d "$(DESTDIR)$(bindir)"
	install -d "$(DESTDIR)$(completiondir)"
	install -m 0644 h-app/h-agent-completion.bash "$(DESTDIR)$(completiondir)/h-agent"
	install -m 0644 $(addprefix h-app/,$(python_modules)) "$(DESTDIR)$(bindir)/"
	install -m 0755 h-app/h-agent "$(DESTDIR)$(bindir)/h-agent"
	install -m 0755 h-app/seedProfile "$(DESTDIR)$(bindir)/seedProfile"
	install -m 0755 h-app/setupConfigDir "$(DESTDIR)$(bindir)/setupConfigDir"
	install -m 0755 h-app/h-agent-profile-lib.sh "$(DESTDIR)$(bindir)/h-agent-profile-lib.sh"
	install -m 0755 h-app/h-agent-launch-profile.sh "$(DESTDIR)$(bindir)/h-agent-launch-profile.sh"
	install -m 0755 h-app/h-agent-capture "$(DESTDIR)$(bindir)/h-agent-capture"

uninstall:
	rm -f "$(DESTDIR)$(completiondir)/h-agent"
	rm -f $(foreach module,$(python_modules),"$(DESTDIR)$(bindir)/$(module)")
	rm -f "$(DESTDIR)$(bindir)/h-agent"
	rm -f "$(DESTDIR)$(bindir)/seedProfile"
	rm -f "$(DESTDIR)$(bindir)/setupConfigDir"
	rm -f "$(DESTDIR)$(bindir)/h-agent-profile-lib.sh"
	rm -f "$(DESTDIR)$(bindir)/h-agent-launch-profile.sh"
	rm -f "$(DESTDIR)$(bindir)/h-agent-capture"

test:
	./tests/ci/h-agent-test
	./tests/ci/completion-test
	./tests/ci/grok-test
	./tests/ci/h-agent-capture-test
	./tests/ci/probe-provider-test
	./tests/ci/install-test
	./tests/ci/profile-test
	./tests/ci/run-output-test
	python3 -I -B tests/ci/context_test.py
	python3 -I -B tests/ci/dataset_test.py
	python3 -I -B tests/ci/session_info_test.py
	python3 -I -B tests/ci/messages_test.py
	python3 -I -B tests/ci/account_test.py
	python3 -I -B tests/ci/client_test.py
	python3 -I -B tests/ci/setup_test.py
	python3 -I -B tests/ci/voice_test.py
	python3 -I -B tests/ci/adapter_test.py
	python3 -I -B tests/ci/serve_test.py
	python3 -I -B tests/ci/serve_cli_test.py
	python3 -I -B tests/ci/serve_tls_test.py
	python3 -I -B tests/ci/pair_test.py
	python3 -I -B tests/ci/serve_options_test.py
	python3 -I -B tests/ci/serve_contract_test.py

test-offline:
	./tests/offline/lab-test
