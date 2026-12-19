# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Telegram controls rendered from the service's capabilities and per-chat state."""

import re
import secrets


CLIS = {"claude": "🤖 Claude", "codex": "⚙️ Codex", "agy": "💫 Agy", "grok": "🚀 Grok"}
_LABELS = {
    "memory": "🧠 Memory", "sessions": "📂 Sessions", "settings": "⚙️ Settings", "help": "❓ Help",
    "model": "🎛 Model", "effort": "⚡ Effort", "recall": "🧠 Recall", "activity": "🛠 Activity",
    "voice": "🔊 Voice", "usage": "📊 Usage", "status": "📍 Status", "new": "✨ New chat",
}
_ROWS = (("model", "effort"), ("memory", "usage"), ("sessions", "new"), ("activity", "settings", "help"))
_PAGE_SIZE = 7


def nonce():
    return secrets.token_urlsafe(9)


def options(info, field):
    if field == "profile":
        return [profile["name"] for profile in info.get("profiles", [])]
    if field == "effort":
        return [effort for effort in info["efforts"] if effort]
    model = info["model"]
    if model.get("fixed"):
        return []
    choices = model.get("allowed")
    if choices is None:
        choices = [item["model"] for item in model["preferences"]]
    return list(dict.fromkeys(choices))


def settings(info, chat):
    default = info["turns"]["default"]
    for profile in info.get("profiles", []):
        if profile["name"] == chat.get("profile"):
            default = profile["history"]["turns"]
    turns = chat.get("history_turns")
    if turns is None:
        turns = default
    return {
        "model": info["model"].get("fixed") or chat.get("model") or "Default",
        "effort": chat.get("effort") or "Default",
        "memory": "Off" if not turns else f"{turns} turn" + ("s" if turns != 1 else ""),
        "activity": "On" if chat.get("activity", True) else "Off",
    }


def keyboard(providers, chat, voice=False):
    values = settings(providers[chat["provider"]], chat)
    rows = _ROWS
    if voice:
        values["voice"] = "On" if chat.get("voice", True) else "Off"
        rows = _ROWS[:-1] + (("activity", "voice"), ("settings", "help"))
    cli_row = [{"text": CLIS[name] + (" ●" if name == chat["provider"] else "")}
               for name in providers]

    def label(key):
        value = values.get(key, "")
        if len(value) > 22:
            value = value[:21] + "…"
        return _LABELS[key] + (" · " + value if value else "")

    return {
        "resize_keyboard": True, "is_persistent": True,
        "keyboard": [cli_row] + [[{"text": label(key)} for key in row] for row in rows],
    }


def command(text):
    match = re.match(r"/(\w+)(?:@\w+)?(?:\s|$)", text, re.ASCII)
    if match:
        return match[1].lower()
    # Reply keyboards send ordinary text. Recognize taps on older labels too.
    for provider, label in CLIS.items():
        if text in (label, label + " ●"):
            return "cli:" + provider
    for key, label in _LABELS.items():
        if text == label or text.startswith(label + " · "):
            return key
    return None


def picker(field, info, chat, page=0, *, providers=()):
    """Keep actions local. Telegram receives only a menu nonce and an index."""
    menu_id = nonce()
    actions = []
    rows = []

    def button(label, **action):
        data = f"{menu_id}:{len(actions)}"
        actions.append(action)
        return {"text": label, "callback_data": data}

    if field == "new":
        text = "Start a fresh conversation?"
        if chat.get("session"):
            text += " Reopen this one from Sessions."
        rows.append([button("✨ Start fresh", reset=True)])
    elif field == "delete":
        text = f"Delete the saved conversation “{chat['sessions'][chat['session']]}”? This cannot be undone."
        rows.append([button("Delete conversation", delete=True)])
    else:
        if field == "sessions":
            choices = list(reversed(chat["sessions"].items()))
            selected = chat["session"]
            text = "Resume a conversation." if choices else "No saved conversations."
            if selected:
                text += " Use /rename Name to rename the current one."
        elif field == "cli":
            text = "Choose a CLI for this conversation. Your memory setting carries over."
            choices = [(name, CLIS[name]) for name in providers]
            selected = chat["provider"]
        elif field == "memory":
            text = "How many previous exchanges should the CLI see? Off still saves new replies."
            ceiling = info["turns"]["max"]
            choices = [(None, "Service default"), (0, "Off")]
            choices += [(n, f"{n} turn" + ("s" if n != 1 else ""))
                        for n in sorted({1, 2, 3, 4, 5, 10, min(10, ceiling)}) if 0 < n <= ceiling]
            selected = chat.get("history_turns")
        else:
            text = {"effort": "Choose reasoning effort", "model": "Choose a model",
                    "profile": "Choose a tuning profile"}[field]
            choices = [(None, "Service default")] + [(v, v) for v in options(info, field)]
            selected = chat.get(field)
        start = page * _PAGE_SIZE
        for value, label in choices[start:start + _PAGE_SIZE]:
            mark = "● " if selected == value else ""
            rows.append([button(mark + label, value=value)])
        nav = []
        if page:
            nav.append(button("‹ Back", page=page - 1))
        if start + _PAGE_SIZE < len(choices):
            nav.append(button("More ›", page=page + 1))
        if nav:
            rows.append(nav)
        if field == "sessions":
            if selected:
                rows.append([button("Rename current", open="rename"), button("Delete current", open="delete")])
            else:
                rows.append([button("✨ Start fresh", reset=True)])
    rows.append([button("Cancel", dismiss=True)])
    return {"text": text, "markup": {"inline_keyboard": rows}, "field": field,
            "id": menu_id, "actions": actions}


def counters(result):
    """Keep the original vendor field names and numeric values only."""
    values = {}

    def visit(value, path):
        if isinstance(value, dict):
            for key, item in value.items():
                visit(item, f"{path}.{key}" if path else key)
        elif isinstance(value, list):
            for index, item in enumerate(value):
                visit(item, f"{path}.{index}")
        elif type(value) in (int, float):
            values[path] = value

    visit(result.get("usage"), "")
    return values


def usage_text(result):
    lines = [f"{path}: {value}" for path, value in counters(result).items()]
    if not lines:
        return "No usage reported for the last run."
    title = "Last run (partial)" if result.get("usage_is_incomplete") else "Last run"
    return "\n".join([title, *lines])
