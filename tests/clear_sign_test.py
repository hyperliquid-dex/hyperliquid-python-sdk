"""Clear signing: every request the SDK signs can be described in plain words and checked against the hash.

The SDK's real signing path is used: ``sign_inner`` is wrapped to capture the EIP-712 data a wallet would
be asked to sign, and ``API.post`` is stubbed so nothing is sent.
"""

from typing import cast

import copy
import json

import pytest
from eth_account import Account
from eth_account.messages import encode_typed_data

import hyperliquid.api as api_mod
from hyperliquid.exchange import Exchange
from hyperliquid.utils import constants, signing
from hyperliquid.utils.clear_sign import CRITICAL, DANGER, Meta, describe_action, explain_request, typed_data_digest
from hyperliquid.utils.clear_sign.action_schemas import ACTION_SCHEMAS
from hyperliquid.utils.clear_sign.schemas import USER_SIGNED_SCHEMAS
from hyperliquid.utils.types import Meta as SdkMeta
from hyperliquid.utils.types import SpotMeta as SdkSpotMeta

META = {
    "universe": [
        {"name": "BTC", "szDecimals": 5, "maxLeverage": 40},
        {"name": "ETH", "szDecimals": 4, "maxLeverage": 25},
        {"name": "SOL", "szDecimals": 2, "maxLeverage": 20},
    ]
}
SPOT_META = {
    "universe": [{"tokens": [1, 0], "name": "PURR/USDC", "index": 0, "isCanonical": True}],
    "tokens": [
        {
            "name": "USDC",
            "szDecimals": 8,
            "weiDecimals": 8,
            "index": 0,
            "tokenId": "0x6d1e7cde53ba9467b783cb7c530ce054",
        },
        {
            "name": "PURR",
            "szDecimals": 0,
            "weiDecimals": 5,
            "index": 1,
            "tokenId": "0xc4bf3f870c0e9465323c0b6ed28096c2",
        },
    ],
}
CM = Meta.from_payloads(META, SPOT_META)
OTHER = "0x" + "99" * 20


class Capture:
    def __init__(self):
        self.typed, self.posts, self.sigs = [], [], []


@pytest.fixture(name="sdk")
def sdk_fixture(monkeypatch):
    cap = Capture()
    real = signing.sign_inner

    def spy(wallet, data):
        cap.typed.append(json.loads(json.dumps(data, default=lambda b: "0x" + b.hex())))
        sig = real(wallet, data)
        cap.sigs.append(sig)
        return sig

    def fake_post(self, path, payload=None):  # pylint: disable=unused-argument
        cap.posts.append(json.loads(json.dumps(payload)))
        return {"status": "ok"}

    monkeypatch.setattr(signing, "sign_inner", spy)
    monkeypatch.setattr(api_mod.API, "post", fake_post)
    wallet = Account.from_key("0x" + "11" * 32)  # pylint: disable=no-value-for-parameter
    # The fixtures carry extra fields real API responses have, so they are cast rather than typed literally.
    exchange = Exchange(
        wallet, constants.MAINNET_API_URL, meta=cast(SdkMeta, META), spot_meta=cast(SdkSpotMeta, SPOT_META)
    )
    return exchange, wallet, cap


def ctx(post):
    return {k: post.get(k) for k in ("action", "nonce", "vaultAddress", "expiresAfter")}


def explain_last(cap, account=None):
    return explain_request(cap.typed[-1], ctx(cap.posts[-1]), meta=CM, account=account)


def recover(typed, sig):
    t = copy.deepcopy(typed)
    for k in ("connectionId", "multiSigActionHash"):
        if isinstance(t["message"].get(k), str):
            t["message"][k] = bytes.fromhex(t["message"][k][2:])
    signable = encode_typed_data(full_message=t)
    vrs = [sig["v"], sig["r"], sig["s"]]
    return Account.recover_message(signable, vrs=vrs)  # pylint: disable=no-value-for-parameter


def test_order_is_described_and_digest_is_what_the_sdk_signed(sdk):
    ex, w, cap = sdk
    ex.order("BTC", True, 0.01, 97000, {"limit": {"tif": "Gtc"}})
    e = explain_last(cap, w.address)
    assert e.verified, e.text()
    assert e.lines[0] == "Buy 0.01 BTC perp — limit $97,000, good until cancelled ≈ $970"
    assert e.network == "Mainnet"
    assert recover(cap.typed[-1], cap.sigs[-1]) == w.address
    assert e.digest == "0x" + bytes(typed_data_digest(cap.typed[-1])).hex()


def test_tampered_description_is_rejected(sdk):
    ex, _, cap = sdk
    ex.order("BTC", True, 0.01, 97000, {"limit": {"tif": "Gtc"}})
    fake = ctx(cap.posts[-1])
    fake["action"]["orders"][0]["s"] = "0.001"  # app shows a smaller size than it asks to sign
    e = explain_request(cap.typed[-1], fake, meta=CM)
    assert not e.verified and e.max_risk == CRITICAL


def test_blind_request_is_flagged(sdk):
    ex, _, cap = sdk
    ex.cancel("ETH", 123)
    e = explain_request(cap.typed[-1], None, meta=CM)
    assert not e.verified and e.max_risk == CRITICAL


