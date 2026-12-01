"""Supplemental instructions for a running autonomous task."""

from __future__ import annotations

from queue import Empty, SimpleQueue


class PlanChanged(Exception):
    """The current model decision was made before new user instructions."""


class Steering:
    def __init__(self, emit):
        self._pending: SimpleQueue[tuple[str, str]] = SimpleQueue()
        self.messages: list[str] = []
        self.emit = emit

    def submit(self, message_id: str, text: str) -> None:
        self._pending.put((message_id, text))

    def apply_pending(self) -> None:
        while True:
            try:
                message_id, text = self._pending.get_nowait()
            except Empty:
                return
            self.messages.append(text)
            self.emit({"type": "followup_applied", "id": message_id})

    def check(self) -> None:
        if not self._pending.empty():
            raise PlanChanged
