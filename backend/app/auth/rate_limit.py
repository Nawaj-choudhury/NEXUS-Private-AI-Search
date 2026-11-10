from __future__ import annotations

from collections import OrderedDict, deque
from hashlib import sha256
from threading import Lock
from time import monotonic
from typing import Callable


class LoginRateLimiter:
    def __init__(self, clock: Callable[[], float] = monotonic) -> None:
        self._clock = clock
        self._lock = Lock()
        self._requests: OrderedDict[str, deque[float]] = OrderedDict()
        self._failures: OrderedDict[str, deque[float]] = OrderedDict()

    def allow_request(
        self,
        client_id: str,
        email: str,
        limit: int,
        window_seconds: int,
    ) -> bool:
        now = self._clock()
        key = sha256(f"{client_id}\0{email}".encode("utf-8")).hexdigest()
        with self._lock:
            requests = self._active_events(self._requests, key, now, window_seconds)
            if len(requests) >= limit:
                return False
            requests.append(now)
            return True

    def is_locked(self, client_id: str, email: str, max_attempts: int, window_seconds: int) -> bool:
        now = self._clock()
        key = self._attempt_key(client_id, email)
        with self._lock:
            return len(self._active_events(self._failures, key, now, window_seconds)) >= max_attempts

    def record_failure(self, client_id: str, email: str, window_seconds: int) -> None:
        now = self._clock()
        key = self._attempt_key(client_id, email)
        with self._lock:
            self._active_events(self._failures, key, now, window_seconds).append(now)

    def record_success(self, client_id: str, email: str) -> None:
        with self._lock:
            self._failures.pop(self._attempt_key(client_id, email), None)

    def clear(self) -> None:
        with self._lock:
            self._requests.clear()
            self._failures.clear()

    @staticmethod
    def _attempt_key(client_id: str, email: str) -> str:
        return sha256(f"{client_id}\0{email}".encode("utf-8")).hexdigest()

    @staticmethod
    def _active_events(
        events_by_key: OrderedDict[str, deque[float]],
        key: str,
        now: float,
        window_seconds: int,
    ) -> deque[float]:
        events = events_by_key.get(key)
        if events is None:
            events = deque()
            events_by_key[key] = events
        cutoff = now - window_seconds
        while events and events[0] <= cutoff:
            events.popleft()
        if not events:
            events_by_key.pop(key, None)
            events = deque()
            events_by_key[key] = events
        else:
            events_by_key.move_to_end(key)
        while len(events_by_key) > 10_000:
            events_by_key.popitem(last=False)
        return events


login_rate_limiter = LoginRateLimiter()
