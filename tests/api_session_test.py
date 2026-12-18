from http.client import RemoteDisconnected
from unittest.mock import MagicMock, patch

import eth_account
import pytest
import requests
from urllib3.connection import HTTPConnection
from urllib3.connectionpool import HTTPConnectionPool
from urllib3.exceptions import MaxRetryError, NewConnectionError, ProtocolError

from hyperliquid.api import API, DEFAULT_KEEPALIVE_TIMEOUT
from hyperliquid.exchange import Exchange
from hyperliquid.info import Info
from hyperliquid.utils.error import ClientError, ServerError
from hyperliquid.utils.types import Meta, SpotMeta

TEST_META: Meta = {"universe": [{"name": "ETH", "szDecimals": 4}]}
TEST_SPOT_META: SpotMeta = {"universe": [], "tokens": []}
TEST_WALLET = eth_account.Account.from_key(  # pylint: disable=no-value-for-parameter
    "0x0123456789012345678901234567890123456789012345678901234567890123"
)


def _make_response(status_code: int = 200, json_data: object = None, text: str = "") -> MagicMock:
    response = MagicMock(spec=requests.Response)
    response.status_code = status_code
    response.headers = {}
    if json_data is not None:
        response.json.return_value = json_data
        response.text = text or "{}"
    else:
        response.json.side_effect = ValueError("No JSON")
        response.text = text
    return response


def _stale_connection_error(inner: BaseException) -> requests.exceptions.ConnectionError:
    return requests.exceptions.ConnectionError(ProtocolError("Connection aborted.", inner))


def test_info_retries_once_on_remote_disconnected():
    info = Info(skip_ws=True, meta=TEST_META, spot_meta=TEST_SPOT_META)
    initial_session = info.session
    ok_response = _make_response(200, [{"oid": 1}])
    seen_sessions = []

    def fake_post(self, *_args, **_kwargs):
        seen_sessions.append(self)
        if len(seen_sessions) == 1:
            raise _stale_connection_error(RemoteDisconnected("Remote end closed connection without response"))
        return ok_response

    with patch.object(requests.Session, "post", autospec=True, side_effect=fake_post):
        with patch.object(initial_session, "close", wraps=initial_session.close) as close_spy:
            result = info.open_orders("0x0000000000000000000000000000000000000000")

    assert result == [{"oid": 1}]
    assert len(seen_sessions) == 2
    assert seen_sessions[0] is initial_session
    assert seen_sessions[1] is not initial_session
    assert info.session is seen_sessions[1]
    assert info.is_alive() is True
    close_spy.assert_called_once()


@pytest.mark.parametrize(
    "inner_exc",
    [
        ConnectionResetError(54, "Connection reset by peer"),
        BrokenPipeError(32, "Broken pipe"),
        ConnectionAbortedError(53, "Software caused connection abort"),
    ],
)
def test_info_retries_once_on_socket_reset_errors(inner_exc: BaseException) -> None:
    info = Info(skip_ws=True, meta=TEST_META, spot_meta=TEST_SPOT_META)
    ok_response = _make_response(200, {"ETH": "2500.0"})
    calls = 0

    def fake_post(_self, *_args, **_kwargs):
        nonlocal calls
        calls += 1
        if calls == 1:
            raise _stale_connection_error(inner_exc)
        return ok_response

    with patch.object(requests.Session, "post", autospec=True, side_effect=fake_post):
        result = info.all_mids()

    assert result == {"ETH": "2500.0"}
    assert calls == 2


def test_info_raises_if_retry_also_fails_and_marks_unhealthy():
    info = Info(skip_ws=True, meta=TEST_META, spot_meta=TEST_SPOT_META)
    err = _stale_connection_error(RemoteDisconnected("Remote end closed connection without response"))

    with patch.object(requests.Session, "post", side_effect=[err, err]) as mock_post:
        with pytest.raises(requests.exceptions.ConnectionError):
            info.open_orders("0x0000000000000000000000000000000000000000")

    assert mock_post.call_count == 2
    assert info.is_alive() is False

    info.reconnect()
    assert info.is_alive() is True


