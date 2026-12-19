# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""No real network or Telegram credentials. Exercise transport and dispatch separately."""

import json
from threading import Event
import unittest
from unittest.mock import Mock, call, patch

from h_agent.telegram_api import COMMANDS, Telegram, TelegramError, chunks, fit_head, fit_tail, poll, utf16_len


def response(status, data):
    return Mock(status=status, read=Mock(return_value=json.dumps(data).encode()))


class TelegramTransportTests(unittest.TestCase):
    def setUp(self):
        connect = patch("h_agent.telegram_api.HTTPSConnection")
        self.connect = connect.start()
        self.addCleanup(connect.stop)
        self.conn = self.connect.return_value
        self.stop = Mock(wraps=Event())
        self.stop.wait.return_value = False
        self.api = Telegram("123:dummy-secret", self.stop)

    def test_https_post_and_boolean_results(self):
        self.conn.getresponse.side_effect = [
            response(200, {"ok": True, "result": [{"update_id": 1}]}),
            response(200, {"ok": True, "result": True}),
        ]
        self.assertEqual(self.api("getUpdates", {"offset": 1}), [{"update_id": 1}])
        self.connect.assert_called_once_with("api.telegram.org", timeout=35)
        self.conn.request.assert_called_once_with(
            "POST", "/bot123:dummy-secret/getUpdates", b'{"offset": 1}', {"Content-Type": "application/json"})
        self.assertEqual(self.api("answerCallbackQuery", {}), {})
        self.connect.assert_called_with("api.telegram.org", timeout=10)
        self.assertEqual(self.conn.close.call_count, 2)

    def test_voice_is_binary_multipart_and_retries_only_explicit_rate_limit(self):
        from email import policy
        from email.parser import BytesParser

        self.conn.getresponse.side_effect = [
            response(429, {"parameters": {"retry_after": 2}}),
            response(200, {"ok": True, "result": {"message_id": 17}}),
        ]
        audio = bytes(range(256)) + b"\r\n"
        self.assertEqual(self.api("sendVoice", {"chat_id": 11, "voice": audio}), {"message_id": 17})
        self.stop.wait.assert_called_once_with(2)
        self.assertEqual(self.conn.request.call_count, 2)
        for request in self.conn.request.call_args_list:
            method, path, body, headers = request.args
            self.assertEqual((method, path), ("POST", "/bot123:dummy-secret/sendVoice"))
            raw = b"Content-Type: " + headers["Content-Type"].encode() + b"\r\n\r\n" + body
            msg = BytesParser(policy=policy.default).parsebytes(raw)
            chat, voice = msg.iter_parts()
            self.assertEqual(chat.get_param("name", header="content-disposition"), "chat_id")
            self.assertEqual(chat.get_payload(), "11")
            self.assertEqual(voice.get_param("name", header="content-disposition"), "voice")
            self.assertEqual(voice.get_content_type(), "audio/ogg")
            self.assertEqual(voice.get_payload(decode=True), audio)

    def test_no_retry_or_diagnostics_on_ambiguous_network_error(self):
        self.conn.getresponse.side_effect = OSError("network failure on /bot123:dummy-secret/")
        with self.assertRaises(TelegramError) as caught:
            self.api("sendMessage", {"text": "test"})
        self.assertIsNone(caught.exception.__context__)
        self.assertIsNone(caught.exception.code)
        self.assertNotIn("dummy-secret", str(caught.exception))
        self.conn.request.assert_called_once()
        self.conn.close.assert_called_once()
        self.stop.wait.assert_not_called()

    def test_reject_redirect_malformed_json_and_unsafe_diagnostics(self):
        self.conn.getresponse.side_effect = [
            response(302, {"ok": True, "result": {}}),
            Mock(status=401, read=Mock(return_value=b"not json")),
            response(429, {"ok": False, "error_code": "dummy-secret", "description": "dummy-secret",
                           "parameters": {"retry_after": "dummy-secret"}}),
            response(200, {"ok": True, "result": "dummy-secret"}),
        ]
        for code in (302, 401, 429, 200):
            with self.assertRaises(TelegramError) as caught:
                self.api("sendMessage", {})
            self.assertEqual(caught.exception.code, code)
            self.assertIsNone(caught.exception.retry)
            self.assertNotIn("dummy-secret", repr(vars(caught.exception)))
        self.assertEqual(self.conn.request.call_count, 4)

    def test_explicit_rate_limit_retries_send_and_edit_once(self):
        limit = response(429, {"parameters": {"retry_after": 4}})
        ok = response(200, {"ok": True, "result": {"message_id": 7}})
        self.conn.getresponse.side_effect = [limit, ok, limit, limit]
        self.assertEqual(self.api("sendMessage", {"text": "<hi>"}), {"message_id": 7})
        with self.assertRaises(TelegramError) as caught:
            self.api("editMessageText", {"text": "new"})
        self.assertEqual((caught.exception.code, caught.exception.retry), (429, 4))
        a, b, c, d = self.conn.request.call_args_list
        self.assertEqual((a, c), (b, d))
        self.assertEqual(self.stop.wait.call_args_list, [call(4), call(4)])

    def test_request_with_retry_false_does_not_sleep_or_replay_on_429(self):
        self.conn.getresponse.return_value = response(429, {"parameters": {"retry_after": 15}})
        with self.assertRaises(TelegramError) as caught:
            self.api.request("editMessageText", {"text": "draft"}, retry=False)
        self.assertEqual((caught.exception.code, caught.exception.retry), (429, 15))
        self.conn.request.assert_called_once()
        self.stop.wait.assert_not_called()

    def test_only_unchanged_edit_is_treated_as_success(self):
        same = response(400, {"ok": False, "description": "Bad Request: message is not modified: same markup"})
        missing = response(400, {"ok": False, "description": "Bad Request: message to edit not found"})
        self.conn.getresponse.side_effect = [same, same, missing, same]
        self.assertEqual(self.api("editMessageText", {}), {})
        self.assertEqual(self.api("editMessageReplyMarkup", {}), {})
        for method in ("editMessageText", "sendMessage"):
            with self.assertRaises(TelegramError) as caught:
                self.api(method, {})
            self.assertEqual(caught.exception.code, 400)

    def test_lone_surrogates_are_sanitized_before_json_encoding(self):
        self.conn.getresponse.return_value = response(200, {"ok": True, "result": {"message_id": 1}})
        self.api("sendMessage", {"chat_id": 11, "text": "bad\ud800end"})
        payload = json.loads(self.conn.request.call_args.args[2].decode("utf-8"))
        self.assertEqual(payload["text"], "bad\ufffdend")

    def test_shutdown_interrupts_retry_wait(self):
        self.conn.getresponse.return_value = response(429, {"parameters": {"retry_after": 1}})
        self.stop.wait.return_value = True
        with self.assertRaises(TelegramError):
            self.api("sendMessage", {})
        self.conn.request.assert_called_once()

    def test_keyboard_interrupt_propagates(self):
        self.conn.getresponse.side_effect = KeyboardInterrupt
        with self.assertRaises(KeyboardInterrupt):
            poll(self.api, self.fail, self.stop)


