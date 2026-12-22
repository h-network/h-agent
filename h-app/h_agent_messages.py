# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Ordered follow-ups for one conversation. No UI, storage or provider dependency."""

from collections import deque
from itertools import islice


BATCH_SIZE = 2


def prompt_text(data):
    """Turn one prompt or a batch of user messages into a single vendor turn."""
    if ("prompt" in data) == ("messages" in data):
        raise ValueError("supply either prompt or messages")
    texts = data["messages"] if "messages" in data else [data["prompt"]]
    if not isinstance(texts, list) or not 1 <= len(texts) <= BATCH_SIZE:
        raise ValueError("messages must contain one or two strings")
    if any(not isinstance(text, str) or not text.strip() or "\0" in text for text in texts):
        raise ValueError("expected nonempty text without NUL")
    return "\n\n".join(texts)


class MessageBuffer:
    """One FIFO per caller/session. Serialize access with the caller's turn lock.

    Peek before submission. Acknowledge only the keys actually handed over.
    Later arrivals cannot change an outstanding batch or evict pending input.
    """

    def __init__(self):
        self.pending = {}
        self.recent = deque(maxlen=512)

    def __contains__(self, key):
        return key in self.pending or key in self.recent

    def __len__(self):
        return len(self.pending)

    def add(self, key, text):
        if key in self:
            return False
        prompt_text({"prompt": text})
        self.pending[key] = text
        return True

    def peek(self):
        keys = tuple(islice(self.pending, BATCH_SIZE))
        return keys, [self.pending[k] for k in keys]

    def acknowledge(self, keys):
        if not 1 <= len(keys) <= BATCH_SIZE or tuple(islice(self.pending, len(keys))) != tuple(keys):
            raise ValueError("not the pending batch")
        for key in keys:
            del self.pending[key]
            self.recent.append(key)
