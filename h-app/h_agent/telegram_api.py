# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Telegram Bot API transport. The bot token appears only in the HTTPS path."""

from contextlib import closing
from http.client import HTTPException, HTTPSConnection
import json
import secrets
import sys


COMMANDS = {
    "start": "Show the keyboard", "status": "Show the current agent and settings",
    "cli": "Switch CLI in this conversation", "memory": "Choose how many prior turns to include",
    "sessions": "Resume, rename or delete a conversation", "rename": "Rename this session with /rename Name",
    "settings": "Show session and command permissions", "profile": "Choose a granted tuning profile",
    "model": "Choose a model", "effort": "Choose reasoning effort", "recall": "Toggle prior context",
    "activity": "Toggle live tool activity for this chat",
    "voice": "Toggle local voice replies for this chat",
    "usage": "Show last run and session usage", "new": "Start a fresh conversation", "cancel": "Stop this run",
}


def voice_upload(chat_id, audio):
    boundary = secrets.token_hex(24)
    prefix = (f'--{boundary}\r\nContent-Disposition: form-data; name="chat_id"\r\n\r\n{chat_id:d}\r\n'
              f'--{boundary}\r\nContent-Disposition: form-data; name="voice"; filename="reply.ogg"\r\n'
              'Content-Type: audio/ogg\r\n\r\n')
    payload = prefix.encode() + audio + f"\r\n--{boundary}--\r\n".encode()
    return payload, {"Content-Type": f"multipart/form-data; boundary={boundary}"}


def _clean_str(text):
    try:
        text.encode("utf-8")
        return text
    except UnicodeEncodeError:
        return "".join("\ufffd" if 0xD800 <= ord(ch) <= 0xDFFF else ch for ch in text)


def _sanitize(value):
    if isinstance(value, str):
        return _clean_str(value)
    if isinstance(value, list):
        return [_sanitize(item) for item in value]
    if isinstance(value, dict):
        return {(_clean_str(k) if isinstance(k, str) else k): _sanitize(v) for k, v in value.items()}
    return value


def utf16_len(text):
    """Count UTF-16 code units as Telegram measures message length."""
    if text.isascii():
        return len(text)
    return len(text.encode("utf-16-le", "surrogatepass")) // 2


def fit_head(text, limit):
    """Keep the longest prefix within limit UTF-16 code units."""
    if limit <= 0 or not text:
        return ""
    if text.isascii():
        return text[:limit]
    window = text[:limit]
    if utf16_len(window) <= limit:
        return window
    units = end = 0
    while end < len(window):
        units += 2 if ord(window[end]) > 0xffff else 1
        if units > limit:
            break
        end += 1
    return window[:end]


def fit_tail(text, limit):
    """Keep the longest suffix within limit UTF-16 code units."""
    if limit <= 0 or not text:
        return ""
    if text.isascii():
        return text[-limit:]
    window = text[-limit:]
    if utf16_len(window) <= limit:
        return window
    units = 0
    start = len(window)
    while start > 0:
        units += 2 if ord(window[start - 1]) > 0xffff else 1
        if units > limit:
            break
        start -= 1
    return window[start:]


class TelegramError(Exception):
    def __init__(self, code=None, retry=None):
        super().__init__("Telegram request failed")
        self.code = code
        self.retry = retry


class Telegram:
    def __init__(self, token, stop):
        self._token = token
        self._stop = stop

    def _request(self, method, body):
        code = retry = None
        try:
            # One connection per call so background edits can run during long
            # polling. HTTPSConnection verifies TLS and never follows redirects.
            timeout = 35 if method == "getUpdates" else 10
            with closing(HTTPSConnection("api.telegram.org", timeout=timeout)) as conn:
                if method == "sendVoice":
                    payload, headers = voice_upload(body["chat_id"], body["voice"])
                else:
                    payload, headers = json.dumps(_sanitize(body)).encode(), {"Content-Type": "application/json"}
                conn.request("POST", f"/bot{self._token}/{method}", payload, headers)
                response = conn.getresponse()
                code = response.status
                data = json.loads(response.read())
            if isinstance(data, dict):
                if code == 200 and data.get("ok") is True:
                    result = data.get("result")
                    if isinstance(result, (dict, list)):
                        return result
                    if result is True:  # e.g. setMyCommands, answerCallbackQuery
                        return {}
                if type(data.get("error_code")) is int and 400 <= data["error_code"] <= 599:
                    code = data["error_code"]
                description = data.get("description")
                if (method in ("editMessageText", "editMessageReplyMarkup") and code == 400
                        and isinstance(description, str) and "message is not modified" in description.lower()):
                    # The last streamed draft or markup can already match the target state.
                    return {}
                params = data.get("parameters")
                if code == 429 and isinstance(params, dict):
                    delay = params.get("retry_after")
                    if type(delay) is int and delay > 0:
                        retry = delay
        except (HTTPException, OSError, ValueError, TypeError, RecursionError):
            pass
        # Raise outside the handler. Neither a URL from a network exception nor
        # a response description should be recoverable from the error chain.
        raise TelegramError(code, retry)

    def request(self, method, body, *, retry=True):
        try:
            return self._request(method, body)
        except TelegramError as error:
            # Only explicit flood-control rejections are safe to replay. A
            # network failure can mean Telegram already delivered the message.
            if (not retry or method not in ("sendMessage", "editMessageText", "sendVoice")
                    or not error.retry or error.retry > 60 or self._stop.wait(error.retry)):
                raise
        return self._request(method, body)

    def __call__(self, method, body):
        return self.request(method, body, retry=True)


def poll(api, handle, stop):
    """Advance the offset only after dispatch. The handler starts runs in the background."""
    registered = False
    offset = 0
    while not stop.is_set():
        try:
            if not registered:
                api("setMyCommands", {
                    "scope": {"type": "all_private_chats"},
                    "commands": [{"command": key, "description": desc} for key, desc in COMMANDS.items()],
                })
                registered = True
                if stop.is_set():
                    break
            updates = api("getUpdates", {"offset": offset, "timeout": 25,
                                         "allowed_updates": ["message", "callback_query"]})
            if not isinstance(updates, list) or not all(
                    isinstance(u, dict) and type(u.get("update_id")) is int for u in updates):
                raise TelegramError()
        except TelegramError as error:
            if stop.is_set():
                break
            if error.code in (400, 401, 403, 404, 409):
                raise
            print("Telegram poll failed. Retrying.", file=sys.stderr)
            stop.wait(min(error.retry or 3, 86400))
            continue
        for update in updates:
            if stop.is_set():
                break
            if update["update_id"] < offset:
                continue
            handle(update)
            offset = update["update_id"] + 1


def chunks(text, limit=4000):
    """Keep each part below Telegram's limit even when counted as UTF-16."""
    if isinstance(limit, bool) or not isinstance(limit, int) or limit < 2:
        raise ValueError("Chunk limit must be an integer of at least 2 UTF-16 code units.")
    start = 0
    half = limit // 2
    while start < len(text):
        end = start
        units = para = line = space = 0
        while end < len(text):
            char = text[end]
            units += 2 if ord(char) > 0xffff else 1
            if units > limit:
                break
            end += 1
            if units >= half:
                if char == "\n":
                    if end - start >= 2 and text[end - 2] == "\n":
                        para = end
                    line = end
                elif char in (" ", "\t"):
                    space = end
        if end < len(text):
            for split in (para, line, space):
                if split and text[split:].strip():
                    end = split
                    break
        yield text[start:end]
        start = end