class TelegramPollingTests(unittest.TestCase):
    def test_private_commands_deduplication_offset_and_stop_mid_batch(self):
        stop = Event()
        api = Mock(side_effect=[{}, [{"update_id": 17}, {"update_id": 19}],
                                [{"update_id": 19}, {"update_id": 20}, {"update_id": 21}]])
        seen = []

        def receive(update):
            seen.append(update["update_id"])
            if seen[-1] == 20:
                stop.set()

        poll(api, receive, stop)
        self.assertEqual(seen, [17, 19, 20])
        registration, first, second = api.call_args_list
        method, settings = registration.args
        self.assertEqual(method, "setMyCommands")
        self.assertEqual(settings["scope"], {"type": "all_private_chats"})
        self.assertEqual({cmd["command"] for cmd in settings["commands"]}, set(COMMANDS))
        for request, offset in ((first, 0), (second, 20)):
            self.assertEqual(request, call("getUpdates", {"offset": offset, "timeout": 25,
                                                        "allowed_updates": ["message", "callback_query"]}))

    @patch("sys.stderr")
    def test_temporary_errors_retry_registration_then_poll_only(self, _stderr):
        stop = Mock(wraps=Event())
        stop.wait.return_value = False
        api = Mock(side_effect=[TelegramError(), {}, TelegramError(429, 8), [{"update_id": True}],
                                [{"update_id": 1}]])
        poll(api, lambda _: stop.set(), stop)
        self.assertEqual([request.args[0] for request in api.call_args_list],
                         ["setMyCommands"] * 2 + ["getUpdates"] * 3)
        self.assertEqual(stop.wait.call_args_list, [call(3), call(8), call(3)])

    def test_configuration_errors_end_polling(self):
        for code in (400, 401, 403, 404, 409):
            with self.subTest(code=code), self.assertRaises(TelegramError):
                poll(Mock(side_effect=[{}, TelegramError(code)]), self.fail, Event())

    def test_unicode_split_keeps_line_breaks_and_whole_astral_characters(self):
        first = "a" * 2200 + "\n"
        text = first + "x" * 3999 + "🍣" * 4000
        parts = list(chunks(text))
        self.assertEqual(parts[:2], [first, "x" * 3999])
        self.assertTrue(all(0 < len(part.encode("utf-16-le")) <= 8000 for part in parts))
        self.assertEqual("".join(parts), text)
        self.assertEqual(list(chunks("")), [])

    def test_chunks_prefer_paragraph_line_and_word_boundaries_losslessly(self):
        para = "a" * 2400 + "\n\n"
        rest = "b" * 2000
        parts = list(chunks(para + rest))
        self.assertEqual(parts, [para, rest])

        words = "word " * 1000
        wparts = list(chunks(words))
        self.assertEqual("".join(wparts), words)
        self.assertTrue(wparts[0].endswith(" "))
        self.assertTrue(all(utf16_len(p) <= 4000 for p in wparts))

        # Trailing whitespace after a line break does not produce a whitespace-only chunk.
        padded = "a" * 3000 + "\n" + " " * 1200
        pparts = list(chunks(padded))
        self.assertEqual("".join(pparts), padded)
        self.assertEqual(len(pparts), 2)

        self.assertEqual(fit_head("a😀b", 3), "a😀")
        self.assertEqual(fit_tail("a😀b", 3), "😀b")
        self.assertEqual(utf16_len("a😀b"), 4)

    def test_chunks_rejects_too_small_or_invalid_limits(self):
        for bad in (1, 0, -5, True, False, "4000"):
            with self.subTest(limit=bad), self.assertRaises(ValueError):
                list(chunks("😀", bad))
        self.assertEqual(list(chunks("😀😀", 2)), ["😀", "😀"])
