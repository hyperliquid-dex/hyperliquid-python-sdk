"""Hyperliquid signing digests, computed exactly as hyperliquid-python-sdk does.

Kept dependency-light (msgpack + eth-account + eth-utils, the SDK's own dependencies) so this
module can be dropped into the SDK unchanged.
"""

from __future__ import annotations

from typing import Any

from eth_account.messages import _hash_eip191_message, encode_typed_data

from hyperliquid.utils.signing import action_hash as _sdk_action_hash

EIP712_DOMAIN_TYPES = [
    {"name": "name", "type": "string"},
    {"name": "version", "type": "string"},
    {"name": "chainId", "type": "uint256"},
    {"name": "verifyingContract", "type": "address"},
]

L1_DOMAIN = {
    "chainId": 1337,
    "name": "Exchange",
    "verifyingContract": "0x0000000000000000000000000000000000000000",
    "version": "1",
}

AGENT_TYPES = [
    {"name": "source", "type": "string"},
    {"name": "connectionId", "type": "bytes32"},
]


def action_hash(action: Any, vault_address: str | None, nonce: int, expires_after: int | None) -> bytes:
    """The SDK's own L1 action hash (single source of truth)."""
    digest: bytes = _sdk_action_hash(action, vault_address, nonce, expires_after)
    return digest


def l1_typed_data(connection_id: bytes, is_mainnet: bool) -> dict[str, Any]:
    return {
        "domain": dict(L1_DOMAIN),
        "types": {"Agent": AGENT_TYPES, "EIP712Domain": EIP712_DOMAIN_TYPES},
        "primaryType": "Agent",
        "message": {"source": "a" if is_mainnet else "b", "connectionId": connection_id},
    }


def user_signed_typed_data(
    primary_type: str, payload_types: list[dict[str, Any]], message: dict[str, Any]
) -> dict[str, Any]:
    return {
        "domain": {
            "name": "HyperliquidSignTransaction",
            "version": "1",
            "chainId": int(message["signatureChainId"], 16),
            "verifyingContract": "0x0000000000000000000000000000000000000000",
        },
        "types": {primary_type: payload_types, "EIP712Domain": EIP712_DOMAIN_TYPES},
        "primaryType": primary_type,
        "message": message,
    }


def typed_data_digest(typed_data: dict[str, Any]) -> bytes:
    """The 32-byte EIP-712 digest a wallet actually signs."""
    return _hash_eip191_message(encode_typed_data(full_message=typed_data))


def multi_sig_l1_envelope(action: Any, multi_sig_user: str, outer_signer: str) -> list[Any]:
    """What each authorized user signs (as an L1 action) for a multi-sig L1 action."""
    return [multi_sig_user.lower(), outer_signer.lower(), action]


def strip_type(action: dict[str, Any]) -> dict[str, Any]:
    out = dict(action)
    out.pop("type", None)
    return out
