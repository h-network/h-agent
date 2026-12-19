# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Single-agent Telegram conversations. Only the polling thread changes saved settings."""

from contextlib import suppress
from dataclasses import dataclass, field
from http.client import HTTPException
import json
import os
from pathlib import Path
import re
import sys
import tempfile
import threading
import time

from . import telegram_ui as ui, telegram_voice
from .jobs import Problem, TERMINALS
from .telegram_api import TelegramError, chunks
from .telegram_bubble import LiveBubble

BUSY = "Still working. Use Stop or /cancel before starting another run."
UNCERTAIN = "Run outcome unknown. Check the workspace before repeating the request."


@dataclass
class Task:
    button: str = field(default_factory=lambda: "stop:" + ui.nonce())
    voice_text: str | None = None
    message_id: int | None = None
    prompt_message_id: int | None = None
    run_id: str | None = None
    bubble: LiveBubble | None = None
    cancelled: threading.Event = field(default_factory=threading.Event)
    done: threading.Event = field(default_factory=threading.Event)

    def owns_message(self, message_id):
        if self.bubble is not None:
            return self.bubble.owns_message(message_id)
        return self.message_id is not None and self.message_id == message_id


class Bot:
    def __init__(self, api, client, providers, agent, allowed, bot_id, *, permissions=None, voice=False):
        self.voice = voice
        self.api = api
        self.client = client
        self.providers = providers
        self.permissions = {"0": "Off · vendor checks apply", "1": "On · skips CLI approvals",
                            None: "Controlled by external service"}[permissions]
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
            # A bearer scope can cover many Telegram users. Never populate this
            # index from the service's scope-wide list of conversations.
            if "sessions" not in chat:
                chat["sessions"] = {chat["session"]: "Chat 1"}
            # Older indexes used the current list length to assign names.
            # Remember the highest existing number before any deletion.
            if "last_chat_number" not in chat:
                number = len(chat["sessions"])
                for label in chat["sessions"].values():
                    match = re.fullmatch(r"Chat ([0-9]+)", label)
                    if match:
                        number = max(number, int(match[1]))
                chat["last_chat_number"] = number
            if chat.pop("recall", True) is False:
                chat["history_turns"] = 0
            if chat.get("provider") not in self.providers:
                self.switch(chat, agent["provider"])
            info = self.providers[chat["provider"]]
            for key in ("model", "effort", "profile"):
                if chat.get(key) not in ui.options(info, key):
                    chat.pop(key, None)
            if "profile" in agent:
                chat["profile"] = agent["profile"]
            if chat.get("history_turns") is not None:
                chat["history_turns"] = min(chat["history_turns"], info["turns"]["max"])

    def switch(self, chat, provider):
        if chat.get("provider") != provider:
            chat["provider"] = provider
            for key in ("model", "effort", "profile"):
                chat.pop(key, None)
            if "profile" in self.agent:
                chat["profile"] = self.agent["profile"]

    @staticmethod
    def new_session(chat):
        sessions = chat.setdefault("sessions", {})
        number = chat.get("last_chat_number", 0) + 1
        while f"Chat {number}" in sessions.values():
            number += 1
        chat["last_chat_number"] = number
        chat["session"] = "tg-" + ui.nonce()
        sessions[chat["session"]] = f"Chat {number}"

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
        chat = self.state.setdefault(str(cid), {})
        if not chat:
            self.switch(chat, self.agent["provider"])
            self.new_session(chat)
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
            args = text.split(maxsplit=1)
            if key == "cli" and len(args) == 2:
                key = "cli:" + args[1].strip().lower()
            if key and key not in ("recall", "rename", "voice", "activity") and not key.startswith("cli:"):
                return self.control(cid, chat, key)
            if cid in self.active:
                return self.send(cid, BUSY)
            self.menus.pop(cid, None)
            # Checkpoint before admission. Re-delivery must not reissue shell
            # commands, even after losing the service's in-memory job registry.
            chat["recent"] = (chat.get("recent", []) + [uid])[-100:]
            if key:
                if key == "recall":
                    chat["history_turns"] = None if chat.get("history_turns") == 0 else 0
                elif key == "activity":
                    choice = args[1].strip().lower() if text.startswith("/") and len(args) == 2 else ""
                    if choice not in ("", "on", "off"):
                        return self.send(cid, "Use /activity on or /activity off.")
                    chat["activity"] = choice == "on" if choice else not chat.get("activity", True)
                elif key == "voice":
                    if not self.voice:
                        return self.send(cid, "Voice replies are disabled. Enable them in h-agent telegram setup.")
                    choice = args[1].strip().lower() if text.startswith("/") and len(args) == 2 else ""
                    if choice not in ("", "on", "off"):
                        return self.send(cid, "Use /voice on or /voice off.")
                    chat["voice"] = choice == "on" if choice else not chat.get("voice", True)
                elif key == "rename":
                    if chat["session"] is None:
                        return self.send(cid, "Open a conversation in Sessions or start one with /new first.")
                    name = args[1].strip() if len(args) == 2 else ""
                    if not (1 <= len(name) <= 48 and name.isprintable()):
                        return self.send(cid, "Use /rename Name with up to 48 characters.")
                    if any(label == name and sid != chat["session"] for sid, label in chat["sessions"].items()):
                        return self.send(cid, "That name is already in use.")
                    chat["sessions"][chat["session"]] = name
                else:
                    provider = key.partition(":")[2]
                    if provider not in self.providers:
                        return self.send(cid, "CLI unavailable.", ui.keyboard(self.providers, chat, self.voice))
                    self.switch(chat, provider)
            elif chat["session"] is None:
                self.new_session(chat)
            self.save()
            if key:
                return self.control(cid, chat, "status")
            turn = dict(self.agent, provider=chat["provider"], prompt=text, conversation_id=chat["session"])
            for name in ("model", "effort", "profile", "history_turns"):
                if chat.get(name) is not None:
                    turn[name] = chat[name]
            prompt_mid = message.get("message_id")
            if type(prompt_mid) is not int or prompt_mid <= 0:
                prompt_mid = None
            task = self.active[cid] = Task(prompt_message_id=prompt_mid)
            worker = threading.Thread(target=self.execute, args=(cid, task, turn, uid), daemon=True)
            worker.start()
        except (OSError, HTTPException, TelegramError, Problem, ValueError):
            with suppress(TelegramError):
                self.send(cid, "Action failed. Check /status.")

    def control(self, cid, chat, key, page=0):
        info = self.providers[chat["provider"]]
        display = ui.settings(info, chat)
        if key == "cancel":
            task = self.active.get(cid)
            if not task:
                return self.send(cid, "No active run.")
            return self.cancel(task)
        if key in ("usage", "delete") and chat["session"] is None:
            return self.send(cid, "No active chat. Open Sessions or send a message to start fresh.")
        if key == "usage":
            last, totals = self.usage.get((cid, chat["session"]), ("No runs in this session since startup.", {}))
            lines = [last]
            for provider, counters in totals.items():
                lines.append(f"\n{provider} · session token counts since startup")
                lines.extend(f"{k}: {v}" for k, v in counters.items())
            for part in chunks("\n".join(lines)):
                self.send(cid, part)
            return
        if key in ("status", "settings"):
            activity = "Working" if cid in self.active else "Idle"
            label = chat["sessions"].get(chat["session"], "No active chat")
            text = (f"{ui.CLIS[chat['provider']]} · {activity}\nSession · {label}\n"
                    f"Model · {display['model']}\nEffort · {display['effort']}\nMemory · {display['memory']}\n"
                    f"Activity · {display['activity']}\n"
                    f"Profile · {chat.get('profile') or 'Default'}\nUnattended execution · {self.permissions}")
            if self.voice:
                text += "\nVoice · " + ("Bryce at 1.2×" if chat.get("voice", True) else "Off")
            if key == "settings":
                text += "\nChange command permissions at the service. Telegram cannot approve CLI prompts."
                if info.get("profiles") and "profile" not in self.agent:
                    text += "\nUse /profile to choose a tuning profile."
        elif key in ("new", "model", "effort", "profile", "cli", "memory", "sessions", "delete"):
            if cid in self.active:
                return self.send(cid, BUSY)
            self.menus.pop(cid, None)
            if key == "profile" and "profile" in self.agent:
                text = "Profile fixed by the operator."
            elif key in ("model", "effort", "profile") and not ui.options(info, key):
                text = ("Local model fixed by the service · " + display["model"]
                        if key == "model" and info["model"].get("fixed")
                        else "No alternative choices configured.")
            else:
                menu = ui.picker(key, info, chat, page, providers=self.providers)
                sent = self.send(cid, menu["text"], menu["markup"])
                self.menus[cid] = dict(menu, message_id=sent["message_id"])
                return
        else:
            text = (f"Connected to {chat['provider']}. Send a message to get started.\n"
                    "Switch CLI to stay in this conversation. Memory controls how many exchanges it sees. "
                    "Off still saves replies. Open Sessions to resume earlier chats. Use /rename Name to label one.\n"
                    "Tap Activity or send /activity to toggle live tool progress. "
                    "Tap Stop or send /cancel during a run. See /settings for permissions.")
            if self.voice:
                text += "\nTap Voice or send /voice to toggle spoken replies in this chat."
        self.send(cid, text, ui.keyboard(self.providers, chat, self.voice))

    def tap(self, cid, chat, query):
        def answer(text=""):
            with suppress(TelegramError):
                self.api("answerCallbackQuery", {"callback_query_id": query["id"], "text": text})

        mid = query["message"].get("message_id")
        data = query.get("data", "")
        task = self.active.get(cid)
        if task and mid and task.owns_message(mid) and data == task.button:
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
            self.new_session(chat)
            closed = "New conversation started."
        elif action.get("delete"):
            sid = chat["session"]
            self.client.forget(sid)
            label = chat["sessions"].pop(sid)
            self.usage.pop((cid, sid), None)
            # Never silently send the next prompt into a different history.
            chat["session"] = None
            closed = f"Deleted “{label}”. Open Sessions or send a message to start fresh."
        elif "value" in action:
            field, value = menu["field"], action["value"]
            if field == "cli":
                self.switch(chat, value)
            elif field == "sessions":
                chat["session"] = value
            else:
                chat["history_turns" if field == "memory" else field] = value
            closed += " ✓"
        if "value" in action or action.get("reset") or action.get("delete"):
            self.save()
        with suppress(TelegramError):
            self.send(cid, closed, edit=mid)
        if action.get("open") == "rename":
            return self.send(cid, "Type /rename followed by a name, for example /rename Research.")
        if "open" in action:
            return self.control(cid, chat, action["open"])
        if "page" in action:
            return self.control(cid, chat, menu["field"], action["page"])
        if not action.get("dismiss"):
            self.control(cid, chat, "status")

    def cancel(self, task):
        task.cancelled.set()
        if task.bubble is not None:
            task.bubble.mark_stopping()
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
        show_activity = bool(self.state.get(str(cid), {}).get("activity", True))
        bubble = LiveBubble(self.api, cid, turn["provider"], task.button, show_activity=show_activity)
        task.bubble = bubble
        try:
            if task.cancelled.is_set():
                self.send(cid, "⏹ Stopped.")
                return
            task.message_id = bubble.start()
            final, outcome, has_output = "⏹ Stopped.", "cancelled", False
            if not task.cancelled.is_set():
                try:
                    task.run_id = self.client.submit(turn, f"{turn['conversation_id']}-{uid}")
                    bubble.react_received(task.prompt_message_id)
                    if task.cancelled.is_set():
                        self.cancel(task)
                    final, outcome, has_output = self.stream(cid, task, bubble, turn)
                except Problem as exc:
                    final = UNCERTAIN if task.run_id else "Request rejected · " + exc.code
                    outcome, has_output = ("uncertain" if task.run_id else "failed"), False
                except Exception:
                    final, outcome, has_output = UNCERTAIN, "uncertain", False
            bubble.finish(final, outcome=outcome, has_output=has_output)
            if task.voice_text and not task.cancelled.is_set():
                with suppress(TelegramError):
                    self.api("sendChatAction", {"chat_id": cid, "action": "record_voice"})
                try:
                    audio = telegram_voice.render(task.voice_text, task.cancelled)
                    if audio and not task.cancelled.is_set():
                        self.api("sendVoice", {"chat_id": cid, "voice": audio})
                except (OSError, ValueError, TelegramError):
                    if not task.cancelled.is_set():
                        self.send(cid, "Voice reply unavailable. The full answer is above. Use /voice off to mute.")
        except Exception:
            print("Could not deliver the run outcome.", file=sys.stderr)
        finally:
            bubble.close()
            self.active.pop(cid, None)
            task.done.set()

    def record_usage(self, cid, turn, event):
        # The polling thread may read /usage while this worker publishes a
        # result. Keep the prior snapshot intact until all counters are ready.
        key = (cid, turn["conversation_id"])
        provider = turn["provider"]
        totals = self.usage.get(key, ("", {}))[1].copy()
        counts = totals.get(provider, {}).copy()
        for name, value in ui.counters(event).items():
            if name.lower().endswith("tokens"):
                counts[name] = counts.get(name, 0) + value
        if counts:
            totals[provider] = counts
        self.usage[key] = (provider + " · " + ui.usage_text(event), totals)

    def stream(self, cid, task, bubble, turn):
        for event in self.client.events(task.run_id):
            kind = event["type"]
            if kind in TERMINALS:
                task.run_id = None
                self.record_usage(cid, turn, event)
                if kind == "run.completed":
                    response = event.get("response")
                    if isinstance(response, str) and response.strip():
                        if self.voice and self.state.get(str(cid), {}).get("voice", True):
                            task.voice_text = response
                        return response, "completed", True
                    return "Completed without text.", "completed", False
                if kind == "run.cancelled":
                    return bubble.cancelled_text(), "cancelled", False
                response = event.get("response")
                if event["error"]["code"] == "storage_failed" and isinstance(response, str) and response.strip():
                    return "Could not save this exchange.\n\n" + response, "failed", True
                return "Run failed · " + event["error"]["code"], "failed", False
            bubble.on_event(event)
        return UNCERTAIN, "uncertain", False
