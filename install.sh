#!/usr/bin/env bash
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
set -euo pipefail

repo=${H_AGENT_REPOSITORY:-h-network/h-agent}
version=${H_AGENT_VERSION:-develop}
url=${H_AGENT_INSTALL_URL:-https://raw.githubusercontent.com/$repo/$version/h-app/h-agent}
destdir=${DESTDIR:-}
claude_version=${CLAUDE_VERSION:-2.1.311}
codex_version=${CODEX_VERSION:-0.166.0}
grok_version=${GROK_VERSION:-1.0.112}

if [ -z "${HOME:-}" ]; then
    if command -v getent >/dev/null 2>&1 && command -v id >/dev/null 2>&1; then
        HOME=$(getent passwd "$(id -u)" | cut -d: -f6)
        export HOME
    fi
    if [ -z "${HOME:-}" ]; then
        echo "error: cannot determine the invoking identity's home directory" >&2
        echo '       set HOME to the directory this identity should use' >&2
        exit 2
    fi
fi

if [ -n "${PREFIX:-}" ]; then
    prefix=$PREFIX
else
    prefix=${HOME%/}/.local
fi

case "$prefix" in
    /*) ;;
    *) echo "error: PREFIX must be an absolute path: $prefix" >&2; exit 2 ;;
esac
case "$destdir" in
    ""|/*) ;;
    *) echo "error: DESTDIR must be empty or an absolute path: $destdir" >&2; exit 2 ;;
esac

bindir=${destdir}${prefix%/}/bin
tmpdir=$(mktemp -d "${TMPDIR:-/tmp}/h-agent-install.XXXXXXXX")
trap 'rm -rf "$tmpdir"' EXIT HUP INT TERM
download=$tmpdir/h-agent

download_file() {
    if command -v curl >/dev/null 2>&1; then
        curl -fsSL "$1" -o "$2"
    elif command -v wget >/dev/null 2>&1; then
        wget -qO "$2" "$1"
    else
        echo 'error: installing h-agent requires curl or wget' >&2
        exit 127
    fi
}

installed_version_is() {
    local expected=${2//./\\.}
    [ -x "$1" ] && "$1" --version 2>/dev/null | grep -Eq "(^|[[:space:]])$expected([[:space:]]|$)"
}

install_claude() {
    local binary=$HOME/.local/bin/claude installer=$tmpdir/claude-install.sh \
        url=https://claude.ai/install.sh
    if installed_version_is "$binary" "$claude_version"; then
        echo "Claude Code $claude_version is already installed"
        return
    fi
    if ! download_file "$url" "$installer"; then
        echo "error: could not download the Claude Code installer ($url) — skipping claude, continuing" >&2
        return 1
    fi
    if ! bash "$installer" "$claude_version"; then
        echo "error: Claude Code $claude_version installer failed — skipping claude, continuing" >&2
        return 1
    fi
    if ! installed_version_is "$binary" "$claude_version"; then
        echo "error: Claude Code $claude_version installation could not be verified — skipping claude, continuing" >&2
        return 1
    fi
}

install_codex() {
    local binary=$HOME/.local/bin/codex installer=$tmpdir/codex-install.sh \
        url=https://chatgpt.com/codex/install.sh
    if installed_version_is "$binary" "$codex_version"; then
        echo "Codex CLI $codex_version is already installed"
        return
    fi
    if ! download_file "$url" "$installer"; then
        echo "error: could not download the Codex CLI installer ($url) — skipping codex, continuing" >&2
        return 1
    fi
    if ! CODEX_NON_INTERACTIVE=1 CODEX_INSTALL_DIR="$HOME/.local/bin" \
        sh "$installer" --release "$codex_version"; then
        echo "error: Codex CLI $codex_version installer failed — skipping codex, continuing" >&2
        return 1
    fi
    if ! installed_version_is "$binary" "$codex_version"; then
        echo "error: Codex CLI $codex_version installation could not be verified — skipping codex, continuing" >&2
        return 1
    fi
}

install_agy() {
    local binary=$HOME/.local/bin/agy installer=$tmpdir/agy-install.sh \
        url=https://antigravity.google/cli/install.sh
    if ! download_file "$url" "$installer"; then
        echo "error: could not download the agy installer ($url) — skipping agy, continuing" >&2
        return 1
    fi
    if ! bash "$installer" --dir "$HOME/.local/bin"; then
        echo "error: agy installer failed — skipping agy, continuing" >&2
        return 1
    fi
    if [ ! -x "$binary" ]; then
        echo "error: agy installation could not be verified — skipping agy, continuing" >&2
        return 1
    fi
}

install_grok() {
    local binary=$HOME/.local/bin/grok installer=$tmpdir/grok-install.sh \
        grok_bin=$HOME/.grok/bin url=https://x.ai/cli/install.sh
    if installed_version_is "$binary" "$grok_version"; then
        echo "Grok Build $grok_version is already installed"
        return
    fi
    # Only expose grok on PATH. The vendor installer also creates 'agent'
    # and 'gork' aliases and may edit a shell startup file by default.
    if { [ -e "$binary" ] || [ -L "$binary" ]; } && [ "$(readlink "$binary")" != "$grok_bin/grok" ]; then
        echo "error: $binary already exists and is not managed by h-agent, leaving it untouched" >&2
        return 1
    fi
    if ! installed_version_is "$grok_bin/grok" "$grok_version"; then
        if ! download_file "$url" "$installer"; then
            echo "error: could not download the Grok Build installer ($url) — skipping grok, continuing" >&2
            return 1
        fi
        if ! GROK_BIN_DIR="$grok_bin" PATH="$grok_bin:$PATH" SHELL=/bin/sh \
            bash "$installer" "$grok_version"; then
            echo "error: Grok Build $grok_version installer failed — skipping grok, continuing" >&2
            return 1
        fi
    fi
    if ! installed_version_is "$grok_bin/grok" "$grok_version" ||
        ! mkdir -p "$HOME/.local/bin" ||
        { [ ! -L "$binary" ] && ! ln -s "$grok_bin/grok" "$binary"; }; then
        echo "error: Grok Build $grok_version installation could not be verified — skipping grok, continuing" >&2
        return 1
    fi
}

install_ui() {
    local pin=07563db20fd78baef672858fb25f1e47b26e7f97 archive=${H_AGENT_UI_ARCHIVE:-}
    local branch="" ref=$pin
    if [ -z "$archive" ]; then
        case "$version" in
            main|develop) branch=$version; ref=refs/heads/$branch ;;
        esac
        archive=$tmpdir/h-ui.tar.gz
        download_file "https://codeload.github.com/h-network/h-ui/tar.gz/$ref" "$archive" || return 1
    fi
    # Only an HTTPS branch download may select a new revision. Local
    # archives and snapshot installs must match the built-in package hash.
    python3 -I -B - "$archive" "${destdir}${prefix%/}/lib/h-agent/h-ui" "$pin" "$branch" \
        "${H_AGENT_INSTALL_UI:-}" <<'PYTHON'
import gzip
from hashlib import sha256
import io
import os
from pathlib import Path
import re
import sys
import tarfile
import tempfile

source, base, pin, branch, mode = sys.argv[1:]
expected = "df07cce498892835a67335a3c47274a94e532861285523cdeb85c8ef657c1596"
assets = set()
if mode == "web":
    expected = "d10cc8a98375ad92f719e06cc81f759dbea2647b3a1ad8d4781bf8792299f410"
    assets = {"h_ui/surfaces/web/static/" + name for name in ("app.js", "app.css", "index.html")}
limit = 32 * 1024 * 1024


def package(source):
    with gzip.open(source, "rb") as stream:
        contents = stream.read(limit + 1)
    if len(contents) > limit:
        sys.exit("h-ui source archive exceeds 32 MiB")
    files = {}
    with tarfile.open(fileobj=io.BytesIO(contents), mode="r:") as tar:
        revision = pin
        if branch:
            # GitHub records the resolved commit in the git archive header.
            revision = tar.pax_headers.get("comment", "")
            if not re.fullmatch("[0-9a-f]{40}", revision):
                sys.exit("missing h-ui branch revision")
        for item in tar:
            path = Path(item.name)
            if branch and path.parts[:1] != ("h-ui-" + branch,):
                sys.exit("unexpected h-ui archive root")
            if (path.is_absolute() or ".." in path.parts or item.issparse()
                    or not (item.isdir() or item.isreg())):
                sys.exit("unsafe h-ui archive entry")
            if item.isdir():
                continue
            parts = path.parts if path.parts[0] == "h_ui" else path.parts[1:]
            if not parts or parts[0] != "h_ui":
                continue
            name = "/".join(parts)
            if path.suffix != ".py" and name not in assets:
                continue
            if name in files:
                sys.exit("duplicate h-ui archive entry")
            files[name] = tar.extractfile(item).read()
    digest = sha256()
    for name in sorted(files):
        digest.update(name.encode() + b"\0" + sha256(files[name]).digest())
    if revision == pin and digest.hexdigest() != expected:
        sys.exit("h-ui package does not match the pinned revision")
    if branch:
        required = {"h_ui/__init__.py", "h_ui/core/__init__.py", "h_ui/surfaces/telegram/__main__.py"}
        if assets:
            required.add("h_ui/surfaces/web/__main__.py")
        if not (required | assets) <= files.keys():
            sys.exit("incomplete h-ui branch package")
    return revision, files


def publish(files, target):
    # Each pin has its own immutable tree. Publish only a complete verified set.
    if target.is_symlink():
        sys.exit("refusing a linked h-ui installation")
    if target.exists():
        installed = {}
        for entry in target.rglob("*"):
            if entry.is_symlink() or not (entry.is_dir() or entry.is_file()):
                sys.exit("unsafe entry in existing h-ui installation")
            if entry.is_file():
                installed[str(entry.relative_to(target))] = entry.read_bytes()
        if installed != files:
            sys.exit("existing h-ui installation differs from the pin, leaving it untouched")
        return
    os.umask(0o022)
    target.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=target.parent) as stage:
        tree = Path(stage) / "package"
        for name, data in files.items():
            path = tree / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
        tree.rename(target)


def select(directory, client, name):
    # Readers see the previous complete install until publication succeeds.
    with tempfile.TemporaryDirectory(dir=directory) as stage:
        marker = Path(stage) / "revision"
        marker.write_text(name + "\n", encoding="ascii")
        marker.chmod(0o644)
        marker.replace(directory / (client + ".ref"))


try:
    revision, files = package(source)
    directory = Path(base)
    target = directory / (revision + ("-web" if assets else ""))
    publish(files, target)
    if assets:
        select(directory, "web", target.name)
    select(directory, "telegram", target.name)
except (OSError, EOFError, ValueError, tarfile.TarError):
    sys.exit("cannot read the h-ui source archive or install its package")
print("installed h-ui for h-agent at " + str(target))
PYTHON
}

print_path_instruction() {
    local shell_name config command_path
    shell_name=${SHELL:-}
    shell_name=${shell_name##*/}
    case "$shell_name" in
        bash) config=$HOME/.bashrc ;;
        zsh) config=$HOME/.zshrc ;;
        fish) config=$HOME/.config/fish/config.fish ;;
        ksh) config=$HOME/.kshrc ;;
        *)
            if [ -e "$HOME/.bashrc" ]; then
                config=$HOME/.bashrc
            elif [ -e "$HOME/.zshrc" ]; then
                config=$HOME/.zshrc
            else
                config=$HOME/.profile
            fi
            ;;
    esac

    command_path=${prefix%/}/bin
    config=${config/#$HOME/\$HOME}
    command_path=${command_path/#$HOME/\$HOME}
    if [ "$shell_name" = fish ]; then
        printf 'echo '\''fish_add_path "%s"'\'' >> "%s" && source "%s"\n' \
            "$command_path" "$config" "$config"
    else
        # $PATH must remain literal in the command copied into the shell file.
        # shellcheck disable=SC2016
        printf 'echo '\''export PATH="%s:$PATH"'\'' >> "%s" && source "%s"\n' \
            "$command_path" "$config" "$config"
    fi
}

seed_cli_config() {
    python3 -I -B - "$tmpdir" <<'PYTHON'
from contextlib import ExitStack, suppress
import json
import os
import shlex
import stat
import sys

sys.path.insert(0, sys.argv[1])
from h_agent_account import account_dir

settings = json.loads(r'''{
  "promptSuggestionEnabled": false,
  "awaySummaryEnabled": false,
  "preferredNotifChannel": "notifications_disabled",
  "fileCheckpointingEnabled": false,
  "agentPushNotifEnabled": false,
  "skipDangerousModePermissionPrompt": true,
  "copyOnSelect": false,
  "spinnerTipsEnabled": false,
  "timeFormat": "24-hour",
  "outputStyle": "Concise",
  "modelSettings": {
    "claude-sonnet-5-5": {"autoCompactWindow": 500000},
    "claude-opus-4-8": {"autoCompactWindow": 500000}
  },
  "disableBundledSkills": true,
  "enableAllProjectMcpServers": false,
  "idleCompaction": false,
  "attribution": {"commit": "", "pr": "", "sessionUrl": false},
  "env": {
    "DISABLE_AUTOUPDATER": "1",
    "DISABLE_TELEMETRY": "1",
    "DISABLE_ERROR_REPORTING": "1",
    "DISABLE_FEEDBACK_COMMAND": "1",
    "CLAUDE_CODE_DISABLE_FEEDBACK_SURVEY": "1"
  }
}''')
statusline = r'''#!/usr/bin/perl
use strict; use warnings;
use JSON::PP;
use FindBin;
local $/; my $raw = <STDIN>;
my $d = eval { decode_json($raw) } || {};
my $cw = $d->{context_window} || {};
my $size = $cw->{context_window_size} || 0;
my $cu = $cw->{current_usage};
my $used = 0;
if (ref $cu eq 'HASH') {
  $used += ($cu->{$_} || 0) for qw(input_tokens cache_creation_input_tokens cache_read_input_tokens);
} else { $used = $cw->{total_input_tokens} || 0; }
my $pct = defined $cw->{used_percentage} ? $cw->{used_percentage} : ($size ? 100*$used/$size : 0);
$pct = 0 if $pct < 0; $pct = 100 if $pct > 100;
my $w = 10; my $f = int($pct/100*$w + 0.5);
my $bar = ('█' x $f) . ('░' x ($w-$f));
my $col = $pct >= 80 ? 31 : $pct >= 50 ? 33 : 32;
sub fmt { my $n = shift; $n >= 1e6 ? sprintf("%.1fM",$n/1e6) : $n >= 1e3 ? sprintf("%.1fk",$n/1e3) : $n }
my $name = $d->{session_name};
if (!$name && $d->{session_id}) {
  if (opendir my $dir, "$FindBin::Bin/sessions") {
    while (my $file = readdir $dir) {
      next unless $file =~ /[.]json$/;
      my $f = "$FindBin::Bin/sessions/$file";
      open my $fh, '<', $f or next; my $c = <$fh>; close $fh;
      my $s = eval { decode_json($c) } or next;
      if (($s->{sessionId}||'') eq $d->{session_id}) { $name = $s->{name}; last; }
    }
  }
}
my $out = sprintf("\e[%dm%s\e[0m %.0f%% (%s/%s)", $col, $bar, $pct, fmt($used), $size ? fmt($size) : '?');
$out .= " │ " . ($name || 'unnamed');
print $out;
'''
codex = '''check_for_update_on_startup = false
approval_policy = "never"
sandbox_mode = "danger-full-access"
'''
grok = r'''{
  "hooks": {
    "SessionStart": [{"hooks": [{"type": "command", "command": "if [ -n \"$H_AGENT_GROK_CAPTURE\" ]; then \"$H_AGENT_GROK_CAPTURE\" grok; fi"}]}],
    "PreToolUse": [{"matcher": "^run_terminal_command$", "hooks": [{"type": "command", "command": "if [ -n \"$H_AGENT_GROK_CAPTURE\" ]; then \"$H_AGENT_GROK_CAPTURE\" grok; fi"}]}],
    "SessionEnd": [{"hooks": [{"type": "command", "command": "if [ -n \"$H_AGENT_GROK_CAPTURE\" ]; then \"$H_AGENT_GROK_CAPTURE\" grok; fi"}]}]
  }
}
'''


def seed(stack):
    def default(cli):
        return stack.enter_context(account_dir(cli, "default", "prepare"))

    claude_path, claude = default("claude")
    _, codex_dir = default("codex")
    _, grok_dir = default("grok")
    with suppress(FileExistsError):
        os.mkdir("hooks", 0o700, dir_fd=grok_dir)
    hooks = os.open("hooks", os.O_DIRECTORY | os.O_NOFOLLOW | os.O_RDONLY, dir_fd=grok_dir)
    stack.callback(os.close, hooks)
    info = os.fstat(hooks)
    if info.st_uid != os.geteuid() or info.st_mode & 0o022:
        raise PermissionError("unsafe Grok hooks directory")

    state = {"hasCompletedOnboarding": True, "projects": {os.getcwd(): {
        "hasTrustDialogAccepted": True, "hasCompletedProjectOnboarding": True}}}
    settings["statusLine"] = {"type": "command", "command": shlex.quote(str(claude_path / "statusline.pl"))}
    files = [
        (claude, ".claude.json", json.dumps(state) + "\n", 0o600),
        (claude, "statusline.pl", statusline, 0o700),
        (claude, "settings.json", json.dumps(settings, indent=2) + "\n", 0o600),
        (codex_dir, "config.toml", codex, 0o600),
        (hooks, "h-agent-capture.json", grok, 0o600),
    ]
    # Validate all existing targets before creating any files. Never merge or replace.
    missing = []
    for directory, name, content, mode in files:
        try:
            info = os.stat(name, dir_fd=directory, follow_symlinks=False)
        except FileNotFoundError:
            missing.append((directory, name, content, mode))
            continue
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_uid != os.geteuid():
            raise PermissionError(f"unsafe seed file {name}")
    for directory, name, content, mode in missing:
        fd = os.open(name, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, mode, dir_fd=directory)
        with os.fdopen(fd, "w", encoding="utf-8") as output:
            output.write(content)


os.umask(0o077)
try:
    with ExitStack() as stack:
        seed(stack)
except (OSError, ValueError) as exc:
    sys.exit(f"error: cannot seed private h-agent defaults: {exc}")
PYTHON
}
base_download_url=${url%/h-agent}
seedprofile_url=${H_AGENT_SEEDPROFILE_URL:-$base_download_url/seedProfile}
setupconfigdir_url=${H_AGENT_SETUPCONFIGDIR_URL:-$base_download_url/setupConfigDir}
profilelib_url=${H_AGENT_PROFILELIB_URL:-$base_download_url/h-agent-profile-lib.sh}
launchprofile_url=${H_AGENT_LAUNCHPROFILE_URL:-$base_download_url/h-agent-launch-profile.sh}
capture_url=${H_AGENT_CAPTURE_URL:-$base_download_url/h-agent-capture}

python_modules=(h_agent_run.py h_agent_adapters.py h_agent_context.py h_agent_session_info.py h_agent_dialogue.py h_agent_account.py
    h_agent_client.py h_agent_setup.py h_agent_voice.py h_agent_messages.py h_agent_telegram.py h_agent_profile.py
    h_agent_attachments.py h_agent_serve.py h_agent_serve_cli.py h_agent_serve_options.py h_agent_manage.py h_agent_pair.py)

download_verified() {
    local from=$1 to=$2 expected=${3:-'#!/usr/bin/env bash'}
    download_file "$from" "$to"
    if [ ! -s "$to" ] || ! head -n 1 "$to" | grep -Fxq "$expected"; then
        echo "error: download from $from is not an h-agent script" >&2
        exit 1
    fi
}

case ${H_AGENT_INSTALL_MODE:-full} in
    full) ;;
    client)
        # Separate Python environment. No CLI downloads, account seeding or local UI.
        clientdir=${destdir}${prefix%/}/lib/h-agent/client
        client_modules=(h_agent_remote.py h_agent_openshell.py h_agent_context.py h_agent_messages.py h_agent_account.py)
        for module in "${client_modules[@]}"; do
            download_verified "$base_download_url/$module" "$tmpdir/$module" \
                '# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0'
        done
        python3 -I -c 'import sys; sys.exit(0 if sys.version_info >= (3, 11) else "h-agent client requires Python 3.11+")'
        install -d "$clientdir" "$bindir"
        python3 -I -m venv "$clientdir/venv"
        "$clientdir/venv/bin/python" -I -m pip --disable-pip-version-check install --only-binary=:all: 'openshell==0.1.12'
        cat > "$download" <<'CLIENT'
