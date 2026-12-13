from types import SimpleNamespace

from hyperliquid.exchange import Exchange


def _exchange(asset: int, sz_decimals: int) -> Exchange:
    exchange = Exchange.__new__(Exchange)
    exchange.info = SimpleNamespace(
        name_to_coin={"BTC": "BTC"},
        coin_to_asset={"BTC": asset},
        asset_to_sz_decimals={asset: sz_decimals},
    )
    return exchange


def test_slippage_price_keeps_integer_prices_above_100k():
    exchange = _exchange(0, 5)
    assert exchange._slippage_price("BTC", True, 0, 100001) == 100001
    assert exchange._slippage_price("BTC", False, 0, 123456) == 123456
    # 100001 * 1.05 = 105001.05. Five significant figures collapses that to 105000.
    assert exchange._slippage_price("BTC", True, 0.05, 100001) == 105001


def test_slippage_price_still_limits_significant_figures_at_or_below_100k():
    exchange = _exchange(0, 5)
    assert exchange._slippage_price("BTC", True, 0, 1234.567) == 1234.6
    assert exchange._slippage_price("BTC", True, 0, 100000) == 100000
