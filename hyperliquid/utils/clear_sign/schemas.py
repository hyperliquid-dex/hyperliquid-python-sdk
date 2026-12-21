"""Canonical EIP-712 field lists for every user-signed Hyperliquid action.

Mirrors hyperliquid-python-sdk's *_SIGN_TYPES. A wallet must refuse a user-signed request whose
types differ from these: extra or reordered fields change what the signature means.
"""

from typing import Any

from .action_schemas import SPEC_USER_SIGNED

S = "string"

USER_SIGNED_SCHEMAS: dict[str, list[dict[str, Any]]] = {
    "HyperliquidTransaction:UsdSend": [
        {"name": "hyperliquidChain", "type": S},
        {"name": "destination", "type": S},
        {"name": "amount", "type": S},
        {"name": "time", "type": "uint64"},
    ],
    "HyperliquidTransaction:SpotSend": [
        {"name": "hyperliquidChain", "type": S},
        {"name": "destination", "type": S},
        {"name": "token", "type": S},
        {"name": "amount", "type": S},
        {"name": "time", "type": "uint64"},
    ],
    "HyperliquidTransaction:Withdraw": [
        {"name": "hyperliquidChain", "type": S},
        {"name": "destination", "type": S},
        {"name": "amount", "type": S},
        {"name": "time", "type": "uint64"},
    ],
    "HyperliquidTransaction:UsdClassTransfer": [
        {"name": "hyperliquidChain", "type": S},
        {"name": "amount", "type": S},
        {"name": "toPerp", "type": "bool"},
        {"name": "nonce", "type": "uint64"},
    ],
    "HyperliquidTransaction:SendAsset": [
        {"name": "hyperliquidChain", "type": S},
        {"name": "destination", "type": S},
        {"name": "sourceDex", "type": S},
        {"name": "destinationDex", "type": S},
        {"name": "token", "type": S},
        {"name": "amount", "type": S},
        {"name": "fromSubAccount", "type": S},
        {"name": "nonce", "type": "uint64"},
    ],
    "HyperliquidTransaction:UserDexAbstraction": [
        {"name": "hyperliquidChain", "type": S},
        {"name": "user", "type": "address"},
        {"name": "enabled", "type": "bool"},
        {"name": "nonce", "type": "uint64"},
    ],
    "HyperliquidTransaction:UserSetAbstraction": [
        {"name": "hyperliquidChain", "type": S},
        {"name": "user", "type": "address"},
        {"name": "abstraction", "type": S},
        {"name": "nonce", "type": "uint64"},
    ],
    "HyperliquidTransaction:TokenDelegate": [
        {"name": "hyperliquidChain", "type": S},
        {"name": "validator", "type": "address"},
        {"name": "wei", "type": "uint64"},
        {"name": "isUndelegate", "type": "bool"},
        {"name": "nonce", "type": "uint64"},
    ],
    "HyperliquidTransaction:ConvertToMultiSigUser": [
        {"name": "hyperliquidChain", "type": S},
        {"name": "signers", "type": S},
        {"name": "nonce", "type": "uint64"},
    ],
    "HyperliquidTransaction:SendMultiSig": [
        {"name": "hyperliquidChain", "type": S},
        {"name": "multiSigActionHash", "type": "bytes32"},
        {"name": "nonce", "type": "uint64"},
    ],
    "HyperliquidTransaction:ApproveAgent": [
        {"name": "hyperliquidChain", "type": S},
        {"name": "agentAddress", "type": "address"},
        {"name": "agentName", "type": S},
        {"name": "nonce", "type": "uint64"},
    ],
    "HyperliquidTransaction:ApproveBuilderFee": [
        {"name": "hyperliquidChain", "type": S},
        {"name": "maxFeeRate", "type": S},
        {"name": "builder", "type": "address"},
        {"name": "nonce", "type": "uint64"},
    ],
}

# action "type" on the wire -> EIP-712 primary type
ACTION_TO_PRIMARY = {
    "usdSend": "HyperliquidTransaction:UsdSend",
    "spotSend": "HyperliquidTransaction:SpotSend",
    "withdraw3": "HyperliquidTransaction:Withdraw",
    "usdClassTransfer": "HyperliquidTransaction:UsdClassTransfer",
    "sendAsset": "HyperliquidTransaction:SendAsset",
    "userDexAbstraction": "HyperliquidTransaction:UserDexAbstraction",
    "userSetAbstraction": "HyperliquidTransaction:UserSetAbstraction",
    "tokenDelegate": "HyperliquidTransaction:TokenDelegate",
    "convertToMultiSigUser": "HyperliquidTransaction:ConvertToMultiSigUser",
    "multiSig": "HyperliquidTransaction:SendMultiSig",
    "approveAgent": "HyperliquidTransaction:ApproveAgent",
    "approveBuilderFee": "HyperliquidTransaction:ApproveBuilderFee",
    # not produced by the official SDK; field lists come from spec/actions.json (see tools/build_spec.py)
    "cDeposit": "HyperliquidTransaction:CDeposit",
    "cWithdraw": "HyperliquidTransaction:CWithdraw",
    "linkStakingUser": "HyperliquidTransaction:LinkStakingUser",
    "sendToEvmWithData": "HyperliquidTransaction:SendToEvmWithData",
    "stakingLinkDisableTradingUser": "HyperliquidTransaction:StakingLinkDisableTradingUser",
    "userPortfolioMargin": "HyperliquidTransaction:UserPortfolioMargin",
}
for _primary, _fields in SPEC_USER_SIGNED.items():
    USER_SIGNED_SCHEMAS.setdefault(_primary, _fields)
PRIMARY_TO_ACTION = {v: k for k, v in ACTION_TO_PRIMARY.items()}

MULTI_SIG_EXTRA_FIELDS = [
    {"name": "payloadMultiSigUser", "type": "address"},
    {"name": "outerSigner", "type": "address"},
]


def with_multi_sig_fields(fields: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The SDK inserts payloadMultiSigUser/outerSigner right after hyperliquidChain."""
    out = []
    for f in fields:
        out.append(f)
        if f["name"] == "hyperliquidChain":
            out.extend(MULTI_SIG_EXTRA_FIELDS)
    return out
