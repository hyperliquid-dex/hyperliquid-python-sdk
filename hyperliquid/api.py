import json
import logging
import threading
import time
from http.client import BadStatusLine, RemoteDisconnected
from json import JSONDecodeError

import requests
from requests.adapters import HTTPAdapter
from urllib3.exceptions import ProtocolError

from hyperliquid.utils.constants import MAINNET_API_URL
from hyperliquid.utils.error import ClientError, ServerError
from hyperliquid.utils.types import Any, Optional

DEFAULT_KEEPALIVE_TIMEOUT: float = 180.0
_IDEMPOTENT_ENDPOINTS = frozenset({"/info"})
_STALE_CONNECTION_EXCEPTIONS = (
    ProtocolError,
    RemoteDisconnected,
    ConnectionResetError,
    BrokenPipeError,
    ConnectionAbortedError,
    BadStatusLine,
)
_STALE_CONNECTION_MESSAGES = (
    "connection aborted",
    "remote end closed connection",
    "connection reset by peer",
)


def _is_stale_connection_error(exc: BaseException) -> bool:
    if isinstance(exc, (requests.exceptions.Timeout, requests.exceptions.SSLError)):
        return False
    if not isinstance(exc, requests.exceptions.ConnectionError):
        return False

    seen: set[int] = set()
    stack: list[Any] = [exc]
    while stack:
        current = stack.pop()
        if current is None:
            continue
        obj_id = id(current)
        if obj_id in seen:
            continue
        seen.add(obj_id)

        if isinstance(current, _STALE_CONNECTION_EXCEPTIONS):
            return True
        if isinstance(current, str):
            lowered = current.lower()
            if any(msg in lowered for msg in _STALE_CONNECTION_MESSAGES):
                return True
        if isinstance(current, BaseException):
            stack.extend(current.args)
            stack.append(current.__cause__)
            stack.append(current.__context__)
            reason = getattr(current, "reason", None)
            if reason is not None:
                stack.append(reason)
    return False


class API:  # pylint: disable=too-many-instance-attributes
    def __init__(
        self,
        base_url: Optional[str] = None,
        timeout: Optional[float] = None,
        keepalive_timeout: Optional[float] = DEFAULT_KEEPALIVE_TIMEOUT,
    ):
        if keepalive_timeout is not None and keepalive_timeout < 0:
            raise ValueError("keepalive_timeout must be non-negative or None")
        self.base_url = base_url or MAINNET_API_URL
        self._logger = logging.getLogger(__name__)
        self.timeout = timeout
        self.keepalive_timeout = keepalive_timeout
        self._session_lock = threading.RLock()
        self._session_healthy = True
        self._last_activity_at: Optional[float] = None
        self.session = self._create_session()

    def _create_session(self, previous_session: Optional[requests.Session] = None) -> requests.Session:
        session = requests.Session()
        adapter = HTTPAdapter(max_retries=0)
        session.mount("https://", adapter)
        session.mount("http://", adapter)
        session.headers.update({"Content-Type": "application/json"})
        if isinstance(previous_session, requests.Session):
            session.headers.update(previous_session.headers)
            session.proxies.update(previous_session.proxies)
            session.verify = previous_session.verify
            session.cert = previous_session.cert
            session.auth = previous_session.auth
            session.trust_env = previous_session.trust_env
            session.cookies.update(previous_session.cookies)
        return session

    def _is_idle_expired(self) -> bool:
        if self.keepalive_timeout is None or self._last_activity_at is None:
            return False
        return (time.monotonic() - self._last_activity_at) >= self.keepalive_timeout

    def _needs_reconnect(self) -> bool:
        return not self._session_healthy or self.session is None or self._is_idle_expired()

    def _is_idempotent_path(self, url_path: str) -> bool:
        return url_path.rstrip("/") in _IDEMPOTENT_ENDPOINTS

    def _probe_connection(self, session: requests.Session) -> bool:
        url = self.base_url + "/info"
        try:
            response = session.post(url, json={"type": "perpDexs"}, timeout=self.timeout)
        except requests.RequestException:
            with self._session_lock:
                if self.session is session:
                    self._session_healthy = False
            return False

        with self._session_lock:
            if self.session is session:
                if response.status_code >= 500:
                    self._session_healthy = False
                    return False
                self._last_activity_at = time.monotonic()
                self._session_healthy = True
        return True

    def is_alive(self, check_connection: bool = False) -> bool:
        """Check whether the HTTP REST session is healthy and not idle-expired.

        Args:
            check_connection: When True, perform a lightweight read-only POST /info probe
                to verify live connectivity. Defaults to False (local state check only).
        """
        with self._session_lock:
            if not self._session_healthy or self.session is None:
                return False
            if self._is_idle_expired():
                return False
            session = self.session

        if not check_connection:
            return True

        return self._probe_connection(session)

    def reconnect(self) -> None:
        """Close the current HTTP session and create a fresh one."""
        with self._session_lock:
            old_session = self.session
            self.session = self._create_session(previous_session=old_session)
            self._session_healthy = True
            self._last_activity_at = None
            if old_session is not None:
                old_session.close()

    def close(self) -> None:
        """Close the underlying HTTP session."""
        with self._session_lock:
            self._session_healthy = False
            self._last_activity_at = None
            if self.session is not None:
                self.session.close()

    def post(self, url_path: str, payload: Any = None) -> Any:
        payload = payload or {}
        url = self.base_url + url_path
        can_retry = self._is_idempotent_path(url_path)

        with self._session_lock:
            if self._needs_reconnect():
                self.reconnect()
            active_session = self.session

        try:
            response = active_session.post(url, json=payload, timeout=self.timeout)
        except requests.exceptions.ConnectionError as exc:
            if not _is_stale_connection_error(exc):
                raise
            if not can_retry:
                with self._session_lock:
                    if self.session is active_session:
                        self._session_healthy = False
                self._logger.warning(
                    "Connection closed on non-idempotent POST %s; marking session unhealthy without retrying.",
                    url_path,
                )
                raise

            self._logger.debug("Stale connection detected on POST %s; reconnecting and retrying once.", url_path)
            with self._session_lock:
                if self.session is active_session:
                    self.reconnect()
                active_session = self.session

            try:
                response = active_session.post(url, json=payload, timeout=self.timeout)
            except requests.exceptions.ConnectionError:
                with self._session_lock:
                    if self.session is active_session:
                        self._session_healthy = False
                raise

        with self._session_lock:
            if self.session is active_session:
                self._last_activity_at = time.monotonic()
                self._session_healthy = True

        self._handle_exception(response)
        try:
            return response.json()
        except ValueError:
            return {"error": f"Could not parse JSON: {response.text}"}

    def _handle_exception(self, response):
        status_code = response.status_code
        if status_code < 400:
            return
        if 400 <= status_code < 500:
            try:
                err = json.loads(response.text)
            except JSONDecodeError:
                raise ClientError(status_code, None, response.text, None, response.headers)
            if err is None:
                raise ClientError(status_code, None, response.text, None, response.headers)
            error_data = err.get("data")
            raise ClientError(status_code, err["code"], err["msg"], response.headers, error_data)
        raise ServerError(status_code, response.text)