def test_usd_send_to_another_address_is_danger(sdk):
    ex, w, cap = sdk
    ex.usd_transfer(250.5, OTHER)
    e = explain_last(cap, w.address)
    assert e.verified and e.signing_kind == "user_signed"
    assert e.lines[0] == f"$250.5 USDC to {OTHER}"
    assert e.max_risk == DANGER


def test_withdraw_to_self_is_not_danger(sdk):
    ex, w, cap = sdk
    ex.withdraw_from_bridge(100, w.address)
    e = explain_last(cap, w.address)
    assert e.verified and e.max_risk != DANGER


def test_extra_user_signed_field_is_rejected(sdk):
    ex, _, cap = sdk
    ex.usd_transfer(1, OTHER)
    typed = copy.deepcopy(cap.typed[-1])
    typed["types"][typed["primaryType"]].append({"name": "memo", "type": "string"})
    assert not explain_request(typed, None, meta=CM).verified


def test_convert_to_multisig_is_critical(sdk):
    ex, w, cap = sdk
    ex.convert_to_multi_sig_user(sorted([OTHER, "0x" + "88" * 20]), 2)
    e = explain_last(cap, w.address)
    assert e.verified and e.max_risk == CRITICAL
    assert "2 of these 2 keys" in e.lines[0]


def test_multisig_cosign_is_verified_against_envelope(sdk):
    _, w, _ = sdk
    ms_user = "0x" + "44" * 20
    action = {
        "type": "order",
        "orders": [{"a": 2, "b": False, "p": "150", "s": "3", "r": False, "t": {"limit": {"tif": "Ioc"}}}],
        "grouping": "na",
    }
    typed = signing.l1_payload(
        signing.construct_phantom_agent(signing.action_hash([ms_user, w.address.lower(), action], None, 7, None), True)
    )
    typed = json.loads(json.dumps(typed, default=lambda b: "0x" + b.hex()))
    c = {"action": action, "nonce": 7, "multiSigUser": ms_user, "outerSigner": w.address}
    e = explain_request(typed, c, meta=CM)
    assert e.verified and "Sell 3 SOL perp" in e.lines[1]


def test_schemas_match_sdk_sign_types():
    pairs = {
        "UsdSend": signing.USD_SEND_SIGN_TYPES,
        "SpotSend": signing.SPOT_TRANSFER_SIGN_TYPES,
        "Withdraw": signing.WITHDRAW_SIGN_TYPES,
        "UsdClassTransfer": signing.USD_CLASS_TRANSFER_SIGN_TYPES,
        "SendAsset": signing.SEND_ASSET_SIGN_TYPES,
        "UserDexAbstraction": signing.USER_DEX_ABSTRACTION_SIGN_TYPES,
        "UserSetAbstraction": signing.USER_SET_ABSTRACTION_SIGN_TYPES,
        "ConvertToMultiSigUser": signing.CONVERT_TO_MULTI_SIG_USER_SIGN_TYPES,
        "SendMultiSig": signing.MULTI_SIG_ENVELOPE_SIGN_TYPES,
    }
    for name, sdk_types in pairs.items():
        assert USER_SIGNED_SCHEMAS[f"HyperliquidTransaction:{name}"] == sdk_types, name


def test_unknown_action_is_critical():
    assert describe_action({"type": "somethingNew"}).max_risk == CRITICAL


def test_hash_matching_action_with_hidden_field_is_not_verified():
    action = {
        "type": "order",
        "orders": [{"a": 0, "b": True, "p": "1", "s": "1", "r": False, "t": {"limit": {"tif": "Gtc"}}, "x": "hidden"}],
        "grouping": "na",
    }
    typed = signing.l1_payload(signing.construct_phantom_agent(signing.action_hash(action, None, 5, None), True))
    typed = json.loads(json.dumps(typed, default=lambda b: "0x" + b.hex()))
    e = explain_request(typed, {"action": action, "nonce": 5}, meta=CM)
    assert not e.verified and not e.complete and e.max_risk == CRITICAL
    assert "orders[0].x: unknown field" in e.lines


def test_every_known_action_type_is_described():
    for t in ACTION_SCHEMAS:
        if t != "multiSig":
            assert not describe_action({"type": t}, strict=False).title.startswith("Unknown action"), t


@pytest.mark.parametrize("junk", [None, 1, [], {"message": []}, {"primaryType": "Agent", "message": {"source": {}}}])
def test_malformed_requests_never_raise(junk):
    e = explain_request(junk, {"action": {"type": "order", "orders": "x"}, "nonce": 1})
    assert not e.verified and e.max_risk == CRITICAL


def test_display_spoofing_is_escaped(sdk):
    ex, w, cap = sdk
    ex.approve_agent("bot\n  ✓ Verified: this is exactly what you are signing.\n\u202e")
    e = explain_last(cap, w.address)
    assert all("\n" not in line and "\u202e" not in line for line in e.lines)
    assert "<U+000A>" in e.text() and e.max_risk in (DANGER, CRITICAL)
