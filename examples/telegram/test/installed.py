# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Drive the installed Telegram client through real loopback HTTP and fake Telegram."""
import concurrent.futures
import json
import os
from pathlib import Path
import queue
import signal
import socket
import subprocess
import sys
import time

HERE = Path(__file__).resolve().parent
FAKE_TOKEN = "123456789:OFFLINE_ONLY_FAKE_TELEGRAM_BOT_TOKEN"
CHAT = {"id": 510, "type": "private"}
USER = {"id": 510}


class FakeTelegram:
    def __init__(self):
        self.updates = queue.Queue()
        self.calls = queue.Queue()
        self.sequence = 0

    def __call__(self, method, body):
        if method == "getUpdates":
            try:
                return [self.updates.get(timeout=0.05)]
            except queue.Empty:
                return []
        if method in ("sendMessage", "editMessageText"):
            self.sequence += 1
            reply = {"message_id": self.sequence, **body}
            self.calls.put(reply)
            return reply
        return True

    def send(self, text, user=USER, chat=CHAT):
        self.update_id += 1
        self.updates.put({"update_id": self.update_id, "message": {"chat": chat, "from": user, "text": text}})

    def wait(self, fragment="", final=False):
        deadline = time.monotonic() + 10
        while True:
            try:
                reply = self.calls.get(timeout=max(0, deadline - time.monotonic()))
            except queue.Empty:
                raise AssertionError(f"Missing Telegram response containing {fragment!r}") from None
            assert reply["chat_id"] == CHAT["id"]
            assert "secret-arg" not in reply["text"] and "secret-output" not in reply["text"]
            if fragment in reply["text"] and (not final or not reply.get("reply_markup", {}).get("inline_keyboard")):
                # A terminal edit can arrive just before worker cleanup. Wait
                # for the public status to settle before the next button tap.
                if final:
                    for _ in range(10):
                        self.send("/status")
                        if "Idle" in self.wait("Model")["text"]:
                            break
                    else:
                        raise AssertionError("Worker stayed active after terminal edit")
                return reply

    def tap(self, reply, title):
        buttons = reply["reply_markup"]["inline_keyboard"]
        button = next(b for row in buttons for b in row if title in b["text"])
        self.update_id += 1
        self.updates.put({"update_id": self.update_id, "callback_query": {
            "id": str(self.update_id), "from": USER, "data": button["callback_data"],
            "message": {**reply, "chat": CHAT},
        }})

    def exercise(self, scenario):
        # On restart, Telegram redelivers the previously committed prompt.
        self.update_id = 0
        if scenario == "restart":
            self.update_id = 99
            self.send("turn-initial [[say=reply-initial]]")
        self.send("disallowed", {"id": 600}, {"id": 600, "type": "private"})
        self.send("wrong sender", {"id": 600})
        self.send("not private", chat={"id": 510, "type": "group"})
        self.send("/start")
        keys = self.wait()["reply_markup"]["keyboard"]
        model_key = next(b["text"] for row in keys for b in row if "Model" in b["text"])
        if scenario == "switch":
            self.update_id = 300
            assert "Claude ●" in keys[0][0]["text"] and "Codex" in keys[0][1]["text"]
            self.send("/rename Incident")
            self.wait("Session · Incident")
            self.send(keys[0][1]["text"])
            assert "Unattended execution · On" in self.wait("Codex · Idle")["text"]
            self.send("/memory")
            self.tap(self.wait("previous exchanges"), "1 turn")
            self.wait("Memory · 1 turn")
            self.send("codex-turn [[say=switch-ok]]")
            self.wait("switch-ok", final=True)
            self.send("/new")
            self.tap(self.wait("fresh"), "Start fresh")
            self.wait("New conversation")
            self.send("/sessions")
            self.tap(self.wait("Resume"), "Incident")
            self.wait("Session · Incident")
            self.send("/cli claude")
            self.wait("Claude · Idle")
            self.send("back-turn [[say=back-ok]]")
            self.wait("back-ok", final=True)
            self.send("/sessions")
            self.tap(self.wait("Resume"), "Delete current")
            self.tap(self.wait("cannot be undone"), "Delete conversation")
            self.wait("Deleted “Incident”")
            self.wait("No active chat")
            self.send("/sessions")
            remaining = self.wait("Resume")["reply_markup"]["inline_keyboard"]
            assert [b["text"] for row in remaining for b in row] == ["Chat 2", "✨ Start fresh", "Cancel"]
            return
        if scenario != "external":
            self.update_id = 99 if scenario == "initial" else 199
            self.send(f"turn-{scenario} [[say=reply-{scenario}]]")
            assert self.wait("reply-", final=True)["text"] == f"reply-{scenario}"
            return

        self.send(model_key)
        self.tap(self.wait("model"), "test-model")
        self.wait("test-model")
        self.send("/effort")
        self.tap(self.wait("effort"), "high")
        self.wait("high")
        self.send("first-turn [[say=one]][[deltas=2]][[utf8]]")
        self.wait("d1")
        assert self.wait("one", final=True)["text"] == "one é中文😀"
        self.send("/usage")
        self.wait("x_unknown_counter")
        self.send("/recall")
        self.wait()
        self.send("second-turn [[tool]][[say=two]]")
        self.wait("Bash")
        self.wait("two", final=True)
        self.send("/recall")
        self.wait()
        self.send("third-turn [[say=three]]")
        self.wait("three", final=True)
        self.send("[[slow=15]]")
        self.tap(self.wait("part"), "Stop")
        self.wait("Stopped", final=True)
        self.send("/new")
        self.tap(self.wait("fresh"), "Start fresh")
        self.wait("New conversation")
        self.send("fresh-turn [[say=fresh]]")
        self.wait("fresh", final=True)


