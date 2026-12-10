import requests, json, threading, time
class MicroserviceBase:
    """
    Base class for microservices in the Pitxu system. This class provides common functionality to Server and Client.
    """

    PROTOCOL: str = "http"

    # The calls go through one session, so the connection is reused: a turn sends many small calls, and every new
    #   connection is another chance to be lost on a poor network. A connection that rests longer than this is not reused:
    #   a hotspot or a router forgets the idle ones without telling, and the next call on it would wait for nothing.
    #   A burst of calls (the chunks of a turn) keeps the same connection. 0 turns the reuse off.
    DEFAULT_KEEPALIVE_IDLE_SECONDS: float = 20

    _http_session: requests.Session | None = None
    _http_last_used: float = 0.0
    _http_session_lock = threading.Lock()

    # Counts the calls that fail in the transport and the ones that Main answers (see ConnectionHealth). One for the whole
    #   process, whichever Client or Server makes the call (the turn, the maintenance check...). Given by whoever wires the
    #   application; without it nothing is counted. The processes that are apart (the speech) do not share it.
    _connection_health = None

    @classmethod
    def set_connection_health(cls, health) -> None:
        MicroserviceBase._connection_health = health

    # While Main is restarting on purpose (a language change) the failures are expected: they are not counted.
    _health_paused: bool = False

    @classmethod
    def pause_connection_health(cls, paused: bool) -> None:
        MicroserviceBase._health_paused = bool(paused)

    def _health_failure(self):
        if self._connection_health is not None and not MicroserviceBase._health_paused:
            self._connection_health.record_failure()

    def _health_success(self):
        if self._connection_health is not None:
            self._connection_health.record_success()

    def _session(self) -> requests.Session:
        idle = float(self._xconfig.get("client.keepalive_idle_seconds", self.DEFAULT_KEEPALIVE_IDLE_SECONDS))
        now = time.monotonic()
        with self._http_session_lock:
            if self._http_session is None or now - self._http_last_used > idle:
                # The old one is not closed: a call of another thread may be using it. It goes away when they are done.
                self._http_session = requests.Session()
            self._http_last_used = now
            return self._http_session

    def _drop_session(self):
        """ After a failure the connection is not trusted: the next call opens a new one. """
        with self._http_session_lock:
            self._http_session = None

    def _do_get_request(self, endpoint: str, headers: dict = None, timeout: float = None):
        url = self._build_url(endpoint=endpoint)
        try:
            response = self._session().get(url, headers=headers, timeout=timeout)
        except requests.exceptions.RequestException:
            self._drop_session()
            self._health_failure()
            raise
        self._health_success()
        return json.loads(response.content)

    def _do_post_request(self, endpoint: str, data: dict, headers: dict = None, timeout: float = None):
        url = self._build_url(endpoint=endpoint)
        try:
            response = self._session().post(url, json=data, headers=headers, timeout=timeout)
        except requests.exceptions.RequestException:
            self._drop_session()
            self._health_failure()
            raise
        self._health_success()
        if response is not None:
            try:
                return json.loads(response.content)
            except json.JSONDecodeError:
                return {
                    "request": response.request,
                    "status_code": response.status_code,
                    "reason": response.reason,
                }
        else:
            return None

    def _request_json(self, method: str, endpoint: str, data: dict = None, headers: dict = None, timeout: float = None) -> dict:
        """
        A request that never raises: whatever happens, the result is a dict with a `status`.

        The errors of the transport are `unreachable` (no connection) and `timeout`, with a `detail` of the exception and the
        `elapsed` seconds that it took to fail (a connect timeout and a reset tell different stories);
        `timeout` may be a number, or a (connect, read) pair; an answer that is not a JSON object
        is `bad_response`, with the HTTP status code. What the server says (ok, busy, empty, error...) is returned as is.
        """
        url = self._build_url(endpoint=endpoint)
        began = time.monotonic()
        try:
            session = self._session()
            if method == "GET":
                response = session.get(url, headers=headers, timeout=timeout)
            else:
                response = session.post(url, json=data, headers=headers, timeout=timeout)
        except requests.exceptions.Timeout as e:
            self._drop_session()
            self._health_failure()
            return {"status": "error", "error": "timeout", "detail": self._describe(e), "elapsed": round(time.monotonic() - began, 2)}
        except requests.exceptions.RequestException as e:
            self._drop_session()
            self._health_failure()
            return {"status": "error", "error": "unreachable", "detail": self._describe(e), "elapsed": round(time.monotonic() - began, 2)}
        # Something answered: the link works, whatever it said (even a 502 of a proxy or a body that is not JSON).
        self._health_success()
        try:
            body = json.loads(response.content)
        except (ValueError, TypeError):
            body = None
        if not isinstance(body, dict) or "status" not in body:
            return {"status": "error", "error": "bad_response", "http_status": response.status_code}
        return body

    @staticmethod
    def _describe(exception: Exception) -> str:
        """ What went wrong in a transport error, short: `unreachable` alone does not tell if it was DNS, a reset or a refusal. """
        return f"{type(exception).__name__}: {exception}"[:200]

    def _build_url(self, endpoint: str):
        url = self.PROTOCOL + "://" + \
            self._xconfig.get("client.host") + \
            ":" + str(self._xconfig.get("client.port")) + \
            "/" + endpoint
        return url