@pytest.mark.parametrize(
    "exc",
    [
        requests.exceptions.ReadTimeout("read timed out"),
        requests.exceptions.ConnectTimeout("connect timed out"),
        requests.exceptions.SSLError("certificate verify failed"),
        requests.exceptions.ConnectionError(
            MaxRetryError(
                HTTPConnectionPool("api.hyperliquid.xyz"),
                "https://api.hyperliquid.xyz/info",
                reason=NewConnectionError(
                    HTTPConnection("api.hyperliquid.xyz"), "Failed to establish a new connection"
                ),
            )
        ),
    ],
)
def test_info_does_not_retry_non_stale_errors(exc: BaseException) -> None:
    info = Info(skip_ws=True, meta=TEST_META, spot_meta=TEST_SPOT_META)

    with patch.object(requests.Session, "post", side_effect=exc) as mock_post:
        with pytest.raises(type(exc)):
            info.all_mids()

    assert mock_post.call_count == 1


def test_exchange_never_retries_post_on_connection_error():
    exchange = Exchange(TEST_WALLET, meta=TEST_META, spot_meta=TEST_SPOT_META)
    err = _stale_connection_error(RemoteDisconnected("Remote end closed connection without response"))

    with patch.object(requests.Session, "post", side_effect=err) as mock_post:
        with pytest.raises(requests.exceptions.ConnectionError):
            exchange.order("ETH", True, 0.1, 2000.0, {"limit": {"tif": "Gtc"}})

    assert mock_post.call_count == 1
    assert exchange.is_alive() is False

    # Calling reconnect() restores session health for both Exchange and Info.
    old_exchange_session = exchange.session
    old_info_session = exchange.info.session
    exchange.reconnect()
    assert exchange.session is not old_exchange_session
    assert exchange.info.session is not old_info_session
    assert exchange.is_alive() is True


def test_exchange_recovers_unhealthy_session_on_subsequent_request():
    exchange = Exchange(TEST_WALLET, meta=TEST_META, spot_meta=TEST_SPOT_META)
    err = _stale_connection_error(ConnectionResetError(54, "Connection reset by peer"))
    ok_response = _make_response(200, {"status": "ok"})
    seen_sessions = []

    def fake_post(self, *_args, **_kwargs):
        seen_sessions.append(self)
        if len(seen_sessions) == 1:
            raise err
        return ok_response

    with patch.object(requests.Session, "post", autospec=True, side_effect=fake_post):
        with pytest.raises(requests.exceptions.ConnectionError):
            exchange.cancel("ETH", 123)
        assert exchange.is_alive() is False

        res = exchange.cancel("ETH", 123)

    assert res == {"status": "ok"}
    assert len(seen_sessions) == 2
    assert seen_sessions[0] is not seen_sessions[1]
    assert exchange.is_alive() is True


def test_exchange_info_reads_still_retry_safely():
    exchange = Exchange(TEST_WALLET, meta=TEST_META, spot_meta=TEST_SPOT_META)
    err = _stale_connection_error(RemoteDisconnected("Remote end closed connection without response"))
    ok_response = _make_response(200, [])

    with patch.object(requests.Session, "post", side_effect=[err, ok_response]) as mock_post:
        result = exchange.info.open_orders("0x0000000000000000000000000000000000000000")

    assert result == []
    assert mock_post.call_count == 2
    assert exchange.is_alive() is True


