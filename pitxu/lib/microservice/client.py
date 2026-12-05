import base64
from pyxavi import Config, Dictionary

from pitxu.lib.abstract.pyxavi import PyXavi
from pitxu.lib.microservice.microservice_base import MicroserviceBase
from pitxu.lib.objects.chatbot_response import ChatbotResponse
from pitxu.lib.utils.xtime import Xtime

import numpy as np
import os, logging, time

class Client(PyXavi, MicroserviceBase):

    ENDPOINT_STATUS: str = "status"
    ENDPOINT_TRANSCRIBE: str = "transcribe"
    ENDPOINT_ASK_CHATBOT: str = "ask_chatbot"
    ENDPOINT_SYNTHESIZE: str = "synthesize"

    DEFAULT_REQUEST_TIMEOUT_SECONDS: float = 10
    DEFAULT_TURN_WAIT_MARGIN_SECONDS: float = 15
    DEFAULT_TRANSCRIPTION_WAIT_SECONDS: float = 30
    DEFAULT_ANSWER_WAIT_SECONDS: float = 60
    # Seconds to wait for the connection alone: a network that does not even connect fails fast, instead of after the long wait.
    DEFAULT_CONNECT_TIMEOUT_SECONDS: float = 3
    # How long `/status` may take in total (it is a quick call: Main only reads its state).
    DEFAULT_STATUS_TIMEOUT_SECONDS: float = 5
    # A chunk of audio that failed in the transport is sent again this many times (Main takes a repeated chunk as a retry).
    DEFAULT_AUDIO_RETRIES: int = 1
    DEFAULT_AUDIO_RETRY_DELAY_SECONDS: float = 0.2
    # A chunk is a fraction of a second of audio: if it does not go through in this time, the link is dead. The worst case
    # for a chunk is (retries + 1) * this, which must stay far below the 20 s lease that Main gives to a turn.
    DEFAULT_AUDIO_REQUEST_TIMEOUT_SECONDS: float = 4
    TRANSPORT_ERRORS: tuple = ("timeout", "unreachable")

    VERBOSE_DEBUG: bool = False
    URLLIB3_LIB_LOG_LEVEL: int = logging.INFO

    DEFAULT_STORAGE_PATH = "storage/"
    DEFAULT_AUDIO_PATH = "audio/"
    DEFAULT_AUDIO_INPUT_PATH = "input/"
    FILENAME_PREFIX = "audio_"
    FILENAME_EXTENSION = ".wav"

    audio_files_location: str = None

    def __init__(self, config: Config, params: Dictionary):
        super(Client, self).init_pyxavi(config=config, params=params)

        # Set the log levels for the Piper libraries based on the configuration
        self.URLLIB3_LIB_LOG_LEVEL = self._xconfig.get("libs_logger.urllib3.loglevel", self.URLLIB3_LIB_LOG_LEVEL)
        self._log_debug("Setting Server log level to: " + str(self.URLLIB3_LIB_LOG_LEVEL))
        logging.getLogger("urllib3").setLevel(self.URLLIB3_LIB_LOG_LEVEL)

        self._prepare_dump_audio_files()

        # Who this device is for Main: the id and the token that `bin/pitxu generate_token <id>` gave (in the `.env`).
        self._client_id = (os.getenv("PITXU_CLIENT_ID") or "").strip() or None
        self._token = (os.getenv("PITXU_SERVER_TOKEN") or "").strip() or None

    def initialize(self):
        pass

    # ------------- The turns (see docs/client_turns.md) -------------
    # None of them raises: the result is the dict of the server, or {"status": "error", "error": <what>} if there was
    # no way to talk to it. The token goes only in the header and it is never logged.

    @property
    def client_id(self) -> str | None:
        return self._client_id

    def has_credentials(self) -> bool:
        return self._client_id is not None and self._token is not None

    def _auth_headers(self) -> dict | None:
        return {"Authorization": f"Bearer {self._token}"} if self._token else None

    def _request_timeout(self) -> float:
        return float(self._xconfig.get("client.request_timeout_seconds", self.DEFAULT_REQUEST_TIMEOUT_SECONDS))

    def _wait_timeout(self, key: str, default: float) -> float:
        """ For the calls where Main waits (the transcription, the answer): longer than what Main waits, or the Client would give up first. """
        margin = float(self._xconfig.get("client.turn_wait_margin_seconds", self.DEFAULT_TURN_WAIT_MARGIN_SECONDS))
        return float(self._xconfig.get(key, default)) + margin

    def _turn_request(self, method: str, endpoint: str, data: dict = None, timeout: float = None) -> dict:
        if not self.has_credentials():
            return {"status": "error", "error": "no_credentials"}
        read = timeout if timeout is not None else self._request_timeout()
        connect = min(float(self._xconfig.get("client.connect_timeout_seconds", self.DEFAULT_CONNECT_TIMEOUT_SECONDS)), read)
        return self._request_json(method=method, endpoint=endpoint, data=data, headers=self._auth_headers(),
                                  timeout=(connect, read))

    def start_turn(self) -> dict:
        """ Asks Main for the turn. `ok` with `turn_id` and `audio`, or `busy` with `reason` and `retry_after_seconds`. """
        return self._turn_request("POST", "turn/start", {"kind": "voice"})

    def send_audio(self, turn_id: str, seq: int, data: bytes) -> dict:
        """ One chunk of audio (raw PCM bytes), numbered from 0. `ok` with the `partial` transcription. """
        payload = {"seq": seq, "data_b64": base64.b64encode(data).decode("utf-8")}
        retries = max(0, int(self._xconfig.get("client.audio_retries", self.DEFAULT_AUDIO_RETRIES)))
        delay = float(self._xconfig.get("client.audio_retry_delay_seconds", self.DEFAULT_AUDIO_RETRY_DELAY_SECONDS))
        timeout = float(self._xconfig.get("client.audio_request_timeout_seconds", self.DEFAULT_AUDIO_REQUEST_TIMEOUT_SECONDS))
        reply = {}
        for attempt in range(retries + 1):
            reply = self._turn_request("POST", f"turn/{turn_id}/audio", payload, timeout=timeout)
            # Only the transport is retried: what Main says is final. Main takes the same seq again as a duplicate: it is fine.
            if reply.get("status") != "error" or reply.get("error") not in self.TRANSPORT_ERRORS:
                return reply
            if attempt < retries:
                time.sleep(delay)
        return reply

    def end_turn(self, turn_id: str, last_seq: int) -> dict:
        """ The audio is over. It waits for the transcription: `ok` with `transcription`, or `empty`. """
        return self._turn_request("POST", f"turn/{turn_id}/end", {"last_seq": last_seq},
                                  timeout=self._wait_timeout("client.transcription_wait_seconds", self.DEFAULT_TRANSCRIPTION_WAIT_SECONDS))

    def answer(self, turn_id: str) -> dict:
        """ The answer of the chatbot: `ok` with `text`, `emotion`, `function_calls` and `end_of_conversation`. """
        return self._turn_request("GET", f"turn/{turn_id}/answer",
                                  timeout=self._wait_timeout("client.answer_wait_seconds", self.DEFAULT_ANSWER_WAIT_SECONDS))

    def cancel(self, turn_id: str) -> dict:
        """ Gives the turn back. Safe to call at any time and twice. """
        return self._turn_request("POST", f"turn/{turn_id}/cancel", {}, timeout=min(self._request_timeout(), 5))

    def status(self):
        # It has its own timeouts: without them a connection that gets no answer waits for the OS to give up (more than 2
        #   minutes), and the scheduler task that asks (every minute) is stuck all that time.
        read = float(self._xconfig.get("client.status_timeout_seconds", self.DEFAULT_STATUS_TIMEOUT_SECONDS))
        connect = min(float(self._xconfig.get("client.connect_timeout_seconds", self.DEFAULT_CONNECT_TIMEOUT_SECONDS)), read)
        return self._do_get_request(endpoint=self.ENDPOINT_STATUS, timeout=(connect, read))
    
    def _prepare_dump_audio_files(self):
        self.audio_files_location = self._xconfig.get("storage.path", self.DEFAULT_STORAGE_PATH) + \
                                    self._xconfig.get("storage.audio.path", self.DEFAULT_AUDIO_PATH) + \
                                    self._xconfig.get("storage.audio.input", self.DEFAULT_AUDIO_INPUT_PATH)
        if os.path.exists(self.audio_files_location) == False:
            os.makedirs(self.audio_files_location)

    def transcribe(self, data_bytes: bytes, sample_rate: int) -> str | None:

        if self._xconfig.get("client.dump_audio", False):
            import soundfile as sf

            filename = f"{self.audio_files_location}{self.FILENAME_PREFIX}{Xtime.now_key()}{self.FILENAME_EXTENSION}"
            filename_latest = f"{self.audio_files_location}_latest{self.FILENAME_EXTENSION}"
            self._xlog.debug(f"💾 Dumping audio [{len(data_bytes)} bytes] to file: {filename}")
            sf.write(file=filename, samplerate=sample_rate, data=np.frombuffer(data_bytes, dtype=np.int16))
            if os.path.exists(filename_latest):
                os.remove(filename_latest)
            sf.write(file=filename_latest, samplerate=sample_rate, data=np.frombuffer(data_bytes, dtype=np.int16))
        else:
            self._xlog.debug("💾 Not dumping received audio to file, as per configuration.")

        # Trying to get 16kHz audio from the input, this was left to be tested.
        # import numpy as np
        # numpy_bytes = np.frombuffer(data_bytes, dtype=np.int16)
        # encoded_bytes = base64.b64encode(numpy_bytes).decode('utf-8')

        encoded_bytes = base64.b64encode(data_bytes).decode('utf-8')

        server_response = self._do_post_request(endpoint=self.ENDPOINT_TRANSCRIBE, data={
            "data_bytes": encoded_bytes,
            "sample_rate": sample_rate
        })
        if server_response.get("status", "ko") == "ok":
            return {
                "received_bytes_length": server_response.get("received_bytes_length", None),
                "frames": server_response.get("frames", None),
                "error": server_response.get("error", None),
                "transcription": server_response.get("transcription", None)
            }
        else:
            return {
                "received_bytes_length": server_response.get("received_bytes_length", None),
                "frames": server_response.get("frames", None),
                "error": server_response.get("error", "Unknown error"),
                "transcription": server_response.get("transcription", None)
            }

    def ask_chatbot(self, question: str) -> ChatbotResponse:
        server_response = self._do_post_request(endpoint=self.ENDPOINT_ASK_CHATBOT, data={"question": question})
        return ChatbotResponse.from_dict({
            "text": server_response.get("answer", ""),
            "function_call_history": server_response.get("function_call_history", None),
            "error": server_response.get("error", None)
        })

    def synthesize(self, text: str) -> dict:
        # In `public` mode the server wants the token here too.
        server_response = self._do_post_request(endpoint=self.ENDPOINT_SYNTHESIZE, data={"text": text},
                                                headers=self._auth_headers())
        if server_response.get("status", "ko") == "ok":
            audio_bytes = base64.b64decode(server_response.get("audio_bytes", ""))
            sample_rate = server_response.get("sample_rate", 22050)
            return {
                "audio_bytes": np.frombuffer(audio_bytes, dtype=np.int16),
                "sample_rate": sample_rate
            }
        else:
            raise Exception(f"Error during synthesis: {server_response.get('error', 'Unknown error')}")
