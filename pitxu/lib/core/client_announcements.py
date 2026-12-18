"""
What Main announced and the Clients (the devices that talk to it) still have to announce too.

When Main says the reminders it keeps the announcement here, with everything the Client needs to say and show the same
thing: the spoken text, the screen text and its title. A Client asks for what is pending, announces it when it is idle and
tells that it is done, and then it is not given again. See docs/reminders.md.

It lives in memory: if Main restarts, what was pending is gone (the reminders themselves are in the database, already
announced by Main). An announcement older than `max_age_seconds` is dropped without being given: a device that was off
for a day should not wake up speaking about an old reminder.

There is no per-device control: whoever asks gets what is pending, and the first one that confirms it removes it. Pitxu
has one Client, so this is enough.
"""
from __future__ import annotations

import threading
import time


class ClientAnnouncements:

    DEFAULT_MAX_AGE_SECONDS = 24 * 3600

    def __init__(self, max_age_seconds: float = DEFAULT_MAX_AGE_SECONDS, clock: callable = time.time):
        self._max_age = float(max_age_seconds)
        self._clock = clock
        self._lock = threading.Lock()
        self._items: dict[str, dict] = {}
        self._counter = 0

    def add(self, announcement: dict) -> str:
        """ Keeps an announcement (the dict of `Reminders.build_announcement`) for the Clients. Gives its id. """
        with self._lock:
            self._counter += 1
            announcement_id = f"{int(self._clock())}-{self._counter}"
            self._items[announcement_id] = {
                "id": announcement_id,
                "kind": "reminders",
                "spoken": announcement["spoken"],
                "screen": announcement["screen"],
                "title": announcement.get("title"),
                "count": announcement.get("count", 1),
                "created_at": self._clock(),
            }
            return announcement_id

    def pending(self) -> list[dict]:
        """ What is waiting for a Client, the oldest first. What got too old is dropped here. """
        with self._lock:
            self._drop_old()
            return [dict(item) for item in sorted(self._items.values(), key=lambda item: item["created_at"])]

    def confirm(self, announcement_id: str) -> bool:
        """ The Client did it: it is not pending anymore. False if there was none with that id (it is not an error: it is idempotent). """
        with self._lock:
            return self._items.pop(announcement_id, None) is not None

    def clear(self):
        with self._lock:
            self._items.clear()

    def _drop_old(self):
        limit = self._clock() - self._max_age
        for announcement_id in [key for key, item in self._items.items() if item["created_at"] < limit]:
            del self._items[announcement_id]