def test_proactive_idle_expiration_and_reconnect(monkeypatch: pytest.MonkeyPatch) -> None:
    now = [1000.0]
    monkeypatch.setattr("hyperliquid.api.time.monotonic", lambda: now[0])

    info = Info(skip_ws=True, meta=TEST_META, spot_meta=TEST_SPOT_META)
    assert info.keepalive_timeout == DEFAULT_KEEPALIVE_TIMEOUT
    assert info.is_alive() is True

    ok_response = _make_response(200, [])
    seen_sessions = []

    def fake_post(self, *_args, **_kwargs):
        seen_sessions.append(self)
        return ok_response

    with patch.object(requests.Session, "post", autospec=True, side_effect=fake_post):
        info.open_orders("0x0000000000000000000000000000000000000000")
        assert info.is_alive() is True

        now[0] += 100.0
        assert info.is_alive() is True

        # Exceed the default 180s keep-alive margin (server drops idle connections ~200s).
        now[0] += 100.0
        assert info.is_alive() is False

        # Next request proactively swaps to a fresh session before posting.
        info.open_orders("0x0000000000000000000000000000000000000000")

    assert len(seen_sessions) == 2
    assert seen_sessions[0] is not seen_sessions[1]
    assert info.is_alive() is True


def test_keepalive_timeout_none_disables_idle_expiry(monkeypatch: pytest.MonkeyPatch) -> None:
    now = [100.0]
    monkeypatch.setattr("hyperliquid.api.time.monotonic", lambda: now[0])

    api = API(keepalive_timeout=None)
    with patch.object(requests.Session, "post", return_value=_make_response(200, {"ok": True})):
        api.post("/info", {"type": "perpDexs"})

    now[0] += 10000.0
    assert api.is_alive() is True


def test_negative_keepalive_timeout_raises():
    with pytest.raises(ValueError, match="keepalive_timeout"):
        API(keepalive_timeout=-1.0)


def test_reconnect_preserves_session_configuration():
    info = Info(skip_ws=True, meta=TEST_META, spot_meta=TEST_SPOT_META)
    info.session.headers.update({"X-Custom": "abc", "Connection": "close"})
    info.session.proxies.update({"https": "http://localhost:8888"})
    info.session.verify = False
    info.session.auth = ("user", "pass")
    old_session = info.session

    with patch.object(old_session, "close", wraps=old_session.close) as close_spy:
        info.reconnect()

    close_spy.assert_called_once()
    assert info.session is not old_session
    assert info.session.headers["Content-Type"] == "application/json"
    assert info.session.headers["X-Custom"] == "abc"
    assert info.session.headers["Connection"] == "close"
    assert info.session.proxies["https"] == "http://localhost:8888"
    assert info.session.verify is False
    assert info.session.auth == ("user", "pass")


def test_is_alive_check_connection_probe():
    info = Info(skip_ws=True, meta=TEST_META, spot_meta=TEST_SPOT_META)

    with patch.object(requests.Session, "post", return_value=_make_response(200, [])) as mock_post:
        assert info.is_alive(check_connection=True) is True
    assert mock_post.call_count == 1

    with patch.object(requests.Session, "post", side_effect=requests.exceptions.ConnectionError("down")):
        assert info.is_alive(check_connection=True) is False
    assert info.is_alive() is False

    info.reconnect()
    with patch.object(requests.Session, "post", return_value=_make_response(503, text="unavailable")):
        assert info.is_alive(check_connection=True) is False
    assert info.is_alive() is False


def test_exchange_is_alive_reflects_info_and_close():
    exchange = Exchange(TEST_WALLET, meta=TEST_META, spot_meta=TEST_SPOT_META)
    assert exchange.is_alive() is True

    exchange.info.close()
    assert exchange.info.is_alive() is False
    assert exchange.is_alive() is False

    exchange.reconnect()
    assert exchange.is_alive() is True

    exchange.close()
    assert exchange.is_alive() is False
    assert exchange.info.is_alive() is False


def test_http_errors_do_not_mark_session_unhealthy():
    api = API()
    with patch.object(
        requests.Session,
        "post",
        return_value=_make_response(400, text='{"code": 1, "msg": "bad request"}'),
    ):
        with pytest.raises(ClientError):
            api.post("/info", {"type": "allMids"})
    assert api.is_alive() is True

    with patch.object(requests.Session, "post", return_value=_make_response(502, text="bad gateway")):
        with pytest.raises(ServerError):
            api.post("/info", {"type": "allMids"})
    assert api.is_alive() is True
