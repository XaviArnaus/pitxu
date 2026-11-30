"""
The clients that may use Main from outside, and their tokens. See docs/client_turns.md, section "Security".

Every client has its own token. Main keeps only the hash of it (the token is long and random, so a plain SHA-256 is
enough): nobody can read a token from the file, only generate a new one. The file is read again when it changes, so
adding or revoking a client does not need a restart.

It is plain Python with no dependency of the application: the command line tool and the server use it the same way.
"""
from __future__ import annotations

import hashlib
import hmac
import os
import re
import secrets
import tempfile
import threading
import time
from datetime import datetime

import yaml


class ClientRegistryError(Exception):
    pass


class ClientRegistry:

    # The name of a client: it is written by people in a `.env` and shown on the screens.
    CLIENT_ID_PATTERN = re.compile(r"^[a-z0-9][a-z0-9_-]{1,62}[a-z0-9]$")
    TOKEN_PREFIX = "pxt_"
    # How often the last use of a client is written to the file, at most.
    PERSIST_LAST_USED_EVERY_SECONDS = 60

    def __init__(self, path: str, clock: callable = None, now: callable = None):
        """
        Args:
            path (str): The YAML file.
            clock (callable): Monotonic seconds, to not write the last use all the time. For the tests.
            now (callable): The datetime for what is written in the file. For the tests.
        """
        self._path = path
        self._clock = clock or time.monotonic
        self._now = now or datetime.now
        self._lock = threading.RLock()
        self._clients: dict[str, dict] = {}
        # What the file looked like when it was read: a write replaces the file, so the inode changes too.
        self._signature: tuple | None = None
        # What was wrong with that file, as long as it stays the same.
        self._read_error: str | None = None
        self._last_used_pending: dict[str, str] = {}
        self._last_persisted_at: float | None = None
        # Why the last check found no clients when the file could not be read (for whoever logs it).
        self.last_error: str | None = None

    @staticmethod
    def hash_token(token: str) -> str:
        return hashlib.sha256(token.encode("utf-8")).hexdigest()

    @staticmethod
    def token_from_header(header_value: str | None) -> str | None:
        """ The token of an `Authorization: Bearer <token>` header, or None if it is not there. """
        if not header_value:
            return None
        parts = header_value.strip().split(None, 1)
        if len(parts) != 2 or parts[0].lower() != "bearer" or not parts[1].strip():
            return None
        return parts[1].strip()

    # ------------- Commands -------------

    def generate_token(self, client_id: str) -> str:
        """
        Creates the token of a client and registers it. For a client that exists, it is a rotation: the previous token stops
        working. The token is returned here and nowhere else: it is not kept.
        """
        client_id = self._validated_id(client_id)
        token = self.TOKEN_PREFIX + secrets.token_urlsafe(32)
        with self._lock:
            self._reload_if_changed()
            previous = self._clients.get(client_id)
            self._clients[client_id] = {
                "token_sha256": self.hash_token(token),
                "created_at": self._now().isoformat(timespec="seconds"),
                "last_used_at": None,
            }
            if previous is not None:
                self._clients[client_id]["rotated_from_created_at"] = previous.get("created_at")
            self._last_used_pending.pop(client_id, None)
            self._write()
        return token

    def revoke(self, client_id: str) -> bool:
        """ Removes the client. False if it was not there. """
        with self._lock:
            self._reload_if_changed()
            if client_id not in self._clients:
                return False
            del self._clients[client_id]
            self._last_used_pending.pop(client_id, None)
            self._write()
            return True

    def list_clients(self) -> list[dict]:
        """ The clients, by name. Never what could be used to get in. """
        with self._lock:
            self._reload_if_changed()
            return [{
                "client_id": client_id,
                "created_at": data.get("created_at"),
                "last_used_at": self._last_used_pending.get(client_id, data.get("last_used_at")),
            } for client_id, data in sorted(self._clients.items())]

    # ------------- The check -------------

    def verify(self, token: str | None, record_use: bool = True) -> str | None:
        """
        The client that this token belongs to, or None. It compares with every client, always the whole list, in constant time.
        """
        if not token:
            return None
        candidate = self.hash_token(token)
        found = None
        with self._lock:
            try:
                self._reload_if_changed()
                self.last_error = None
            except ClientRegistryError as e:
                # A file that cannot be read lets nobody in.
                self.last_error = str(e)
                return None
            for client_id, data in self._clients.items():
                if hmac.compare_digest(candidate, str(data.get("token_sha256", ""))):
                    found = client_id
            if found is not None and record_use:
                self._record_use(found)
        return found

    def is_empty(self) -> bool:
        with self._lock:
            self._reload_if_changed()
            return not self._clients

    def _record_use(self, client_id: str):
        self._last_used_pending[client_id] = self._now().isoformat(timespec="seconds")
        if self._last_persisted_at is None or self._clock() - self._last_persisted_at >= self.PERSIST_LAST_USED_EVERY_SECONDS:
            self._write()

    # ------------- The file -------------

    def _validated_id(self, client_id: str) -> str:
        if not isinstance(client_id, str) or not self.CLIENT_ID_PATTERN.match(client_id):
            raise ClientRegistryError(
                f"[{client_id}] is not a valid client id: 4 to 64 characters, lowercase letters, numbers, - and _, "
                f"starting and ending with a letter or number (like pitxu-zero-1).")
        return client_id

    def _signature_of_file(self) -> tuple:
        info = os.stat(self._path)
        return (info.st_ino, info.st_mtime_ns, info.st_size)

    def _reload_if_changed(self):
        try:
            signature = self._signature_of_file()
        except FileNotFoundError:
            self._clients, self._signature, self._read_error = {}, None, None
            return
        if signature == self._signature:
            if self._read_error is not None:
                raise ClientRegistryError(self._read_error)
            return
        try:
            with open(self._path, "r", encoding="utf-8") as file:
                content = yaml.safe_load(file) or {}
            clients = content.get("clients") or {}
            if not isinstance(clients, dict):
                raise ValueError("'clients' is not a mapping")
        except Exception as e:
            # A file that cannot be read is no clients: nobody gets in. Better than guessing.
            self._clients, self._signature = {}, signature
            self._read_error = f"The clients file [{self._path}] cannot be read: {e}"
            raise ClientRegistryError(self._read_error) from e
        self._clients, self._signature, self._read_error = clients, signature, None

    def _write(self):
        folder = os.path.dirname(os.path.abspath(self._path))
        os.makedirs(folder, exist_ok=True)
        data = {"clients": {
            client_id: {**values, "last_used_at": self._last_used_pending.get(client_id, values.get("last_used_at"))}
            for client_id, values in self._clients.items()}}
        # Written to a temporary file and moved: a reader never sees half of it, and a failure keeps the previous one.
        handle, temporary = tempfile.mkstemp(dir=folder, prefix=".clients_", suffix=".tmp")
        try:
            with os.fdopen(handle, "w", encoding="utf-8") as file:
                yaml.safe_dump(data, file, sort_keys=True, default_flow_style=False)
            os.chmod(temporary, 0o600)
            os.replace(temporary, self._path)
        except Exception:
            if os.path.exists(temporary):
                os.remove(temporary)
            raise
        self._clients = data["clients"]
        self._signature = self._signature_of_file()
        self._last_persisted_at = self._clock()
        self._last_used_pending.clear()
