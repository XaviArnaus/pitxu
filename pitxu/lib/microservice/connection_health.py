import logging
import threading
from datetime import datetime


class ConnectionHealth:
    """
    How the connection to Main behaves, counted from the calls that are made anyway (no extra traffic).

    - A call that failed in the transport (a timeout, no connection) adds 1 to the failures in a row. A call that Main
      answered (whatever it said) ends the streak. 0 means that the connection is healthy.
    - The failures in a row are published (`write_failures`, the shared memory value, so another process can read it, like
      the LED later). When a streak ends, or at the close, it is added to the day in the state file:
      `connection_errors: {"2026-12-05": {"failed_calls": 12, "episodes": 3}}`. Only the last `keep_days` days are kept.
    - The calls come from several threads (the turn, the scheduler): everything is under a lock.

    It is given to whoever calls Main (see MicroserviceBase.set_connection_health). Whatever is not given (the shared value,
    the state) is just not done.
    """

    STATE_KEY = "connection_errors"
    DEFAULT_KEEP_DAYS = 30

    def __init__(self, write_failures: callable = None, state=None, today: callable = None,
                 keep_days: int = DEFAULT_KEEP_DAYS, logger: logging.Logger = None):
        """
        Args:
            write_failures (callable): Receives the failures in a row (a float) whenever they change.
            state: What keeps the daily sums (the AppState): `get(key, default)` and `set(key, value)`.
            today (callable): The date of today as text (YYYY-MM-DD). For the tests.
            keep_days (int): How many days of sums are kept in the state.
        """
        self._lock = threading.Lock()
        self._failures = 0
        self._write_failures = write_failures
        self._state = state
        self._today = today or (lambda: datetime.now().strftime("%Y-%m-%d"))
        self._keep_days = max(1, int(keep_days))
        self._log = logger or logging.getLogger(__name__)

    @property
    def failures(self) -> int:
        """ The calls that failed in a row, now. """
        with self._lock:
            return self._failures

    def record_failure(self):
        """ A call failed in the transport. """
        with self._lock:
            self._failures += 1
            self._publish()

    def record_success(self):
        """ Main answered. If there was a streak of failures, it ends here. """
        with self._lock:
            if self._failures == 0:
                return
            streak, self._failures = self._failures, 0
            self._publish()
            self._add_to_the_day(streak)

    def close(self):
        """ The application closes: a streak in course is added to the day, so it is not lost. """
        with self._lock:
            if self._failures == 0:
                return
            streak, self._failures = self._failures, 0
            self._publish()
            self._add_to_the_day(streak)

    # ------------- Inside (with the lock) -------------

    def _publish(self):
        if self._write_failures is None:
            return
        try:
            self._write_failures(float(self._failures))
        except Exception as e:
            self._log.error(f"🛑 Could not publish the connection failures: {e}")

    def _add_to_the_day(self, streak: int):
        if self._state is None:
            return
        try:
            days = dict(self._state.get(self.STATE_KEY, None) or {})
            today = self._today()
            day = dict(days.get(today) or {})
            day["failed_calls"] = int(day.get("failed_calls", 0)) + streak
            day["episodes"] = int(day.get("episodes", 0)) + 1
            days[today] = day
            # ISO dates sort as text: the oldest ones are the first.
            for old in sorted(days)[:-self._keep_days]:
                del days[old]
            self._state.set(self.STATE_KEY, days)
            self._log.info(f"📶 Connection streak of {streak} failed call(s) ended. Today: {day['failed_calls']} failed, {day['episodes']} episode(s).")
        except Exception as e:
            self._log.error(f"🛑 Could not save the connection failures: {e}")
