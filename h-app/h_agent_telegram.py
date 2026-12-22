# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Connect the pinned h-ui Telegram components to a per-chat follow-up FIFO."""

from contextlib import suppress
import queue
import secrets
import signal
import sys
import threading

from h_agent_messages import MessageBuffer, prompt_text


class TurnEvents(queue.SimpleQueue):
    """Advance the FIFO on the UI event pump, outside the controller's lock."""

    def __init__(self, core, finished):
        super().__init__()
        self.finished = finished
        self.end_events = (core.TurnTerminal, core.TurnRejected, core.TurnBusy)

    def get(self, *args, **kwargs):
        event = super().get(*args, **kwargs)
        if isinstance(event, self.end_events):
            self.finished(event)
        return event


class BufferedChat:
    """Only plain messages wait. UI commands and Stop go directly to h-ui."""

    def __init__(self, core, chat, stop, notify):
        self.core = core
        self.chat, self.stop, self.notify = chat, stop, notify
        self.lock = threading.Lock()
        self.pending = MessageBuffer()
        self.active = None
        self.batch = ()
        self.events = TurnEvents(core, self.finished)

    @property
    def recovery(self):
        return self.controller.recovery

    def is_duplicate(self, key):
        with self.lock:
            return key in self.pending or self.controller.is_duplicate(key)

    def dispatch(self, intent):
        core = self.core
        if isinstance(intent, (core.SelectProvider, core.SetModel, core.SetEffort,
                               core.SetMemory, core.SetHistoryAge, core.SetHistoryBudget)):
            with self.lock:
                if self.pending:
                    raise core.ControllerError("busy", "Wait for the queued messages to finish.")
                return self.controller.dispatch(intent)
        if not isinstance(intent, core.SubmitPrompt) or intent.chat_id != self.chat:
            return self.controller.dispatch(intent)
        with self.lock:
            if (self.stop.is_set() or intent.dedup_key in self.pending or
                    self.controller.is_duplicate(intent.dedup_key)):
                return None
            if self.active is None and not self.pending:
                self.active = self.controller.dispatch(intent)
                return self.active
            try:
                if not self.pending.add(intent.dedup_key, intent.text):
                    return None
            except ValueError:
                raise core.ControllerError("invalid_prompt", "Send a nonempty text message.") from None
            count = len(self.pending) - len(self.batch)
            if self.active is None:
                self._advance()
                return None
        self.notify(f"Queued · {count} waiting. I’ll take up to two together.")
        return None

    def _advance(self):
        keys, texts = self.pending.peek()
        if keys and not self.stop.is_set():
            prompt = prompt_text({"messages": texts})
            # The controller claims each attempt before POST, even on a 409.
            # Original Telegram update IDs stay in the FIFO for deduplication.
            attempt = "batch:" + secrets.token_hex(16)
            self.active = self.controller.dispatch(self.core.SubmitPrompt(self.chat, prompt, attempt))
            if self.active:
                self.batch = keys

    def finished(self, event):
        core = self.core
        with self.lock:
            if event.turn_id != self.active:
                return
            self.active = None
            if self.batch:
                # A terminal outcome includes unknown delivery. Never replay it.
                # Explicit busy/rejection means the batch was never admitted.
                if isinstance(event, core.TurnTerminal):
                    self.pending.acknowledge(self.batch)
                self.batch = ()
            if not self.pending or self.stop.is_set():
                return
            # Never repeat a request after a lost response. Hold only unsent
            # inputs until the operator sends another prompt.
            if isinstance(event, core.TurnTerminal) and event.outcome != "uncertain":
                try:
                    self._advance()
                except core.ControllerError:
                    pass
                if self.active:
                    return
            waiting = len(self.pending)
        self.notify(f"{waiting} unsent. Check /history first. Your next message resumes the queue.")


def main():
    """Run inside the isolated client process, with h-ui handling all presentation."""
    from h_ui import core
    from h_ui.surfaces.telegram.api import TelegramApi, TelegramError
    from h_ui.surfaces.telegram.config import load_voice_config
    from h_ui.surfaces.telegram.surface import TelegramSurface, TurnStartGate
    from h_ui.surfaces.telegram_fixed.config import FixedConfigError, load_fixed_config

    stop = threading.Event()
    gate = TurnStartGate()
    try:
        config = load_fixed_config()
        voice_config = load_voice_config()
        if config.state_dir is None:
            raise FixedConfigError("No private state directory.")
        chat = config.allowed_chat_id
        options = {"api_base": config.telegram_api_base} if config.telegram_api_base else {}
        api = TelegramApi(config.telegram_bot_token, stop, **options)

        def notify(message):
            with suppress(TelegramError):
                api.send_message(chat, message, retry=True)

        client = BufferedChat(core, str(chat), stop, notify)
        client.controller = core.Controller(
            core.Adapter(config.backend_url, config.backend_token),
            chat_id=str(chat), bot_id=api.bot_id, state_dir=config.state_dir.parent / "telegram",
            emit=client.events.put, before_submit=gate.wait)
    except (FixedConfigError, core.ControllerError, OSError):
        print("h-ui telegram: check client configuration, state and backend.", file=sys.stderr)
        return 2
    except TelegramError:
        print("h-ui telegram: could not initialize Telegram.", file=sys.stderr)
        return 1
    voice = None
    if voice_config:
        from h_ui.surfaces.telegram.voice import VoiceReplies
        voice = VoiceReplies(*voice_config, api, chat, stop)
    surface = TelegramSurface(api, client, chat, client.events, stop, start_gate=gate, voice=voice)

    def shutdown(*_):
        stop.set()
        api.abort_poll()

    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, shutdown)
    print("h-ui telegram · ready · Ctrl+C to stop", flush=True)
    try:
        surface.run_polling()
        return 0
    except TelegramError:
        print("h-ui telegram: Telegram polling failed.", file=sys.stderr)
        return 1
    finally:
        surface.stop(timeout_s=3.0)
