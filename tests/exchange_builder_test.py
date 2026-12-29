from unittest.mock import Mock, patch

from hyperliquid.exchange import Exchange
from hyperliquid.utils.signing import OrderRequest
from hyperliquid.utils.types import BuilderInfo


def test_bulk_orders_does_not_mutate_builder():
    wallet = Mock()
    exchange = Exchange(
        wallet,
        meta={"universe": [{"name": "ETH", "szDecimals": 4}]},
        spot_meta={"universe": [], "tokens": []},
    )
    builder: BuilderInfo = {"b": "0x" + "AB" * 20, "f": 10}
    original = builder.copy()
    order: OrderRequest = {
        "coin": "ETH",
        "is_buy": True,
        "sz": 1.0,
        "limit_px": 2000.0,
        "order_type": {"limit": {"tif": "Gtc"}},
        "reduce_only": False,
    }

    with patch("hyperliquid.exchange.sign_l1_action") as sign, patch.object(exchange, "_post_action") as post:
        exchange.bulk_orders([order], builder)
        action = post.call_args.args[0]
        assert action["builder"] == {"b": original["b"].lower(), "f": original["f"]}
        assert sign.call_args.args[1] == action
        assert builder == original