def child(prefix, scenario):
    sys.path.insert(0, str(Path(prefix) / "bin"))
    from h_agent import telegram

    ports = set()

    def loopback(event, args):
        if event == "socket.connect":
            host, port = args[1]
            if host != "127.0.0.1":
                raise RuntimeError("Only loopback requests are allowed")
            ports.add(port)

    sys.addaudithook(loopback)
    fake = FakeTelegram()

    def transport(token, stop):
        assert token == FAKE_TOKEN
        return fake

    telegram.Telegram = transport
    with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
        run = pool.submit(fake.exercise, scenario)
        run.add_done_callback(lambda _: os.kill(os.getpid(), signal.SIGTERM))
        status = telegram.main(["--external"] if scenario == "external" else [])
        run.result()
        assert status == 0 and ports
    if scenario != "external":
        for port in ports:
            with socket.socket() as sock:
                sock.settimeout(1)
                assert sock.connect_ex(("127.0.0.1", port)) != 0, "orphaned service"


def exercise(prefix, env, root, scenario):
    process = subprocess.run([sys.executable, "-I", "-B", __file__, str(prefix), scenario],
                             cwd=root, env=env, stdin=subprocess.DEVNULL,
                             capture_output=True, text=True, timeout=35)
    output = process.stdout + process.stderr
    assert FAKE_TOKEN not in output and (not env.get("H_AGENT_TOKEN") or env["H_AGENT_TOKEN"] not in output)
    assert process.returncode == 0, (process.returncode, output)


def main():
    sys.path.insert(0, str(HERE.parents[2] / "h-app/test/rest-v1"))
    from support import Service, cleanup_install

    grants = {"scopes": {"alpha": {"claude": {"models": ["test-model"], "efforts": ["high"]}}}}
    service = Service(extra_env={"H_AGENT_SERVE_GRANTS": json.dumps(grants)})
    try:
        service.start()
        env = dict(HOME=str(service.home), PATH="/usr/local/bin:/usr/bin:/bin", LANG="C.UTF-8",
                   H_AGENT_URL=f"http://127.0.0.1:{service.port}", H_AGENT_TOKEN=service.tokens["a1"],
                   TELEGRAM_BOT_TOKEN=FAKE_TOKEN, TELEGRAM_ALLOWED_CHAT_IDS="510", H_AGENT_PROVIDER="claude")
        exercise(service.prefix, env, service.root, "external")
        first, no_recall, restored, slow, fresh = service.launches()
        assert first["env"]["AGENT_MODEL"] == "test-model"
        assert first["env"]["AGENT_EFFORT"] == "high"
        assert "first-turn" not in no_recall["stdin"]
        assert "first-turn" in restored["stdin"] and "second-turn" in restored["stdin"]
        assert [row["pid"] for row in service.terminations()] == [slow["pid"]]
        assert "first-turn" not in fresh["stdin"] and "third-turn" not in fresh["stdin"]
    finally:
        service.close()
        cleanup_install()
    print("Telegram external service, settings, streaming, recall and cancellation passed")


if __name__ == "__main__":
    if len(sys.argv) == 3:
        child(*sys.argv[1:])
    else:
        main()
