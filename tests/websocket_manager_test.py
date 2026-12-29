import json
from unittest.mock import Mock, call, patch

from hyperliquid.utils.types import L2BookSubscription
from hyperliquid.websocket_manager import WebsocketManager


def test_unsubscribe_unknown_subscription_is_noop():
    manager = WebsocketManager("https://example.invalid")
    manager.ws_ready = True
    subscription: L2BookSubscription = {"type": "l2Book", "coin": "ETH"}

    with patch.object(manager.ws, "send") as send:
        assert manager.unsubscribe(subscription, 123) is False
        send.assert_not_called()
        assert not manager.active_subscriptions


def test_unsubscribe_only_sends_when_last_callback_is_removed():
    manager = WebsocketManager("https://example.invalid")
    manager.ws_ready = True
    subscription: L2BookSubscription = {"type": "l2Book", "coin": "ETH"}

    with patch.object(manager.ws, "send") as send:
        first = manager.subscribe(subscription, Mock())
        second = manager.subscribe(subscription, Mock())
        send.reset_mock()

        assert manager.unsubscribe(subscription, 123) is False
        send.assert_not_called()
        assert manager.unsubscribe(subscription, first) is True
        send.assert_not_called()
        assert manager.unsubscribe(subscription, second) is True
        assert manager.unsubscribe(subscription, second) is False
        assert send.call_args_list == [call(json.dumps({"method": "unsubscribe", "subscription": subscription}))]
