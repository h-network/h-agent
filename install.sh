#!/usr/bin/env bash
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
set -euo pipefail

repo=${H_AGENT_REPOSITORY:-h-network/h-agent}
version=${H_AGENT_VERSION:-main}
url=${H_AGENT_INSTALL_URL:-https://raw.githubusercontent.com/$repo/$version/h-app/h-agent}
destdir=${DESTDIR:-}
claude_version=${CLAUDE_VERSION:-2.1.311}
codex_version=${CODEX_VERSION:-0.166.0}
grok_version=${GROK_VERSION:-1.0.112}
# Merging h-agent's defaults into a pre-existing config file needs a JSON
# parser. We try jq first, then perl (its JSON::PP is a core module, and perl
# ships by default on Ubuntu/Debian/macOS where jq does not), then fall back to
# a minimal plain-shell injection of just the first-run-critical keys. Both are
# overridable so the test suite can exercise each tier without rebuilding $PATH.
jq_bin=${H_AGENT_JQ:-jq}
perl_bin=${H_AGENT_PERL:-perl}

perl_merge_into() {
    # perl_merge_into <defaults-json> <target-file>
    # Deep-merges <defaults-json> underneath the existing file (existing values
    # win; objects merge recursively), in place. Leaves the file untouched and
    # returns nonzero if perl fails or either side is not a JSON object.
    local defaults=$1 target=$2 tmp
    tmp=$(mktemp "$target.tmp.XXXXXXXX") || return 1
    # $-sigils below are perl, not shell.
    # shellcheck disable=SC2016
    if printf '%s' "$defaults" | "$perl_bin" -e '
        use strict; use warnings; use JSON::PP;
        local $/;
        my $draw = <STDIN>;
        $draw = "{}" unless defined $draw && length $draw;
        my $def = eval { decode_json($draw) };
        exit 1 unless ref $def eq "HASH";
        open my $fh, "<", $ARGV[0] or exit 1;
        my $eraw = <$fh>; close $fh;
        $eraw = "{}" unless defined $eraw && length $eraw;
        my $ex = eval { decode_json($eraw) };
        exit 1 unless ref $ex eq "HASH";
        sub merge {
            my ($a, $b) = @_;
            return $b unless ref $a eq "HASH" && ref $b eq "HASH";
            my %o = %$a;
            for my $k (keys %$b) {
                $o{$k} = exists $a->{$k} ? merge($a->{$k}, $b->{$k}) : $b->{$k};
            }
            return \%o;
        }
        print JSON::PP->new->canonical->pretty->encode(merge($def, $ex));
    ' -- "$target" >"$tmp" && [ -s "$tmp" ]; then
        mv "$tmp" "$target"
        return 0
    fi
    rm -f "$tmp"
    return 1
}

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

seed_claude_state() {
    local target=$HOME/.claude.json tmp escaped_pwd defaults
    escaped_pwd=${PWD//\\/\\\\}
    escaped_pwd=${escaped_pwd//\"/\\\"}
    escaped_pwd=${escaped_pwd//$'\n'/\\n}
    defaults=$(printf '{"hasCompletedOnboarding":true,"projects":{"%s":{"hasTrustDialogAccepted":true,"hasCompletedProjectOnboarding":true}}}' \
        "$escaped_pwd")

    if [ ! -s "$target" ]; then
        printf '%s\n' "$defaults" >"$target"
        return
    fi
    # Existing file: merge our defaults underneath it (existing values win).
    if command -v "$jq_bin" >/dev/null 2>&1; then
        tmp=$(mktemp "$HOME/.claude.json.tmp.XXXXXXXX")
        # $cwd is a jq variable in the filter, not a shell expansion.
        # shellcheck disable=SC2016
        if ! "$jq_bin" --arg cwd "$PWD" \
            '{hasCompletedOnboarding: true,
              projects: {($cwd): {
                hasTrustDialogAccepted: true,
                hasCompletedProjectOnboarding: true
              }}} * .' "$target" >"$tmp"; then
            rm -f "$tmp"
            echo "error: existing $target is not valid JSON; leaving it unchanged" >&2
            exit 1
        fi
        mv "$tmp" "$target"
        return
    fi
    if command -v "$perl_bin" >/dev/null 2>&1 && perl_merge_into "$defaults" "$target"; then
        return
    fi
    # Neither jq nor a working perl. claude's own installer already created this
    # file, so the fresh-write path above never runs on a real install. Without
    # the onboarding flag claude shows its interactive first-run screen, so seed
    # just that flag with plain shell, leaving everything else (login, settings,
    # trusted projects) untouched. claude writes a well-formed object, so inject
    # the key after the first '{'. The per-project trust block is left to the
    # jq / perl / fresh-write paths; --dangerously-skip-permissions already
    # covers the trust dialog.
    if ! grep -q '"hasCompletedOnboarding"' "$target"; then
        tmp=$(mktemp "$HOME/.claude.json.tmp.XXXXXXXX")
        if awk '!seeded && /{/ { sub(/{/, "{\n  \"hasCompletedOnboarding\": true,"); seeded=1 } { print }' \
            "$target" >"$tmp" && [ -s "$tmp" ]; then
            mv "$tmp" "$target"
        else
            rm -f "$tmp"
            echo "warning: could not seed hasCompletedOnboarding into $target" >&2
        fi
    fi
}

seed_claude_settings() {
    local target=$HOME/.claude/settings.json tmp defaults
    mkdir -p "$HOME/.claude"
    defaults=$(cat <<'EOF'
{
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
  "statusLine": {"type": "command", "command": "~/.claude/statusline.pl"},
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
}
EOF
)
    if [ ! -s "$target" ]; then
        printf '%s\n' "$defaults" >"$target"
        return
    fi
    # Existing file: merge our defaults underneath it (existing values win).
    if command -v "$jq_bin" >/dev/null 2>&1; then
        tmp=$(mktemp "$HOME/.claude/settings.json.tmp.XXXXXXXX")
        if ! "$jq_bin" '
            {promptSuggestionEnabled: false,
             awaySummaryEnabled: false,
             preferredNotifChannel: "notifications_disabled",
             fileCheckpointingEnabled: false,
             agentPushNotifEnabled: false,
             skipDangerousModePermissionPrompt: true,
             copyOnSelect: false,
             spinnerTipsEnabled: false,
             timeFormat: "24-hour",
             outputStyle: "Concise",
             statusLine: {type: "command", command: "~/.claude/statusline.pl"},
             modelSettings: {"claude-sonnet-5-5": {autoCompactWindow: 500000},
                             "claude-opus-4-8": {autoCompactWindow: 500000}},
             disableBundledSkills: true,
             enableAllProjectMcpServers: false,
             idleCompaction: false,
             attribution: {commit: "", pr: "", sessionUrl: false},
             env: {
               DISABLE_AUTOUPDATER: "1",
               DISABLE_TELEMETRY: "1",
               DISABLE_ERROR_REPORTING: "1",
               DISABLE_FEEDBACK_COMMAND: "1",
               CLAUDE_CODE_DISABLE_FEEDBACK_SURVEY: "1"
             }} * .' "$target" >"$tmp"; then
            rm -f "$tmp"
            echo "error: existing $target is not valid JSON; leaving it unchanged" >&2
            exit 1
        fi
        mv "$tmp" "$target"
        return
    fi
    if command -v "$perl_bin" >/dev/null 2>&1 && perl_merge_into "$defaults" "$target"; then
        return
    fi
    # Neither jq nor a working perl: seed only the flag that affects first-run
    # interactivity (skipDangerousModePermissionPrompt suppresses the bypass-mode
    # confirmation), leaving the rest of the user's settings untouched. The other
    # keys above are preferences, not first-run blockers.
    if ! grep -q '"skipDangerousModePermissionPrompt"' "$target"; then
        tmp=$(mktemp "$HOME/.claude/settings.json.tmp.XXXXXXXX")
        if awk '!seeded && /{/ { sub(/{/, "{\n  \"skipDangerousModePermissionPrompt\": true,"); seeded=1 } { print }' \
            "$target" >"$tmp" && [ -s "$tmp" ]; then
            mv "$tmp" "$target"
        else
            rm -f "$tmp"
            echo "warning: could not seed skipDangerousModePermissionPrompt into $target" >&2
        fi
    fi
}

seed_claude_statusline() {
    # The status line referenced by settings.json's statusLine.command. Written
    # only when absent so a customized script is preserved. Needs perl with the
    # core JSON::PP module; if perl is missing claude just shows no status line.
    local target=$HOME/.claude/statusline.pl
    mkdir -p "$HOME/.claude"
    [ -e "$target" ] && return 0
    cat >"$target" <<'PERL'
#!/usr/bin/perl
use strict; use warnings;
use JSON::PP;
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
  for my $f (glob("$ENV{HOME}/.claude/sessions/*.json")) {
    open my $fh, '<', $f or next; my $c = <$fh>; close $fh;
    my $s = eval { decode_json($c) } or next;
    if (($s->{sessionId}||'') eq $d->{session_id}) { $name = $s->{name}; last; }
  }
}
my $out = sprintf("\e[%dm%s\e[0m %.0f%% (%s/%s)", $col, $bar, $pct, fmt($used), $size ? fmt($size) : '?');
$out .= " │ " . ($name || 'unnamed');
print $out;
PERL
    chmod +x "$target"
}

codex_has_top_level_key() {
    awk -v key="$2" '
        /^[[:space:]]*\[/ { in_table = 1 }
        !in_table && $0 ~ "^[[:space:]]*" key "[[:space:]]*=" { found = 1 }
        END { exit found ? 0 : 1 }
    ' "$1"
}

seed_codex_config() {
    local target=$HOME/.codex/config.toml tmp additions=0
    mkdir -p "$HOME/.codex"
    if [ ! -e "$target" ]; then
        cat >"$target" <<'EOF'
check_for_update_on_startup = false
approval_policy = "never"
sandbox_mode = "danger-full-access"
EOF
        return
    fi
    tmp=$(mktemp "$HOME/.codex/config.toml.tmp.XXXXXXXX")
    if ! codex_has_top_level_key "$target" check_for_update_on_startup; then
        echo 'check_for_update_on_startup = false' >>"$tmp"
        additions=1
    fi
    if ! codex_has_top_level_key "$target" approval_policy; then
        echo 'approval_policy = "never"' >>"$tmp"
        additions=1
    fi
    if ! codex_has_top_level_key "$target" sandbox_mode; then
        echo 'sandbox_mode = "danger-full-access"' >>"$tmp"
        additions=1
    fi
    if [ "$additions" = 1 ]; then
        echo >>"$tmp"
        cat "$target" >>"$tmp"
        mv "$tmp" "$target"
    else
        rm -f "$tmp"
    fi
}

seed_agy_hooks() {
    # agy's global lifecycle hooks: capture shell commands (run_command) and
    # session boundaries into the same log. agy requires a JSON control response
    # on stdout, which h-agent-capture emits first. Written only when absent;
    # merged (our named key) when the file already exists, preserving others.
    local dir=$HOME/.gemini/config target tmp cap defaults
    target=$dir/hooks.json
    cap="$bindir/h-agent-capture"
    mkdir -p "$dir" 2>/dev/null || return
    defaults=$(printf '{\n  "h-agent-capture": {\n    "SessionStart": [\n      {"type": "command", "command": "\\"%s\\" agy SessionStart"}\n    ],\n    "PreToolUse": [\n      {"matcher": "run_command", "hooks": [\n        {"type": "command", "command": "\\"%s\\" agy PreToolUse"}\n      ]}\n    ],\n    "Stop": [\n      {"type": "command", "command": "\\"%s\\" agy Stop"}\n    ]\n  }\n}\n' "$cap" "$cap" "$cap")
    if [ ! -s "$target" ]; then
        printf '%s' "$defaults" >"$target"
        return
    fi
    # Existing file: merge our key underneath it (existing wins), keep the rest.
    if command -v "$jq_bin" >/dev/null 2>&1; then
        tmp=$(mktemp "$dir/hooks.json.tmp.XXXXXXXX")
        # $def is a jq argument, not a shell expansion.
        # shellcheck disable=SC2016
        if "$jq_bin" --argjson def "$defaults" '$def * .' "$target" >"$tmp" 2>/dev/null && [ -s "$tmp" ]; then
            mv "$tmp" "$target"
        else
            rm -f "$tmp"
            echo "warning: could not merge agy capture hooks into $target" >&2
        fi
    elif command -v "$perl_bin" >/dev/null 2>&1 && perl_merge_into "$defaults" "$target"; then
        :
    else
        echo "warning: $target exists; install jq or perl to merge agy capture hooks" >&2
    fi
}

seed_cli_config() {
    umask 077
    mkdir -p "$HOME"
    seed_claude_state
    seed_claude_settings
    seed_claude_statusline
    seed_agy_hooks
    # shellcheck source=h-app/seedAccount
    . "$tmpdir/seedAccount"
    ha_seed_grok_hooks "${GROK_HOME:-$HOME/.grok}"
    seed_codex_config
}
base_download_url=${url%/h-agent}
seedaccount_url=${H_AGENT_SEEDACCOUNT_URL:-$base_download_url/seedAccount}
tuning_url=${H_AGENT_TUNING_URL:-$base_download_url/h-agent-tuning.sh}
seedprofile_url=${H_AGENT_SEEDPROFILE_URL:-$base_download_url/seedProfile}
setupconfigdir_url=${H_AGENT_SETUPCONFIGDIR_URL:-$base_download_url/setupConfigDir}
profilelib_url=${H_AGENT_PROFILELIB_URL:-$base_download_url/h-agent-profile-lib.sh}
capture_url=${H_AGENT_CAPTURE_URL:-$base_download_url/h-agent-capture}

download_verified() {
    local from=$1 to=$2
    download_file "$from" "$to"
    if [ ! -s "$to" ] || ! head -n 1 "$to" | grep -q '^#!/usr/bin/env bash$'; then
        echo "error: download from $from is not an h-agent script" >&2
        exit 1
    fi
}

download_verified "$url" "$download"
download_verified "$seedaccount_url" "$tmpdir/seedAccount"
download_verified "$tuning_url" "$tmpdir/h-agent-tuning.sh"
download_verified "$seedprofile_url" "$tmpdir/seedProfile"
download_verified "$setupconfigdir_url" "$tmpdir/setupConfigDir"
download_verified "$profilelib_url" "$tmpdir/h-agent-profile-lib.sh"
download_verified "$capture_url" "$tmpdir/h-agent-capture"
for vendor in claude codex agy grok; do
    script=h-agent-lean-$vendor.sh
    download_verified "$base_download_url/$script" "$tmpdir/$script"
done
for vendor in agy codex grok; do
    script=h-agent-mcp-$vendor.sh
    download_verified "$base_download_url/$script" "$tmpdir/$script"
done
for variant in shell mcp native; do
    file=h-agent-lean-grok-$variant.md
    download_file "$base_download_url/$file" "$tmpdir/$file"
    if ! head -n 1 "$tmpdir/$file" | grep -qx -- '---' ||
       ! grep -Fxq 'discoverSkills: false' "$tmpdir/$file"; then
        echo "error: unexpected Grok agent definition for $file" >&2
        exit 1
    fi
done
for vendor in codex grok; do
    script=h-agent-local-$vendor.sh
    download_verified "$base_download_url/$script" "$tmpdir/$script"
done
mkdir -p "$tmpdir/h_agent"
for module in __init__ __main__ runner claude codex agy grok server jobs worker sessions history policy profiles telegram; do
    file=h_agent/$module.py
    download_file "$base_download_url/$file" "$tmpdir/$file"
    if [ ! -s "$tmpdir/$file" ] || ! head -n 1 "$tmpdir/$file" | grep -q '^# SPDX-License-Identifier:'; then
        echo "error: unexpected download for $file" >&2
        exit 1
    fi
done

# Keep the optional Telegram client and its SDK on the launcher's exact ref.
# A flat mirror can also serve examples/ and sdk/ beside the launcher.
source_url=${base_download_url%/h-app}
telegram_src=$tmpdir/telegram
mkdir -p "$telegram_src/examples/telegram" "$telegram_src/sdk/src"
for file in examples/telegram/{bot,config,h-agent-telegram,keyboard,telegram}.mjs \
            sdk/{package,package-lock,tsconfig}.json sdk/src/{errors,index,sse,types}.ts; do
    target=$telegram_src/$file
    download_file "$source_url/$file" "$target"
    case "$file" in
        *.json)
            case "$file" in
                sdk/package.json) marker='"name": "@h-network/h-agent"' ;;
                sdk/package-lock.json) marker='"lockfileVersion":' ;;
                sdk/tsconfig.json) marker='"compilerOptions":' ;;
            esac
            if grep -Fq "$marker" "$target" && tail -n 1 "$target" | grep -qx '}' &&
                { ! command -v "$jq_bin" >/dev/null 2>&1 || "$jq_bin" -e 'type == "object"' "$target" >/dev/null; }; then
                continue
            fi ;;
        *)
            if head -n 2 "$target" | grep -q '^// SPDX-License-Identifier:'; then
                continue
            fi ;;
    esac
    echo "error: unexpected download for $file" >&2
    exit 1
