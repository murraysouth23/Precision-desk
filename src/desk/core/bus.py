from __future__ import annotations

import threading
import time
from collections import defaultdict, deque
from dataclasses import dataclass, field
from typing import Any, Callable


@dataclass(frozen=True)
class BusEvent:
    topic: str
    source: str
    payload: dict[str, Any]
    ts: float = field(default_factory=time.time)


class EventBus:
    """In-process pub/sub used by specialized bots and the desk orchestrator."""

    def __init__(self, history: int = 500):
        self._subs: dict[str, list[Callable[[BusEvent], None]]] = defaultdict(list)
        self._history: deque[BusEvent] = deque(maxlen=history)
        self._lock = threading.RLock()

    def subscribe(self, topic: str, handler: Callable[[BusEvent], None]) -> None:
        with self._lock:
            self._subs[topic].append(handler)

    def publish(self, topic: str, source: str, payload: dict[str, Any]) -> BusEvent:
        event = BusEvent(topic=topic, source=source, payload=payload)
        with self._lock:
            self._history.append(event)
            handlers = list(self._subs.get(topic, []))
            handlers += list(self._subs.get("*", []))
        for h in handlers:
            try:
                h(event)
            except Exception:  # noqa: BLE001 — bus must not crash publishers
                pass
        return event

    def recent(self, topic: str | None = None, limit: int = 50) -> list[BusEvent]:
        with self._lock:
            items = list(self._history)
        if topic:
            items = [e for e in items if e.topic == topic]
        return items[-limit:]