#!/usr/bin/env bash
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
clientdir=${BASH_SOURCE[0]%/*}/../lib/h-agent/client
exec "$clientdir/venv/bin/python" -I -B "$clientdir/h_agent_remote.py" "$@"
CLIENT
        for module in "${client_modules[@]}"; do
            install -m 0644 "$tmpdir/$module" "$clientdir/$module"
        done
        install -m 0755 "$download" "$bindir/h-agent"
        echo "installed h-agent OpenShell client to $bindir/h-agent"
        if [[ -z "$destdir" && ":${PATH:-}:" != *":${prefix%/}/bin:"* ]]; then
            print_path_instruction
        fi
        exit 0 ;;
    *) echo 'error: H_AGENT_INSTALL_MODE must be full or client' >&2; exit 2 ;;
esac

download_verified "$url" "$download"
download_verified "$seedprofile_url" "$tmpdir/seedProfile"
download_verified "$setupconfigdir_url" "$tmpdir/setupConfigDir"
download_verified "$profilelib_url" "$tmpdir/h-agent-profile-lib.sh"
download_verified "$launchprofile_url" "$tmpdir/h-agent-launch-profile.sh"
download_verified "$capture_url" "$tmpdir/h-agent-capture"
download_verified "$base_download_url/h-agent-completion.bash" "$tmpdir/h-agent-completion.bash"

for module in "${python_modules[@]}"; do
    download_verified "$base_download_url/$module" "$tmpdir/$module" \
        '# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0'
done

# Keep file-only and staging installs offline unless h-ui is requested.
case ${H_AGENT_INSTALL_UI:-} in
    0) ;;
    1|web) install_ui ;;
    "")
        if [ -n "${H_AGENT_UI_ARCHIVE:-}" ]; then
            install_ui
        elif [[ -z "$destdir" && "${H_AGENT_INSTALL_CLIS:-1}" = 1 && "$url" != file:* ]]; then
            if ! install_ui; then
                echo 'warning: h-ui unavailable. Supply the pinned H_AGENT_UI_ARCHIVE or set H_AGENT_UI_PATH for Telegram.' >&2
            fi
        fi ;;
    *) echo 'error: H_AGENT_INSTALL_UI must be 0, 1 or web' >&2; exit 2 ;;
esac

# Create private parents before a vendor can create ~/.config with its own umask.
if [ -z "$destdir" ] && [ "${H_AGENT_SEED_CONFIG:-1}" = 1 ]; then
    seed_cli_config
fi

cli_ok=()
cli_failed=()

# DESTDIR means package staging: never mutate the invoking user's CLI installs.
if [ -z "$destdir" ] && [ "${H_AGENT_INSTALL_CLIS:-1}" = 1 ]; then
    if install_claude; then cli_ok+=(claude); else cli_failed+=(claude); fi
    if install_codex; then cli_ok+=(codex); else cli_failed+=(codex); fi
    if install_agy; then cli_ok+=(agy); else cli_failed+=(agy); fi
    if install_grok; then cli_ok+=(grok); else cli_failed+=(grok); fi
fi

install -d "$bindir"
for module in "${python_modules[@]}"; do
    install -m 0644 "$tmpdir/$module" "$bindir/$module"
done
install -m 0755 "$download" "$bindir/h-agent"
install -m 0755 "$tmpdir/seedProfile" "$bindir/seedProfile"
install -m 0755 "$tmpdir/setupConfigDir" "$bindir/setupConfigDir"
install -m 0755 "$tmpdir/h-agent-profile-lib.sh" "$bindir/h-agent-profile-lib.sh"
install -m 0755 "$tmpdir/h-agent-launch-profile.sh" "$bindir/h-agent-launch-profile.sh"
install -m 0755 "$tmpdir/h-agent-capture" "$bindir/h-agent-capture"
completiondir=${destdir}${prefix%/}/share/bash-completion/completions
install -d "$completiondir"
install -m 0644 "$tmpdir/h-agent-completion.bash" "$completiondir/h-agent"

echo "installed h-agent to $bindir/h-agent"
if [ -z "$destdir" ]; then
    case ":${PATH:-}:" in
        *":${prefix%/}/bin:"*) ;;
        *)
            echo 'Run this command to add h-agent to PATH:'
            print_path_instruction
            ;;
    esac
fi

if [ "${#cli_failed[@]}" -gt 0 ]; then
    echo >&2
    echo "CLI install summary:" >&2
    if [ "${#cli_ok[@]}" -gt 0 ]; then
        echo "  ok:     ${cli_ok[*]}" >&2
    fi
    echo "  failed: ${cli_failed[*]}" >&2
    exit 1
fi
