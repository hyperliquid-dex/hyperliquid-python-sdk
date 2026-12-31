from typing import Any, Callable, cast

import threading
import time

import basic_adding
import pytest

from hyperliquid.utils.error import ClientError


class _InfoStub:
    def __init__(self, fail_on_call: int) -> None:
        self.calls = 0
        self.fail_on_call = fail_on_call
        self._stop = threading.Event()

    def stop(self) -> None:
        self._stop.set()

    def subscribe(self, *args: Any) -> None:
        pass

    def user_state(self, _address: str) -> dict[str, Any]:
        return {"assetPositions": []}

    def open_orders(self, _address: str) -> list[Any]:
        if self._stop.is_set():
            # park the daemon poller thread here so it does not keep polling after the test
            self._stop.wait()
        self.calls += 1
        if self.calls == self.fail_on_call:
            raise ClientError(429, None, "", None, {})
        return []


class _ExchangeStub:
    class wallet:
        address = "0x0"


def _wait_for(condition: Callable[[], bool], timeout: float = 2.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if condition():
            return True
        time.sleep(0.005)
    return condition()


def test_poll_keeps_running_after_a_failed_request(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(basic_adding, "POLL_INTERVAL", 0.01)
    info = _InfoStub(fail_on_call=2)

    adder = basic_adding.BasicAdder("0x0", cast(Any, info), cast(Any, _ExchangeStub()))
    try:
        assert _wait_for(lambda: info.calls >= 4), "the poller stopped after the failed request"
        assert adder.poller.is_alive()

        # the poller still refreshes the position, so quoting can resume after the next fill
        adder.on_user_events(cast(Any, {"data": {}}))
        assert adder.position is None
        assert _wait_for(lambda: adder.position == 0.0)
    finally:
        info.stop()
