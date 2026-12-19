# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Telegram controls rendered from the service's capabilities and per-chat state."""

import re
import secrets


_LABELS = {
    "model": "🎛 Model", "effort": "⚡ Effort", "recall": "🧠 Recall",
    "usage": "📊 Usage", "status": "📍 Status", "new": "✨ New chat",
}
_ROWS = (("model", "effort"), ("recall", "usage"), ("status", "new"))
_PAGE_SIZE = 7


def nonce():
    return secrets.token_urlsafe(9)


def options(info, field):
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
    return {
        "model": info["model"].get("fixed") or chat.get("model") or "Default",
        "effort": chat.get("effort") or "Default",
        "recall": "✗" if chat.get("recall") is False else "✓",
    }


def keyboard(info, chat):
    values = settings(info, chat)

    def label(key):
        value = values.get(key, "")
        if len(value) > 22:
            value = value[:21] + "…"
        return _LABELS[key] + (" · " + value if value else "")

    return {
        "resize_keyboard": True, "is_persistent": True,
        "keyboard": [[{"text": label(key)} for key in row] for row in _ROWS],
    }


def command(text):
    match = re.match(r"/(\w+)(?:@\w+)?(?:\s|$)", text, re.ASCII)
    if match:
        return match[1].lower()
    # Reply keyboards send ordinary text. Recognize taps on older labels too.
    for key, label in _LABELS.items():
        if text == label or text.startswith(label + " · "):
            return key
    return None


def picker(field, info, chat, page=0):
    """Keep actions local. Telegram receives only a menu nonce and an index."""
    menu_id = nonce()
    actions = []
    rows = []

    def button(label, **action):
        data = f"{menu_id}:{len(actions)}"
        actions.append(action)
        return {"text": label, "callback_data": data}

    if field == "new":
        text = "Start a fresh conversation? The old session stays on the server."
        rows.append([button("✨ Start fresh", reset=True)])
    else:
        text = "Choose reasoning effort" if field == "effort" else "Choose a model"
        choices = [None, *options(info, field)]
        start = page * _PAGE_SIZE
        for value in choices[start:start + _PAGE_SIZE]:
            mark = "● " if chat.get(field) == value else ""
            rows.append([button(mark + (value or "Service default"), value=value)])
        nav = []
        if page:
            nav.append(button("‹ Back", page=page - 1))
        if start + _PAGE_SIZE < len(choices):
            nav.append(button("More ›", page=page + 1))
        if nav:
            rows.append(nav)
    rows.append([button("Cancel", dismiss=True)])
    return {"text": text, "markup": {"inline_keyboard": rows}, "field": field,
            "id": menu_id, "actions": actions}


def usage_text(result):
    """Display numeric vendor counters without repeating arbitrary text fields."""
    lines = []

    def visit(value, path):
        if isinstance(value, dict):
            for key, item in value.items():
                visit(item, f"{path}.{key}" if path else key)
        elif isinstance(value, list):
            for index, item in enumerate(value):
                visit(item, f"{path}.{index}")
        elif type(value) in (int, float):
            lines.append(f"{path}: {value}")

    visit(result.get("usage"), "")
    if not lines:
        return "No usage reported for the last run."
    title = "Last run (partial)" if result.get("usage_is_incomplete") else "Last run"
    return "\n".join([title, *lines])
