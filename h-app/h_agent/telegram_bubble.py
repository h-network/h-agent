# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Live-updating single-agent reply bubble for Telegram runs."""

from contextlib import suppress
import threading
import time

from .telegram_api import TelegramError, chunks, fit_head, fit_tail, utf16_len

MAX_UNITS = 4000
MAX_TOOL_LINES = 12
EMPTY_MARKUP = {"inline_keyboard": []}
_NAMES = {"claude": "Claude", "codex": "Codex", "agy": "Agy", "grok": "Grok"}


def _clean_tool(name):
    if not isinstance(name, str):
        return "tool"
    cleaned = " ".join("".join(ch if ch.isprintable() else " " for ch in name).split())
    if not cleaned:
        return "tool"
    if len(cleaned) > 48:
        return cleaned[:47] + "…"
    return cleaned


def _done_label(count):
    return "1 tool done" if count == 1 else f"{count} tools done"


def _active_summary(names):
    if len(names) <= 3:
        return ", ".join(names)
    return f"{names[0]}, {names[1]} (+{len(names) - 2} more)"


class LiveBubble:
    """Tracks one run's thinking, tool steps, live text preview and safe final delivery."""

    def __init__(self, api, chat_id, provider, stop_data, *, show_activity=True, edit_interval=1.0,
                 typing_interval=4.5, max_tool_lines=MAX_TOOL_LINES, monotonic=time.monotonic):
        self.api = api
        self.chat_id = chat_id
        self.label = _NAMES.get(provider, provider)
        self.buttons = {"inline_keyboard": [[{"text": "⏹ Stop", "callback_data": stop_data}]]}
        self.show_activity = bool(show_activity)
        self.edit_interval = max(0.0, float(edit_interval))
        self.typing_interval = max(0.0, float(typing_interval))
        self.max_tool_lines = max(1, int(max_tool_lines))
        self._monotonic = monotonic

        self._cond = threading.Condition()
        self._io_lock = threading.Lock()
        self.message_id = None
        self._last_text = ""
        self._has_markup = False
        self._markup_clear_attempted = False
        self._dirty = False
        self._stopping = False
        self._closed = False
        self._edit_broken = False
        self._next_edit_at = 0.0
        self._next_typing_at = 0.0
        self._ticker = None

        self._steps = []
        self._step_by_id = {}
        self._segments = []
        self._segment_closed = True
        self._tools_after_text = False

    def _send(self, text, markup=None):
        body = {"chat_id": self.chat_id, "text": text, "link_preview_options": {"is_disabled": True}}
        if markup is not None:
            body["reply_markup"] = markup
        return self.api("sendMessage", body)

    def _edit(self, text, markup=None):
        body = {
            "chat_id": self.chat_id,
            "message_id": self.message_id,
            "text": text,
            "link_preview_options": {"is_disabled": True},
            "reply_markup": EMPTY_MARKUP if markup is None else markup,
        }
        return self.api("editMessageText", body)

    def _typing(self):
        try:
            self.api("sendChatAction", {"chat_id": self.chat_id, "action": "typing"})
        except TelegramError as exc:
            if exc.code == 429:
                with self._cond:
                    delay = max(self.typing_interval, exc.retry or 5)
                    self._next_typing_at = max(self._next_typing_at, self._monotonic() + delay)

    def _clear_markup_locked(self):
        """Clear the inline Stop button once while holding _io_lock (off the polling thread)."""
        with self._cond:
            mid = self.message_id
            if mid is None or not self._has_markup or self._markup_clear_attempted or self._closed:
                return
            self._markup_clear_attempted = True
            self._has_markup = False
        try:
            self.api("editMessageReplyMarkup", {
                "chat_id": self.chat_id,
                "message_id": mid,
                "reply_markup": EMPTY_MARKUP,
            })
        except TelegramError:
            # Keep _has_markup True on failure so final delivery still clears it.
            with self._cond:
                if not self._closed:
                    self._has_markup = True

    def start(self):
        """Send the initial thinking bubble with Stop and start the background ticker."""
        self._typing()
        initial = self._render()
        sent = self._send(initial, self.buttons)
        now = self._monotonic()
        with self._cond:
            self.message_id = sent["message_id"]
            self._last_text = initial
            self._has_markup = True
            self._next_edit_at = now
            self._next_typing_at = now + self.typing_interval if self.typing_interval > 0 else float("inf")
            stopping = self._stopping
            if not stopping:
                self._ticker = threading.Thread(target=self._ticker_loop, daemon=True)
                self._ticker.start()
        if stopping:
            with self._io_lock:
                self._clear_markup_locked()
        return self.message_id

    def _preview_body(self):
        for segment in reversed(self._segments):
            if segment.strip():
                return segment.lstrip("\n")
        return ""

    def partial_text(self):
        with self._cond:
            return self._preview_body().strip()

    def _render_locked(self):
        body = self._preview_body()
        if not self.show_activity:
            if not body:
                return f"⏳ {self.label} · thinking…"
            if utf16_len(body) <= MAX_UNITS:
                return body
            return "…" + fit_tail(body, MAX_UNITS - 1)

        active = [step["name"] for step in self._steps if not step["done"]]
        done = len(self._steps) - len(active)

        if not body:
            if not self._steps:
                return f"⏳ {self.label} · thinking…"
            if active:
                header = f"🛠 {self.label} · running {_active_summary(active)}…"
            else:
                header = f"⏳ {self.label} · thinking… ({_done_label(done)})"
            lines = [header]
            total = len(self._steps)
            omitted = max(0, total - self.max_tool_lines)
            if omitted:
                lines.append(f"… {omitted} earlier steps omitted …")
            for idx, step in enumerate(self._steps[omitted:], start=omitted + 1):
                glyph = "✓" if step["done"] else "⏳"
                lines.append(f"{idx}. {glyph} {step['name']}")
            text = "\n".join(lines)
            if utf16_len(text) > MAX_UNITS:
                return fit_head(text, MAX_UNITS - 1) + "…"
            return text

        header = ""
        if active:
            if done:
                header = f"🛠 {self.label} · {_done_label(done)}, running {_active_summary(active)}…"
            else:
                header = f"🛠 {self.label} · running {_active_summary(active)}…"
        elif self._steps and self._tools_after_text:
            header = f"⏳ {self.label} · thinking… ({_done_label(done)})"

        prefix = header + "\n\n" if header else ""
        budget = MAX_UNITS - utf16_len(prefix)
        if utf16_len(body) <= budget:
            return prefix + body
        return prefix + "…" + fit_tail(body, max(1, budget - 1))

    def _render(self):
        with self._cond:
            return self._render_locked()

    def _record_tool_started(self, event):
        name = _clean_tool(event.get("tool"))
        call_id = event.get("call_id")
        if isinstance(call_id, str) and call_id:
            existing = self._step_by_id.get(call_id)
            if existing is not None:
                if self._steps[existing]["name"] == "tool" and name != "tool":
                    self._steps[existing]["name"] = name
                return
            self._step_by_id[call_id] = len(self._steps)
        self._steps.append({"call_id": call_id if isinstance(call_id, str) else None,
                            "name": name, "done": False})
        self._segment_closed = True
        if self._preview_body():
            self._tools_after_text = True

    def _record_tool_completed(self, event):
        name = _clean_tool(event.get("tool")) if event.get("tool") else None
        call_id = event.get("call_id")
        index = self._step_by_id.get(call_id) if isinstance(call_id, str) and call_id else None
        if index is None:
            for i, step in enumerate(self._steps):
                if not step["done"] and (name is None or step["name"] == name):
                    index = i
                    break
        if index is None and name is not None:
            for i, step in enumerate(self._steps):
                if not step["done"]:
                    index = i
                    break
        if index is not None:
            self._steps[index]["done"] = True
            if name and self._steps[index]["name"] == "tool":
                self._steps[index]["name"] = name
        else:
            step_name = name or "tool"
            if isinstance(call_id, str) and call_id:
                self._step_by_id[call_id] = len(self._steps)
            self._steps.append({"call_id": call_id if isinstance(call_id, str) else None,
                                "name": step_name, "done": True})
        if self._preview_body():
            self._tools_after_text = True

    def on_event(self, event):
        """Apply one progress event and flush immediately or schedule a deferred flush."""
        kind = event.get("type")
        flush_now = False
        with self._cond:
            if self._closed or self._stopping:
                return
            if kind == "assistant.delta":
                text = event.get("text")
                if not isinstance(text, str) or not text:
                    return
                if self._segment_closed or not self._segments:
                    self._segments.append(text)
                    self._segment_closed = False
                else:
                    self._segments[-1] += text
                if self._segments[-1].strip():
                    self._tools_after_text = False
            elif kind == "assistant.message":
                text = event.get("text")
                if not isinstance(text, str) or not text:
                    return
                if not self._segment_closed and self._segments:
                    self._segments[-1] = text
                else:
                    self._segments.append(text)
                self._segment_closed = True
                if text.strip():
                    self._tools_after_text = False
            elif kind == "tool.started":
                self._record_tool_started(event)
            elif kind == "tool.completed":
                self._record_tool_completed(event)
            else:
                return

            preview = self._render_locked()
            if preview == self._last_text:
                self._dirty = False
                return
            self._dirty = True
            now = self._monotonic()
            if not self._edit_broken and now >= self._next_edit_at:
                flush_now = True
            else:
                self._cond.notify()

        if flush_now:
            self._flush_live()

    def _flush_live(self):
        with self._io_lock:
            with self._cond:
                if self._closed or self._stopping or self._edit_broken or self.message_id is None:
                    return
                now = self._monotonic()
                if now < self._next_edit_at:
                    return
                preview = self._render_locked()
                if not preview.strip() or preview == self._last_text:
                    self._dirty = False
                    return
                self._next_edit_at = now + self.edit_interval

            try:
                self._edit(preview, self.buttons)
            except TelegramError as exc:
                with self._cond:
                    if exc.code == 429:
                        delay = max(self.edit_interval, exc.retry or 5)
                        self._next_edit_at = max(self._next_edit_at, self._monotonic() + delay)
                        self._cond.notify()
                    elif exc.code == 400:
                        self._edit_broken = True
                        self._dirty = False
                    else:
                        self._next_edit_at = max(self._next_edit_at, self._monotonic() + max(self.edit_interval * 2, 2.0))
                        self._cond.notify()
            else:
                with self._cond:
                    self._last_text = preview
                    self._has_markup = True
                    self._dirty = self._render_locked() != preview
                    if self._dirty:
                        self._cond.notify()

            with self._cond:
                clear_now = (self._stopping and not self._closed
                             and self._has_markup and not self._markup_clear_attempted)
            if clear_now:
                self._clear_markup_locked()

    def _ticker_loop(self):
        while True:
            do_clear = do_edit = do_typing = False
            with self._cond:
                if self._closed:
                    return
                if (self._stopping and self._has_markup
                        and not self._markup_clear_attempted and self.message_id is not None):
                    do_clear = True
                else:
                    now = self._monotonic()
                    wait = None
                    if self._dirty and not self._stopping and not self._edit_broken and self.message_id is not None:
                        rem = self._next_edit_at - now
                        if rem <= 0:
                            do_edit = True
                        else:
                            wait = rem
                    if not do_edit and self.typing_interval > 0 and not self._stopping:
                        trem = self._next_typing_at - now
                        if trem <= 0:
                            do_typing = True
                            self._next_typing_at = now + self.typing_interval
                        else:
                            wait = trem if wait is None else min(wait, trem)
                    if not do_edit and not do_typing:
                        self._cond.wait(wait)
                        continue
            if do_clear:
                with self._io_lock:
                    self._clear_markup_locked()
            elif do_edit:
                self._flush_live()
            elif do_typing:
                self._typing()

    def mark_stopping(self):
        """Non-blocking on the polling thread: stop live edits and schedule Stop button removal."""
        with self._cond:
            if self._closed or self._stopping:
                return
            self._stopping = True
            self._dirty = False
            self._cond.notify_all()

    def cancelled_text(self):
        """Preserve any streamed partial output with a clear stopped footer."""
        partial = self.partial_text()
        if not partial:
            return "⏹ Stopped."
        footer = "\n\n⏹ Stopped."
        budget = MAX_UNITS - utf16_len(footer)
        if utf16_len(partial) <= budget:
            return partial + footer
        return fit_head(partial, max(1, budget - 1)).rstrip() + "…" + footer

    def close(self):
        with self._cond:
            self._closed = True
            self._dirty = False
            ticker = self._ticker
            self._ticker = None
            self._cond.notify_all()
        if ticker is not None and ticker is not threading.current_thread():
            ticker.join(timeout=5)

    def _edit_final(self, text):
        # telegram_api.Telegram owns 429 retry; never stack a second retry loop here.
        try:
            self._edit(text, EMPTY_MARKUP)
            return
        except TelegramError as exc:
            if exc.code != 400:
                raise
        self._send(text)

    def finish(self, final):
        """Stop live updates and deliver the authoritative final reply safely."""
        self.close()
        text = final if isinstance(final, str) and final.strip() else "Completed without text."
        parts = list(chunks(text))
        first = parts[0]
        with self._io_lock:
            if self.message_id is None:
                self._send(first)
            elif first != self._last_text or self._has_markup:
                self._edit_final(first)
                self._last_text = first
                self._has_markup = False
            for part in parts[1:]:
                if part.strip():
                    self._send(part)
