# Show what a signature does, in plain words, before anyone signs it.
#
# Hyperliquid L1 actions are signed as an EIP-712 "Agent" message whose only content is a hash
# (connectionId). A wallet that only sees that hash cannot tell an order from a transfer.
# clear_sign recomputes the hash from the action the app says it is signing, and only marks the
# request verified when they match.
import json

from hyperliquid.info import Info
from hyperliquid.utils import constants
from hyperliquid.utils.clear_sign import Meta, explain_request
from hyperliquid.utils.signing import action_hash, construct_phantom_agent, get_timestamp_ms, l1_payload


def main():
    info = Info(constants.MAINNET_API_URL, skip_ws=True)
    meta = Meta.from_info(info)

    # What an app would build for "buy 0.01 BTC at $97,000"
    action = {
        "type": "order",
        "orders": [{"a": 0, "b": True, "p": "97000", "s": "0.01", "r": False, "t": {"limit": {"tif": "Gtc"}}}],
        "grouping": "na",
    }
    nonce = get_timestamp_ms()

    # What the wallet is asked to sign (eth_signTypedData_v4)
    typed = l1_payload(construct_phantom_agent(action_hash(action, None, nonce, None), True))
    typed = json.loads(json.dumps(typed, default=lambda b: "0x" + b.hex()))

    # The app also passes the action and nonce, so the wallet can check them against the hash
    context = {"action": action, "nonce": nonce, "vaultAddress": None, "expiresAfter": None}
    print(explain_request(typed, context, meta=meta).text())

    # Same request with no context: flagged as a blind signature
    print()
    print(explain_request(typed, None, meta=meta).text())

    # An app that lies about the size is caught
    print()
    lie = json.loads(json.dumps(context))
    lie["action"]["orders"][0]["s"] = "0.001"
    print(explain_request(typed, lie, meta=meta).text())


if __name__ == "__main__":
    main()
