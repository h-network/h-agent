#!/usr/bin/env bash
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
# Source in Bash. Never run the launcher, a vendor or a command from a profile.

# Compare literally. In particular, never pass user-controlled names to compgen -W.
_h_agent_offer() {
    local item
    for item in "$@"; do
        [[ $item == "$cur"* ]] || continue
        if [[ $item == --?* && $item != --env && $used == *" ${item%%=*} "* ]]; then
            continue
        fi
        COMPREPLY+=("$insert${item#"$trim"}")
    done
}

# Read names only, without opening credentials, configs or transcripts.
_h_agent_names() {
    local dir=$1 suffix=$2 prefix=${3-} entry name
    [[ -d $dir && ! -L $dir ]] || return 0
    while IFS= read -r entry; do
        [[ $entry == "$dir/"*"$suffix" && ! -L $entry ]] || continue
        name=${entry##*/}
        name=${name%"$suffix"}
        [[ $name =~ ^[a-zA-Z0-9_][a-zA-Z0-9_.-]*$ && $name != *..* ]] || continue
        if [[ -z $suffix ]]; then
            [[ -d $entry && $name != default && ${#name} -le 255 ]] || continue
        else
            [[ -f $entry && ${#name} -le 200 ]] || continue
            [[ $dir != "$config/clients/telegram" || ${#name} -le 128 ]] || continue
        fi
        _h_agent_offer "$prefix$name"
    done < <(compgen -f -- "$dir/")
}

_h_agent_accounts() {
    _h_agent_offer default
    case $1 in
        claude|codex|grok) _h_agent_names "$config/accounts/$1" '' ;;
    esac
}

_h_agent_paths() {
    compopt -o filenames 2>/dev/null || :
    mapfile -t COMPREPLY < <(compgen "$1" -- "$cur")
}

_h_agent_complete() {
    local config=${XDG_CONFIG_HOME:-$HOME/.config}/h-agent sessions=$HOME/.h-agent/sessions
    local cur insert='' trim='' cli=${AGENT_CLI:-claude} word i last group client='' used=''
    local -a words=(h-agent) providers=(claude codex grok agy)
    COMPREPLY=()

    # Readline normally splits '=' and ':' into words. The replacement covers
    # only the suffix after the last break, even in --client=telegram:NAME.
    for ((i=1; i<=COMP_CWORD; i++)); do
        word=${COMP_WORDS[i]-}
        case $word in
            =) (( i == COMP_CWORD )) || continue; word='' ;;
            --*=*)
                words+=("${word%%=*}")
                if (( i == COMP_CWORD )); then insert="${word%%=*}="; fi
                word=${word#*=} ;;
            :)
                last=$((${#words[@]}-1))
                word="${words[last]}:"
                unset 'words[last]'
                if (( i < COMP_CWORD )); then
                    i=$((i+1))
                    word+=${COMP_WORDS[i]}
                fi
                if (( i == COMP_CWORD )); then trim="${word%:*}:"; fi ;;
        esac
        words+=("$word")
    done
    last=$((${#words[@]}-1))
    cur=${words[last]}
    unset 'words[last]'
    set -- "${words[@]:1}"

    if [[ $cur == '$'* ]]; then
        while IFS= read -r word; do
            [[ $word =~ ^[a-zA-Z_][a-zA-Z0-9_]*$ ]] && _h_agent_offer "\$$word"
        done < <(compgen -v -- "${cur:1}")
        return 0
    fi
    if [[ ${1-} == --profile ]]; then
        if (( $# == 1 )); then _h_agent_names "$config/profiles" .json; return 0; fi
        shift 2
        if (( $# == 0 )); then
            _h_agent_offer "${providers[@]}" run fork serve probeProvider
            return 0
        fi
    fi

    local cmd=${1-} sub=${2-} prev=${!#}
    used=" $* "
    case $cmd in
        '') _h_agent_offer "${providers[@]}" run fork serve setup pair account session dataset \
                profile probeProvider mcp --profile --log --help ;;
        --log|log)
            if (( $# == 1 )); then
                _h_agent_offer "${providers[@]}" --help
                if [[ ${AGENT_NAME-} =~ ^[a-zA-Z0-9_][a-zA-Z0-9_.-]*$ ]]; then _h_agent_offer "$AGENT_NAME"; fi
            fi ;;
        claude|codex|grok|agy)
            if (( $# == 1 )); then _h_agent_offer --help --version --model mcp; fi ;;
        fork) if (( $# == 1 )); then _h_agent_offer claude codex grok; fi ;;
        setup)
            case $sub in
                '') _h_agent_offer "${providers[@]}" telegram voice serve --help ;;
                voice) if (( $# == 2 )); then _h_agent_offer edge; fi ;;
                telegram) if (( $# == 2 )); then _h_agent_names "$config/clients/telegram" .json; fi ;;
                serve) _h_agent_offer --rotate; _h_agent_names "$config/serve" .token ;;
            esac ;;
        account)
            case "$#:$sub" in
                1:) _h_agent_offer prepare login status list --help ;;
                2:prepare|2:login|2:status|2:list) _h_agent_offer "${providers[@]}" ;;
                3:login|3:status|3:prepare) _h_agent_accounts "$3" ;;
            esac ;;
        profile)
            case "$#:$sub" in
                1:) _h_agent_offer list check --help ;;
                2:check) _h_agent_names "$config/profiles" .json; _h_agent_offer --json ;;
                2:list|3:check) _h_agent_offer --json ;;
            esac ;;
        dataset)
            if (( $# == 1 )); then _h_agent_offer init enroll review build verify withdraw audit --help; fi ;;
        session)
            case $sub in
                '') _h_agent_offer list forget fork info export --help ;;
                list) if (( $# == 2 )); then _h_agent_offer --json; fi ;;
                fork)
                    if (( $# == 2 )); then
                        _h_agent_names "$sessions" .jsonl
                    elif (( $# == 4 )) && [[ $used != *' -- '* && $used != *' --turn '* && $used != *' --run-id '* ]]; then
                        _h_agent_offer --turn --run-id
                    fi ;;
                forget) if (( $# == 2 )) || [[ $prev == -- ]]; then _h_agent_names "$sessions" .jsonl; fi ;;
                info|export)
                    if (( $# == 2 )); then _h_agent_offer "${providers[@]}"; return 0; fi
                    case $prev in
                        --account) _h_agent_accounts "$3" ;;
                        --cwd) _h_agent_paths -d ;;
                        --pid|--session-id) ;;
                        *) _h_agent_offer --account --cwd --json
                           if [[ $sub == info ]]; then _h_agent_offer --session-id --pid; fi ;;
                    esac ;;
            esac ;;
        run)
            case $sub in
                '') _h_agent_offer "${providers[@]}" --help ;;
                claude|codex|grok|agy) cli=$sub ;;
            esac
            [[ $used != *' -- '* ]] || return 0
            case $prev in
                --account) _h_agent_accounts "$cli" ;;
                --input-format)
                    _h_agent_offer text
                    if [[ $used != *' --session '* ]]; then _h_agent_offer json; fi ;;
                --session) _h_agent_names "$sessions" .jsonl ;;
                --effort)
                    _h_agent_offer low medium high
                    case $cli in
                        claude) _h_agent_offer xhigh max ;;
                        codex) _h_agent_offer minimal xhigh ;;
                    esac ;;
                --history-turns|--history-age|--history-bytes|--model|-m) ;;
                *) _h_agent_offer --input-format --history-turns --history-age --history-bytes --account --effort --model
                   if [[ $used != *' --input-format json '* ]]; then _h_agent_offer --session; fi
                   if [[ $used != *' --stream '* && $used != *' --json '* ]]; then _h_agent_offer --stream --json; fi ;;
            esac ;;
        serve)
            case $sub in --requests|--deny|--consent) return 0 ;; esac
            local have_session=0
            for ((i=2; i<=$#; i++)); do
                case ${!i} in
                    --client) i=$((i+1)); client=${!i-} ;;
                    --port|--bind|--web-bind|--tls-cert|--tls-key|--manage) i=$((i+1)) ;;
                    --voice) i=$((i+1)); if [[ ${!i-} != edge ]]; then i=$((i-1)); fi ;;
                    -*) ;;
                    *) have_session=1 ;;
                esac
            done
            case $prev in
                --client) _h_agent_offer web telegram; _h_agent_names "$config/clients/telegram" .json telegram: ;;
                --manage)
                    local selected=${cur%"${cur##*,}"}
                    for group in read log accounts probe mcp host; do
                        [[ ,$selected == *",$group,"* ]] || _h_agent_offer "$selected$group"
                    done ;;
                --port) _h_agent_offer 0 8765 ;;
                --bind) _h_agent_offer 127.0.0.1 0.0.0.0 ;;
                --web-bind) _h_agent_offer 127.0.0.1:8787 ;;
                --tls-cert|--tls-key) _h_agent_paths -f ;;
                *)
                    if [[ $prev == --voice ]]; then
                        _h_agent_offer edge
                        if [[ -n $insert || ${COMP_WORDS[COMP_CWORD]} == = ]]; then return 0; fi
                    fi
                    if (( $# == 1 )); then _h_agent_offer --requests --consent --deny --help; fi
                    _h_agent_offer --bind --port --tls-cert --tls-key --manage
                    case $client in
                        '') _h_agent_offer --client ;;
                        web|webui) _h_agent_offer --web-bind ;;
                        telegram|telegram:*) _h_agent_offer --voice --voice=edge ;;
                    esac
                    if (( ! have_session )); then
                        _h_agent_names "$sessions" .jsonl
                        _h_agent_names "$config/serve" .token
                    fi ;;
            esac ;;
        pair)
            if (( $# == 1 )); then _h_agent_names "$config/serve" .token; _h_agent_offer --help; fi
            if (( $# <= 2 )) && [[ $sub != -* ]]; then _h_agent_offer --url --devices --revoke; fi ;;
        probeProvider|probe-provider)
            case $prev in
                --cli) _h_agent_offer claude codex grok ;;
                --save-profile) _h_agent_names "$config/profiles" .json ;;
                *) _h_agent_offer --cli --save-profile --help ;;
            esac ;;
        mcp)
            if (( $# == 1 )); then _h_agent_offer list add remove --help; fi
            if [[ $sub == add && $# -ge 3 ]]; then
                if [[ $used == *' -- '* ]]; then
                    if [[ $prev == -- ]]; then
                        while IFS= read -r word; do
                            [[ $word =~ ^[a-zA-Z0-9_][a-zA-Z0-9_.+-]*$ ]] || continue
                            type -P -- "$word" >/dev/null && _h_agent_offer "$word"
                        done < <(compgen -c -- "$cur")
                    fi
                    return 0
                fi
                case $prev in
                    --token-file) _h_agent_paths -f ;;
                    --token-env)
                        while IFS= read -r word; do
                            [[ $word =~ ^[a-zA-Z_][a-zA-Z0-9_]*$ ]] && _h_agent_offer "$word"
                        done < <(compgen -e -- "$cur") ;;
                    --url|--env) ;;
                    *) if [[ $used == *' --token-file '* || $used == *' --token-env '* ]]; then return 0
                       elif [[ $used == *' --url '* ]]; then _h_agent_offer --token-file --token-env
                       else _h_agent_offer --url --env --; fi ;;
                esac
            fi ;;
    esac
    return 0
}
complete -F _h_agent_complete h-agent