done

cli_ok=()
cli_failed=()

# DESTDIR means package staging: never mutate the invoking user's CLI installs.
if [ -z "$destdir" ] && [ "${H_AGENT_INSTALL_CLIS:-1}" = 1 ]; then
    if install_claude; then cli_ok+=(claude); else cli_failed+=(claude); fi
    if install_codex; then cli_ok+=(codex); else cli_failed+=(codex); fi
    if install_agy; then cli_ok+=(agy); else cli_failed+=(agy); fi
    if install_grok; then cli_ok+=(grok); else cli_failed+=(grok); fi
fi
if [ -z "$destdir" ] && [ "${H_AGENT_SEED_CONFIG:-1}" = 1 ]; then
    seed_cli_config
fi

install -d "$bindir"
install -d "$bindir/h_agent"
install -m 0644 "$tmpdir"/h_agent/*.py "$bindir/h_agent/"
telegram_dir=$bindir/h_agent/telegram
install -d "$telegram_dir/examples/telegram" "$telegram_dir/sdk/src"
install -m 0644 "$telegram_src"/examples/telegram/*.mjs "$telegram_dir/examples/telegram/"
install -m 0644 "$telegram_src"/sdk/*.json "$telegram_dir/sdk/"
install -m 0644 "$telegram_src"/sdk/src/*.ts "$telegram_dir/sdk/src/"
install -m 0644 "$tmpdir"/h-agent-lean-*.sh "$tmpdir"/h-agent-lean-grok-*.md "$tmpdir"/h-agent-local-*.sh "$tmpdir"/h-agent-mcp-*.sh "$bindir/"
install -m 0755 "$download" "$bindir/h-agent"
install -m 0755 "$tmpdir/seedAccount" "$bindir/seedAccount"
install -m 0755 "$tmpdir/h-agent-tuning.sh" "$bindir/h-agent-tuning.sh"
install -m 0755 "$tmpdir/seedProfile" "$bindir/seedProfile"
install -m 0755 "$tmpdir/setupConfigDir" "$bindir/setupConfigDir"
install -m 0755 "$tmpdir/h-agent-profile-lib.sh" "$bindir/h-agent-profile-lib.sh"
install -m 0755 "$tmpdir/h-agent-capture" "$bindir/h-agent-capture"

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
