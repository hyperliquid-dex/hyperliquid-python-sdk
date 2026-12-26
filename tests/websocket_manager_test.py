import base64
import json
import zlib
from unittest.mock import Mock, patch

from hyperliquid.info import Info
from hyperliquid.utils.types import FastAssetCtxsSubscription
from hyperliquid.websocket_manager import WebsocketManager


def test_fast_asset_ctxs_subscription_delivers_wire_messages():
    with (
        patch("hyperliquid.websocket_manager.websocket.WebSocketApp") as app,
        patch.object(WebsocketManager, "start"),
    ):
        info = Info(meta={"universe": []}, spot_meta={"universe": [], "tokens": []})
        manager = info.ws_manager
        assert manager is not None
        manager.on_open(app.return_value)
        fast_callback = Mock()
        mids_callback = Mock()
        subscription: FastAssetCtxsSubscription = {"type": "fastAssetCtxs"}
        subscription_id = info.subscribe(subscription, fast_callback)
        info.subscribe({"type": "allMids"}, mids_callback)
        assert json.loads(app.return_value.send.call_args_list[0].args[0]) == {
            "method": "subscribe",
            "subscription": subscription,
        }

        # Feed the documented base64-encoded, raw-DEFLATE wire format.
        snapshot = {
            "channel": "fastAssetCtxs",
            "data": "q1ZyCnFWsqpWyk0syg6oULJSsjQ3NTDQM1Wq1VFyDfFAkTI2MzXQMwJLVVRWWfmFuTiiyBuamOoZKdXWAgA=",
        }
        manager.on_message(app.return_value, json.dumps(snapshot))
        fast_callback.assert_called_once_with(snapshot)
        mids_callback.assert_not_called()
        decoded = json.loads(zlib.decompress(base64.b64decode(snapshot["data"]), wbits=-15))
        assert decoded["BTC"]["markPx"] == "97500.5"

        assert info.unsubscribe(subscription, subscription_id)
        assert json.loads(app.return_value.send.call_args.args[0]) == {
            "method": "unsubscribe",
            "subscription": subscription,
        }
        manager.on_message(app.return_value, json.dumps(snapshot))
        fast_callback.assert_called_once_with(snapshot)

        mids = {"channel": "allMids", "data": {"mids": {"BTC": "97500.5"}}}
        manager.on_message(app.return_value, json.dumps(mids))
        mids_callback.assert_called_once_with(mids)
