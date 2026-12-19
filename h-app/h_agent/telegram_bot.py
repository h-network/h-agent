# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Single-agent Telegram conversations. Only the polling thread changes saved settings."""

from contextlib import suppress
from dataclasses import dataclass, field
import json
import os
from pathlib import Path
import re
import sys
import tempfile
import threading
import time

from . import telegram_ui as ui
from .jobs import Problem, TERMINALS
from .telegram_api import TelegramError, chunks

BUSY = "Still working. Use Stop or /cancel before starting another run."
UNCERTAIN = "Run outcome unknown. Check the workspace before repeating the request."


@dataclass
class Task:
    button: str = field(default_factory=lambda: "stop:" + ui.nonce())
    message_id: int | None = None
    run_id: str | None = None
    cancelled: threading.Event = field(default_factory=threading.Event)
    done: threading.Event = field(default_factory=threading.Event)


class Bot:
    def __init__(self, api, client, info, agent, allowed, bot_id):
        self.api = api
        self.client = client
        self.info = info
        self.agent = agent
        self.allowed = allowed
        self.active = {}
        self.menus = {}
        self.usage = {}
        root = Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local/state")
        self.path = root / "h-agent/telegram" / f"{bot_id}.json"
        try:
            self.state = json.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            self.state = {}
        for chat in self.state.values():
            for key in ("model", "effort"):
                if chat.get("provider") != agent["provider"] or chat.get(key) not in ui.options(info, key):
                    chat.pop(key, None)

    def save(self):
        self.path.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=self.path.parent) as tmp:
            path = Path(tmp) / "state"
            path.write_text(json.dumps(self.state), encoding="utf-8")
            path.chmod(0o600)
            path.replace(self.path)

    def send(self, cid, text, markup=None, *, edit=None):
        body = {"chat_id": cid, "text": text, "link_preview_options": {"is_disabled": True}}
        if edit is not None:
            body.update(message_id=edit, reply_markup=markup or {"inline_keyboard": []})
            return self.api("editMessageText", body)
        if markup:
            body["reply_markup"] = markup
        return self.api("sendMessage", body)

    def handle(self, update):
        query = update.get("callback_query")
        message = (query or update).get("message") or {}
        peer = message.get("chat") or {}
        cid = peer.get("id")
        sender = (query or message).get("from") or {}
        if (peer.get("type") != "private" or type(cid) is not int or cid not in self.allowed
                or type(sender.get("id")) is not int or sender["id"] != cid or sender.get("is_bot")):
            return
        chat = self.state.setdefault(str(cid), {"session": "tg-" + ui.nonce()})
        chat["provider"] = self.agent["provider"]
        try:
            if query:
                return self.tap(cid, chat, query)
            text = message.get("text")
            if not text:
                return self.send(cid, "Send a text message.")
            uid = update["update_id"]
            if uid in chat.get("recent", []):
                return
            key = ui.command(text)
            if key and key != "recall":
                return self.control(cid, chat, key)
            if cid in self.active:
                return self.send(cid, BUSY)
            self.menus.pop(cid, None)
            # Checkpoint before admission. Re-delivery must not reissue shell
            # commands, even after losing the service's in-memory job registry.
            chat["recent"] = (chat.get("recent", []) + [uid])[-100:]
            if key == "recall":
                chat["recall"] = chat.get("recall") is False
                self.save()
                notice = ("Using service history settings again." if chat["recall"] else
                          "Prior messages won’t be included. New exchanges are still saved.")
                return self.send(cid, notice, ui.keyboard(self.info, chat))
            self.save()
            turn = dict(self.agent, prompt=text, conversation_id=chat["session"])
            for name in ("model", "effort"):
                if chat.get(name):
                    turn[name] = chat[name]
            if chat.get("recall") is False:
                turn["history_turns"] = 0
            task = self.active[cid] = Task()
            worker = threading.Thread(target=self.execute, args=(cid, task, turn, uid), daemon=True)
            worker.start()
        except (OSError, TelegramError, Problem):
            with suppress(TelegramError):
                self.send(cid, "Action failed. Check /status.")

    def control(self, cid, chat, key, page=0):
        display = ui.settings(self.info, chat)
        if key == "cancel":
            task = self.active.get(cid)
            if not task:
                return self.send(cid, "No active run.")
            return self.cancel(task)
        if key == "usage":
            for part in chunks(self.usage.get(cid, "No runs in this chat since startup.")):
                self.send(cid, part)
            return
        if key == "status":
            activity = "Working" if cid in self.active else "Idle"
            text = (f"{self.agent['provider']} · {activity}\nModel · {display['model']}\n"
                    f"Effort · {display['effort']}\nRecall · {display['recall']}")
        elif key in ("new", "model", "effort"):
            if cid in self.active:
                return self.send(cid, BUSY)
            self.menus.pop(cid, None)
            if key == "new" or ui.options(self.info, key):
                menu = ui.picker(key, self.info, chat, page)
                sent = self.send(cid, menu["text"], menu["markup"])
                self.menus[cid] = dict(menu, message_id=sent["message_id"])
                return
            text = ("Local model fixed by the service · " + display["model"]
                    if key == "model" and self.info["model"].get("fixed")
                    else "No alternative choices configured.")
        else:
            text = (f"Connected to {self.agent['provider']}. Send a message to get started.\n"
                    "Use the keyboard to change settings or start a new chat. Tap Stop or send /cancel during a run.")
        self.send(cid, text, ui.keyboard(self.info, chat))

    def tap(self, cid, chat, query):
        def answer(text=""):
            with suppress(TelegramError):
                self.api("answerCallbackQuery", {"callback_query_id": query["id"], "text": text})

        mid = query["message"].get("message_id")
        data = query.get("data", "")
        task = self.active.get(cid)
        if task and mid and task.message_id == mid and data == task.button:
            self.cancel(task)
            return answer("Stopping…")
        menu = self.menus.get(cid)
        key, _, index = data.partition(":")
        if (task or not menu or key != menu["id"] or mid != menu["message_id"]
                or not re.fullmatch("[0-9]{1,2}", index) or int(index) >= len(menu["actions"])):
            return answer("Expired. Open the menu again.")
        del self.menus[cid]
        action = menu["actions"][int(index)]
        answer()
        closed = "Cancelled." if action.get("dismiss") else menu["text"]
        if action.get("reset"):
            chat["session"] = "tg-" + ui.nonce()
            self.usage.pop(cid, None)
            closed = "New conversation started."
        elif "value" in action:
            chat[menu["field"]] = action["value"]
            closed += " ✓"
        if "value" in action or action.get("reset"):
            self.save()
        with suppress(TelegramError):
            self.send(cid, closed, edit=mid)
        if "page" in action:
            return self.control(cid, chat, menu["field"], action["page"])
        if not action.get("dismiss"):
            self.control(cid, chat, "status")

    def cancel(self, task):
        task.cancelled.set()
        if task.run_id:
            self.client.cancel(task.run_id)

    def close(self):
        tasks = list(self.active.values())
        for task in tasks:
            with suppress(Exception):
                self.cancel(task)
        deadline = time.monotonic() + 3
        for task in tasks:
            task.done.wait(max(0, deadline - time.monotonic()))

    def execute(self, cid, task, turn, uid):
        buttons = {"inline_keyboard": [[{"text": "⏹ Stop", "callback_data": task.button}]]}
        try:
            task.message_id = self.send(cid, "Working…", buttons)["message_id"]
            final = "Stopped."
            if not task.cancelled.is_set():
                try:
                    task.run_id = self.client.submit(turn, f"{turn['conversation_id']}-{uid}")
                    if task.cancelled.is_set():
                        self.cancel(task)
                    final = self.stream(cid, task, buttons)
                except Problem as exc:
                    final = UNCERTAIN if task.run_id else "Request rejected · " + exc.code
                except Exception:
                    final = UNCERTAIN
            parts = chunks(final)
            first = next(parts)
            try:
                self.send(cid, first, edit=task.message_id)
            except TelegramError as exc:
                if exc.code != 400:
                    raise
                self.send(cid, first)
            for part in parts:
                self.send(cid, part)
        except Exception:
            print("Could not deliver the run outcome.", file=sys.stderr)
        finally:
            self.active.pop(cid, None)
            task.done.set()

    def stream(self, cid, task, buttons):
        draft = last = ""
        next_edit = 0
        for event in self.client.events(task.run_id):
            kind = event["type"]
            if kind in TERMINALS:
                self.usage[cid] = ui.usage_text(event)
                if kind == "run.completed":
                    return event["response"] or "Completed without text."
                if kind == "run.cancelled":
                    return "Stopped."
                if event["error"]["code"] == "storage_failed" and event.get("response"):
                    return "Could not save this exchange.\n\n" + event["response"]
                return "Run failed · " + event["error"]["code"]
            if kind == "assistant.delta":
                draft += event["text"]
            elif kind == "assistant.message":
                draft = event["text"]
            elif kind != "tool.started":
                continue
            if time.monotonic() < next_edit:
                continue
            text = ("🔧 Running " + (event.get("tool") or "tool") + "…" if kind == "tool.started"
                    else next(chunks(draft), ""))
            if text.strip() and text != last:
                last, next_edit = text, time.monotonic() + 1
                with suppress(TelegramError):
                    self.send(cid, text, buttons, edit=task.message_id)
        return UNCERTAIN
