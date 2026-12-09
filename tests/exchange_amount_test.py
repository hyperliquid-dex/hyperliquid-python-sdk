import eth_account
import pytest

from hyperliquid.exchange import Exchange
from hyperliquid.utils.constants import TESTNET_API_URL


@pytest.fixture
def exchange():
    # Throwaway key generated for this test only; no network calls are made.
    wallet = eth_account.Account.create()
    ex = Exchange(wallet, TESTNET_API_URL, meta={"universe": []}, spot_meta={"universe": [], "tokens": []})
    ex.posted = []
    ex.post = lambda url, payload: ex.posted.append(payload)
    return ex


@pytest.mark.parametrize(
    "call",
    [
        lambda ex, amt: ex.usd_transfer(amt, "0x0000000000000000000000000000000000000001"),
        lambda ex, amt: ex.spot_transfer(amt, "0x0000000000000000000000000000000000000001", "PURR:0xc4bf"),
        lambda ex, amt: ex.withdraw_from_bridge(amt, "0x0000000000000000000000000000000000000001"),
        lambda ex, amt: ex.usd_class_transfer(amt, True),
        lambda ex, amt: ex.send_asset("0x0000000000000000000000000000000000000001", "", "spot", "USDC", amt),
        lambda ex, amt: ex.sub_account_spot_transfer(
            "0x0000000000000000000000000000000000000001", True, "PURR:0xc4bf", amt
        ),
    ],
)
def test_small_amounts_are_sent_as_plain_decimal_strings(exchange, call):
    call(exchange, 0.00005)
    assert exchange.posted[-1]["action"]["amount"] == "0.00005"


def test_amount_formatting_is_unchanged_for_regular_values(exchange):
    exchange.usd_transfer(1.5, "0x0000000000000000000000000000000000000001")
    exchange.usd_transfer(100, "0x0000000000000000000000000000000000000001")
    assert [p["action"]["amount"] for p in exchange.posted] == ["1.5", "100"]


def test_register_hyperliquidity_uses_plain_decimal_strings(exchange):
    exchange.spot_deploy_register_hyperliquidity(0, 0.00001, 1000000.0, 10, None)
    register = exchange.posted[-1]["action"]["registerHyperliquidity"]
    assert register["startPx"] == "0.00001"
    assert register["orderSz"] == "1000000.0"
