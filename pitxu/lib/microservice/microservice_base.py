import requests, json
class MicroserviceBase:
    """
    Base class for microservices in the Pitxu system. This class provides common functionality to Server and Client.
    """

    PROTOCOL: str = "http"

    def _do_get_request(self, endpoint: str, headers: dict = None, timeout: float = None):
        url = self._build_url(endpoint=endpoint)
        response = requests.get(url, headers=headers, timeout=timeout)
        return json.loads(response.content)

    def _do_post_request(self, endpoint: str, data: dict, headers: dict = None, timeout: float = None):
        url = self._build_url(endpoint=endpoint)
        response = requests.post(url, json=data, headers=headers, timeout=timeout)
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

        The errors of the transport are `unreachable` (no connection) and `timeout`, with a `detail` of the exception;
        `timeout` may be a number, or a (connect, read) pair; an answer that is not a JSON object
        is `bad_response`, with the HTTP status code. What the server says (ok, busy, empty, error...) is returned as is.
        """
        url = self._build_url(endpoint=endpoint)
        try:
            if method == "GET":
                response = requests.get(url, headers=headers, timeout=timeout)
            else:
                response = requests.post(url, json=data, headers=headers, timeout=timeout)
        except requests.exceptions.Timeout as e:
            return {"status": "error", "error": "timeout", "detail": self._describe(e)}
        except requests.exceptions.RequestException as e:
            return {"status": "error", "error": "unreachable", "detail": self._describe(e)}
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

