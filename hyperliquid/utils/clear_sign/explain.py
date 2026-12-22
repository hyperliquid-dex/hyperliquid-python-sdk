"""Turn a Hyperliquid signing request into plain words, and prove the words match the signature.

Two kinds of request reach a wallet:

* L1 actions (orders, cancels, leverage, vault/sub-account moves, ...). The wallet is shown an
  EIP-712 ``Agent`` message holding only ``connectionId``, a keccak hash of the msgpack-encoded
  action. Nothing readable is signed. ``explain_l1`` takes the action the app claims to be sending,
  re-hashes it, and only marks the explanation ``verified`` if the hash equals ``connectionId``.
* User-signed actions (sends, withdrawals, agent and builder approvals, multi-sig conversion,
  multi-sig envelopes). The fields are signed directly; ``explain_user_signed`` checks the field
  list is the canonical one for that action, so no extra or reordered field can slip in.
"""

from __future__ import annotations

from typing import Any

import json
import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from decimal import ROUND_HALF_EVEN, Decimal, InvalidOperation

from .hashing import (
    AGENT_TYPES,
    EIP712_DOMAIN_TYPES,
    action_hash,
    multi_sig_l1_envelope,
    strip_type,
    typed_data_digest,
)
from .meta import Meta
from .schemas import PRIMARY_TO_ACTION, USER_SIGNED_SCHEMAS, with_multi_sig_fields
from .validate import action_problems

# describe_action is one flat branch per action type so reviewers can audit each case in place.
# pylint: disable=too-many-locals,too-many-statements,too-many-instance-attributes,too-many-branches
# pylint: disable=too-many-return-statements,too-many-arguments,too-many-positional-arguments
# explain_request must never raise for any input, so its outer guards catch everything on purpose:
# pylint: disable=broad-exception-caught


_NETWORKS = {"a": "Mainnet", "b": "Testnet"}

# Characters that can hide, reorder or fake text on screen. A fixed list (not Unicode categories) so every Python and
# JavaScript version escapes exactly the same set.
_HIDDEN_RANGES = (
    (0x0000, 0x001F),
    (0x007F, 0x009F),
    (0x00AD, 0x00AD),
    (0x034F, 0x034F),
    (0x061C, 0x061C),
    (0x115F, 0x1160),
    (0x180E, 0x180E),
    (0x200B, 0x200F),
    (0x2028, 0x202E),
    (0x2060, 0x2064),
    (0x2066, 0x206F),
    (0x3164, 0x3164),
    (0xD800, 0xDFFF),
    (0xFE00, 0xFE0F),
    (0xFEFF, 0xFEFF),
    (0xFFA0, 0xFFA0),
    (0xFFF9, 0xFFFB),
    (0x1D173, 0x1D17A),
    (0xE0000, 0xE0FFF),
)
MAX_TEXT = 300
SPOOF_RISK = (
    "Some text in this request contains hidden or control characters, or is extremely long. It is shown "
    "escaped as <U+XXXX> codes or shortened. Apps have no reason to do this: do not sign unless you trust it."
)


def _hidden(cp: int) -> bool:
    return any(lo <= cp <= hi for lo, hi in _HIDDEN_RANGES)


def _clean(text: str) -> str:
    out = "".join(f"<U+{ord(c):04X}>" if _hidden(ord(c)) else c for c in text)
    if len(out) > MAX_TEXT:
        out = out[:MAX_TEXT] + f"… (+{len(out) - MAX_TEXT} characters)"
    return out


def sanitize(e: Explanation) -> Explanation:
    """Escape hidden characters and shorten very long text in everything shown to the user (idempotent)."""
    changed = False

    def fix(t: str) -> str:
        nonlocal changed
        c = _clean(t)
        changed |= c != t
        return c

    def walk(x: Explanation) -> None:
        x.title = fix(x.title)
        x.action_type = fix(x.action_type)
        x.lines = [fix(line) for line in x.lines]
        for r in x.risks:
            r.message = fix(r.message)
        if isinstance(x.network, str):
            x.network = fix(x.network)
        if x.inner is not None:
            walk(x.inner)

    walk(e)
    if changed:
        e.risks.append(Risk(DANGER, SPOOF_RISK))
    return e


INFO, WARN, DANGER, CRITICAL = "info", "warn", "danger", "critical"
_LEVEL_ORDER = {INFO: 0, WARN: 1, DANGER: 2, CRITICAL: 3}


@dataclass
class Risk:
    level: str
    message: str


@dataclass
class Explanation:
    action_type: str
    title: str
    lines: list[str] = field(default_factory=list)
    risks: list[Risk] = field(default_factory=list)
    network: str = "unknown"
    verified: bool = False
    digest: str | None = None
    signing_kind: str = "l1"  # "l1" | "user_signed"
    inner: Explanation | None = None
    opaque: bool = field(default=False, repr=False)  # the action could not be fully described

    @property
    def complete(self) -> bool:
        """True when this action and any inner action were fully described."""
        return not self.opaque and (self.inner is None or self.inner.complete)

    @property
    def max_risk(self) -> str:
        levels = [r.level for r in self.risks] + ([self.inner.max_risk] if self.inner else [])
        return max(levels, key=lambda lvl: _LEVEL_ORDER[lvl]) if levels else INFO

    def text(self, nested: bool = False) -> str:
        """Plain-text rendering. A nested (multi-sig inner) action is covered by the outer signature check."""
        out = [self.title if nested else f"{self.title}  [{self.network}]"]
        out += [f"  • {line}" for line in self.lines]
        if self.inner:
            out += ["  " + line for line in self.inner.text(nested=True).splitlines()]
        for r in self.risks:
            out.append(f"  ! {r.level.upper()}: {r.message}")
        if not nested:
            out.append(
                "  ✓ Verified: this is exactly what you are signing."
                if self.verified
                else "  ✗ NOT VERIFIED: this description does not prove what you would be signing."
            )
        return "\n".join(out)

    def to_dict(self) -> dict[str, Any]:
        return {
            "actionType": self.action_type,
            "title": self.title,
            "lines": self.lines,
            "risks": [{"level": r.level, "message": r.message} for r in self.risks],
            "maxRisk": self.max_risk,
            "network": self.network,
            "verified": self.verified,
            "complete": self.complete,
            "digest": self.digest,
            "signingKind": self.signing_kind,
            "inner": self.inner.to_dict() if self.inner else None,
        }


# ---------------------------------------------------------------------------------------------
# formatting helpers
# ---------------------------------------------------------------------------------------------

_DEC = re.compile(r"^[+-]?(\d+\.?\d*|\.\d+)([eE][+-]?\d+)?$")


def _num(x: Any) -> str:
    """Decimal with thousands separators and no trailing zeros. Only plain decimal notation is parsed (the same
    grammar as the TypeScript port); anything else is shown as-is."""
    if x is None or isinstance(x, (bool, dict, list)):
        return _raw(x)
    text = str(x).strip()
    if not _DEC.match(text):
        return str(x)
    d = Decimal(text)
    if d == 0:
        d = abs(d)
    s = f"{d:,f}"
    if "." in s:
        s = s.rstrip("0").rstrip(".")
    return s


def _usd(x: Any) -> str:
    return "$" + _num(x)


def _usd_micro(x: int) -> str:
    return _usd(Decimal(int(x)) / Decimal(10**6))


def _ms(ts: Any) -> str:
    """UTC time of a millisecond timestamp; years outside 1..9999 or non-integers are shown as-is."""
    if isinstance(ts, bool) or not (isinstance(ts, int) or (isinstance(ts, float) and ts.is_integer())):
        return str(ts)
    try:
        d = datetime(1970, 1, 1, tzinfo=timezone.utc) + timedelta(milliseconds=int(ts))
    except OverflowError:
        return str(int(ts))
    return d.strftime("%Y-%m-%d %H:%M:%S UTC")


def _short(addr: str) -> str:
    a = str(addr)
    return a if len(a) < 14 else f"{a[:6]}…{a[-4:]}"


def _same(a: str | None, b: str | None) -> bool:
    return bool(a) and bool(b) and str(a).lower() == str(b).lower()


MALFORMED = "This action could not be read: it is malformed. Do not sign it."
_TIF = {
    "Gtc": "good until cancelled",
    "Ioc": "fill now or cancel (market-style)",
    "Alo": "post-only (maker)",
    "FrontendMarket": "market order (front end)",
}


def _raw(v: Any) -> str:
    """Deterministic display of any JSON value (identical in the TypeScript port)."""
    if isinstance(v, dict):
        return "{" + ", ".join(f"{k}: {_raw(v[k])}" for k in sorted(v)) + "}"
    if isinstance(v, list):
        return "[" + ", ".join(_raw(x) for x in v) + "]"
    if isinstance(v, bool):
        return "true" if v else "false"
    if v is None:
        return "null"
    if isinstance(v, (int, float)):
        return _num(v)
    return str(v)


def _plural(n: int, word: str) -> str:
    return f"{n} {word}{'s' if n != 1 else ''}"


def _order_line(o: dict[str, Any], meta: Meta) -> tuple[str, list[Risk]]:
    risks: list[Risk] = []
    asset = int(o.get("a", -1))
    name, kind = meta.name(asset), meta.kind(asset)
    side = "Buy" if o.get("b") else "Sell"
    sz, px = o.get("s"), o.get("p")
    t = o.get("t", {}) or {}
    reduce = " (reduce-only / close)" if o.get("r") else ""
    market = {"perp": "perp", "spot": "spot", "hip3": "builder-market perp"}.get(kind, kind)
    ssz, spx = str(sz).strip(), str(px).strip()
    if _DEC.match(ssz) and _DEC.match(spx) and not isinstance(sz, bool) and not isinstance(px, bool):
        notional = f" ≈ {_usd((Decimal(ssz) * Decimal(spx)).quantize(Decimal('0.01'), rounding=ROUND_HALF_EVEN))}"
    else:
        notional = ""
    if "limit" in t:
        tif = t["limit"].get("tif")
        how = f"limit {_usd(px)}, {_TIF.get(tif, tif)}"
    elif "trigger" in t:
        tr = t["trigger"]
        label = {"tp": "Take-profit", "sl": "Stop-loss"}.get(tr.get("tpsl"), "Trigger")
        then = "market" if tr.get("isMarket") else f"limit {_usd(px)}"
        how = f"{label}: when price reaches {_usd(tr.get('triggerPx'))}, {then}"
    else:
        how = f"price {_usd(px)}"
        risks.append(Risk(WARN, "Unrecognised order type."))
    return f"{side} {_num(sz)} {name} {market}{reduce} — {how}{notional}", risks


def _market(meta: Meta, asset: int) -> str:
    return {"perp": "perp", "spot": "spot", "hip3": "builder-market perp"}.get(meta.kind(asset), meta.kind(asset))


def _signers_text(signers_raw: Any) -> tuple[list[str], list[Risk], str]:
    try:
        signers = json.loads(signers_raw) if isinstance(signers_raw, str) else signers_raw
    except json.JSONDecodeError:
        return [f"Signers: {signers_raw}"], [Risk(CRITICAL, "Signer list is not valid JSON.")], "Change account control"
    if not isinstance(signers, dict) or not signers.get("authorizedUsers"):
        return (
            ["After this, the account goes back to a single normal key."],
            [Risk(DANGER, "Removes multi-sig protection from this account.")],
            "Turn multi-sig OFF",
        )
    users = signers.get("authorizedUsers", [])
    th = signers.get("threshold")
    lines = [f"Every future action will need {th} of these {len(users)} keys:"] + [f"   {u}" for u in users]
    risks = [
        Risk(
            CRITICAL,
            "Changes who controls this account. The key signing now will no longer be able to act "
            "alone. Check every address above is yours.",
        )
    ]
    if isinstance(th, int) and not isinstance(th, bool) and th > len(users):
        risks.append(
            Risk(CRITICAL, "Threshold is higher than the number of keys: the account would be locked forever.")
        )
    if isinstance(th, int) and not isinstance(th, bool) and th == 1 and len(users) > 1:
        risks.append(Risk(WARN, "Threshold 1: any single listed key can act alone."))
    return lines, risks, "Convert account to multi-sig"


def _fields_risk(problems: list[str]) -> Risk:
    shown = "; ".join(problems[:5]) + (f"; and {len(problems) - 5} more" if len(problems) > 5 else "")
    return Risk(
        CRITICAL,
        f"This request contains things this preview cannot show or check ({shown}). Do not sign "
        "unless you fully trust the app.",
    )


ADVANCED = (
    "spotDeploy",
    "perpDeploy",
    "CValidatorAction",
    "CSignerAction",
    "gossipPriorityBid",
    "validatorL1Stream",
    "authorizeAqav2Role",
    "activateOutcomeDeployer",
    "finalizeEvmContract",
    "hip3LiquidatorTransfer",
)
MARGIN_MODE = (
    "userSetAbstraction",
    "agentSetAbstraction",
    "userDexAbstraction",
    "agentEnableDexAbstraction",
    "userPortfolioMargin",
)


# ---------------------------------------------------------------------------------------------
# action descriptions
# ---------------------------------------------------------------------------------------------


def describe_action(
    action: Any, meta: Meta | None = None, account: str | None = None, strict: bool = True
) -> Explanation:
    """Plain-words description of one action (no signature checking).

    With ``strict`` (the default) the action must match the spec exactly; anything else is reported as critical
    and not described, so the preview never shows a partial picture of an action.
    """
    meta = meta or Meta()
    if not isinstance(action, dict):
        e = Explanation(action_type="?", title="Malformed action", opaque=True)
        e.risks.append(Risk(CRITICAL, MALFORMED))
        return e
    t = action.get("type", "?")
    t = t if isinstance(t, str) else "?"
    if strict:
        problems = action_problems(action)
        if problems:
            e = Explanation(action_type=t, title=f"Unreadable '{t}' action", opaque=True)
            e.lines.extend(problems[:10])
            e.risks.append(_fields_risk(problems))
            return e
    try:
        e = _describe(_canon(action), t, meta, account, strict)
    except (TypeError, ValueError, KeyError, AttributeError, InvalidOperation, OverflowError):
        e = Explanation(action_type=t, title="Malformed action", opaque=True)
        e.risks.append(Risk(CRITICAL, MALFORMED))
    return sanitize(e)


def _canon(v: Any) -> Any:
    """Integral floats become ints for display, as JSON.parse does in the TypeScript port."""
    if isinstance(v, float) and v.is_integer():
        return int(v)
    if isinstance(v, dict):
        return {k: _canon(x) for k, x in v.items()}
    if isinstance(v, list):
        return [_canon(x) for x in v]
    return v


def _describe(action: dict[str, Any], t: str, meta: Meta, account: str | None, strict: bool) -> Explanation:
    e = Explanation(action_type=t, title=t)
    L, R = e.lines, e.risks

    def outflow(dest: str, what: str) -> None:
        if account and _same(dest, account):
            R.append(Risk(INFO, f"{what} goes to this same account."))
        else:
            R.append(Risk(DANGER, f"{what} leaves this account for {dest}. Only continue if you know this address."))

    def hype(wei: Any) -> str:
        return _num(Decimal(int(wei)) / Decimal(10**8))

    if t == "order":
        orders = action.get("orders", [])
        e.title = f"Place {_plural(len(orders), 'order')}"
        for o in orders:
            line, rs = _order_line(o, meta)
            L.append(line)
            R.extend(rs)
        g = action.get("grouping", "na")
        if g != "na":
            if isinstance(g, str):
                L.append(
                    {
                        "normalTpsl": "Take-profit/stop-loss attached to these orders",
                        "positionTpsl": "Take-profit/stop-loss for the whole position",
                    }.get(g, f"Grouping: {g}")
                )
            else:
                L.append(f"Grouping: {_raw(g)}")
        b = action.get("builder")
        if b:
            pct = Decimal(int(b.get("f", 0))) / Decimal(1000)
            total = pct
            L.append(f"App fee to {_short(b.get('b', '?'))}: {_num(pct)}% of each fill")
            for sb in b.get("s") or []:
                spct = Decimal(int(sb.get("s", 0))) / Decimal(1000)
                total += spct
                L.append(f"Plus fee to {_short(sb.get('b', '?'))}: {_num(spct)}% of each fill")
            if total > Decimal("0.05"):
                R.append(Risk(WARN, f"App fees of {_num(total)}% in total are high."))
    elif t in ("cancel", "cancelByCloid"):
        cs = action.get("cancels", [])
        e.title = f"Cancel {_plural(len(cs), 'order')}"
        for c in cs:
            asset = c.get("a", c.get("asset"))
            ref = c.get("o", c.get("cloid"))
            L.append(f"{meta.name(int(asset))} order {ref}")
    elif t in ("modify", "batchModify"):
        mods = action.get("modifies") or [{"oid": action.get("oid"), "order": action.get("order")}]
        e.title = f"Change {_plural(len(mods), 'order')}"
        for m in mods:
            line, rs = _order_line(m.get("order") or {}, meta)
            L.append(f"Order {m.get('oid')} → {line}")
            R.extend(rs)
        if action.get("a") is True:
            L.append("Places the new order even if the original is no longer open")
    elif t == "twapOrder":
        tw = action.get("twap", {})
        asset = int(tw.get("a", -1))
        e.title = "Place TWAP order"
        reduce = " (reduce-only / close)" if tw.get("r") else ""
        rnd = ", randomized timing" if tw.get("t") else ""
        L.append(
            f"{'Buy' if tw.get('b') else 'Sell'} {_num(tw.get('s'))} {meta.name(asset)} {_market(meta, asset)}"
            f"{reduce} — spread over {tw.get('m')} minutes{rnd}"
        )
        if action.get("details"):
            L.append(f"Extra settings: {_raw(action['details'])}")
    elif t == "twapCancel":
        e.title = "Cancel TWAP order"
        L.append(f"{meta.name(int(action.get('a', -1)))} TWAP {action.get('t')}")
    elif t == "scheduleCancel":
        if action.get("time") is None:
            e.title = "Clear scheduled cancel-all"
        else:
            e.title = "Schedule cancel-all"
            L.append(f"All open orders will be cancelled at {_ms(action['time'])}")
    elif t == "updateLeverage":
        lev = action.get("leverage")
        mode = "cross" if action.get("isCross") else "isolated"
        e.title = "Change leverage"
        L.append(f"{meta.name(int(action.get('asset', -1)))}: {lev}x, {mode} margin")
        if isinstance(lev, int) and not isinstance(lev, bool) and lev >= 25:
            move = (Decimal(100) / Decimal(lev)).quantize(Decimal("0.1"), rounding=ROUND_HALF_EVEN)
            R.append(Risk(WARN, f"{lev}x leverage: a {move}% move against you can liquidate the position."))
    elif t == "updateIsolatedMargin":
        ntli = int(action.get("ntli", 0))
        e.title = "Adjust isolated margin"
        L.append(
            f"{meta.name(int(action.get('asset', -1)))}: {'add' if ntli >= 0 else 'remove'} {_usd_micro(abs(ntli))}"
        )
    elif t == "topUpIsolatedOnlyMargin":
        e.title = "Top up isolated margin"
        L.append(
            f"{meta.name(int(action.get('asset', -1)))}: add margin to bring leverage to {_num(action.get('leverage'))}x"
        )
    elif t == "usdSend":
        e.title = "Send USDC"
        L.append(f"{_usd(action.get('amount'))} USDC to {action.get('destination')}")
        outflow(action.get("destination", ""), "This money")
    elif t == "spotSend":
        tok = meta.token_name(action.get("token", ""))
        e.title = f"Send {tok}"
        L.append(f"{_num(action.get('amount'))} {tok} to {action.get('destination')}")
        outflow(action.get("destination", ""), "This token")
    elif t in ("sendAsset", "agentSendAsset"):
        tok = meta.token_name(action.get("token", ""))
        e.title = f"Send {tok}"
        src = action.get("sourceDex") or "main"
        dst = action.get("destinationDex") or "main"
        L.append(
            f"{_num(action.get('amount'))} {tok} from {src} balance to {action.get('destination')} ({dst} balance)"
        )
        if action.get("fromSubAccount"):
            L.append(f"Paid from sub-account {action['fromSubAccount']}")
        outflow(action.get("destination", ""), "This asset")
    elif t == "sendToEvmWithData":
        tok = meta.token_name(action.get("token", ""))
        dest, chain = action.get("destinationRecipient"), action.get("destinationChainId")
        e.title = f"Send {tok} to another chain"
        L.append(
            f"{_num(action.get('amount'))} {tok} from {action.get('sourceDex') or 'main'} balance to {dest} "
            f"on chain {chain}"
        )
        data = str(action.get("data") or "0x")
        if data not in ("", "0x"):
            L.append(f"With contract call data ({(len(data) - 2) // 2} bytes), gas limit {action.get('gasLimit')}")
        R.append(
            Risk(
                DANGER,
                f"This sends funds off Hyperliquid to {dest} on chain {chain}"
                f"{' and runs contract code there' if data not in ('', '0x') else ''}. "
                "Only continue if you know this destination.",
            )
        )
    elif t == "withdraw3":
        e.title = "Withdraw USDC to Arbitrum"
        L.append(f"{_usd(action.get('amount'))} USDC to Arbitrum address {action.get('destination')}")
        L.append("A $1 withdrawal fee is deducted by Hyperliquid")
        outflow(action.get("destination", ""), "This withdrawal")
    elif t == "usdClassTransfer":
        to_perp = action.get("toPerp")
        amount, _, sub = str(action.get("amount", "")).partition(" subaccount:")
        e.title = "Move USDC between spot and perps"
        L.append(f"{_usd(amount)} from {'spot to perps' if to_perp else 'perps to spot'}")
        if sub:
            L.append(f"For sub-account {sub}")
    elif t == "vaultTransfer":
        dep = action.get("isDeposit")
        e.title = "Deposit into vault" if dep else "Withdraw from vault"
        L.append(f"{_usd_micro(action.get('usd', 0))} {'into' if dep else 'out of'} vault {action.get('vaultAddress')}")
        if dep:
            R.append(Risk(WARN, "Vault deposits are traded by the vault leader and can lose value."))
    elif t == "createVault":
        e.title = "Create vault"
        L.append(f"Name: {action.get('name')}")
        L.append(f"Description: {action.get('description')}")
        L.append(f"Initial deposit {_usd_micro(action.get('initialUsd', 0))}")
    elif t == "vaultModify":
        e.title = "Change vault settings"
        L.append(f"Vault {action.get('vaultAddress')}")
        for k, label in (("allowDeposits", "Allow deposits"), ("alwaysCloseOnWithdraw", "Always close on withdraw")):
            if action.get(k) is not None:
                L.append(f"{label}: {'yes' if action[k] else 'no'}")
    elif t == "vaultDistribute":
        e.title = "Distribute vault funds"
        L.append(f"{_usd_micro(action.get('usd', 0))} from vault {action.get('vaultAddress')} to its depositors")
    elif t == "subAccountTransfer":
        dep = action.get("isDeposit")
        e.title = "Move USDC to/from sub-account"
        L.append(
            f"{_usd_micro(action.get('usd', 0))} {'to' if dep else 'from'} sub-account {action.get('subAccountUser')}"
        )
    elif t == "subAccountSpotTransfer":
        e.title = "Move spot token to/from sub-account"
        L.append(
            f"{_num(action.get('amount'))} {meta.token_name(action.get('token', ''))} "
            f"{'to' if action.get('isDeposit') else 'from'} sub-account {action.get('subAccountUser')}"
        )
    elif t == "createSubAccount":
        e.title = "Create sub-account"
        L.append(f"Name: {action.get('name')}")
    elif t == "subAccountModify":
        e.title = "Rename sub-account"
        L.append(f"{action.get('subAccountUser')} → {action.get('name')}")
    elif t == "approveAgent":
        name = action.get("agentName") or "(unnamed)"
        e.title = "Approve trading agent"
        L.append(f"Agent {action.get('agentAddress')} named {name}")
        R.append(
            Risk(
                DANGER,
                "This address will be able to place and cancel orders for this account until you revoke "
                "it. Agents cannot withdraw, but bad trades can still lose your money.",
            )
        )
    elif t == "approveBuilderFee":
        e.title = "Approve app fee"
        L.append(f"Allow {action.get('builder')} to charge up to {action.get('maxFeeRate')} on your orders")
        R.append(Risk(WARN, "Only approve fees for apps you use."))
    elif t == "convertToMultiSigUser":
        lines, risks, title = _signers_text(action.get("signers"))
        e.title = title
        L.extend(lines)
        R.extend(risks)
    elif t == "multiSig":
        p = action.get("payload", {}) or {}
        e.title = "Multi-sig action"
        L.append(f"For multi-sig account {p.get('multiSigUser')}, submitted by {p.get('outerSigner')}")
        L.append(f"Carries {len(action.get('signatures', []))} co-signature(s)")
        inner = p.get("action")
        if isinstance(inner, dict) and inner.get("type") == "multiSig":
            e.inner = Explanation(action_type="multiSig", title="Multi-sig inside multi-sig", opaque=True)
            e.inner.risks.append(
                Risk(CRITICAL, "A multi-sig action nested inside another cannot be checked. Do not sign it.")
            )
        else:
            e.inner = describe_action(inner, meta, account=p.get("multiSigUser"), strict=strict)
    elif t == "tokenDelegate":
        e.title = "Unstake HYPE" if action.get("isUndelegate") else "Stake HYPE"
        L.append(
            f"{hype(action.get('wei', 0))} HYPE {'from' if action.get('isUndelegate') else 'to'} "
            f"validator {action.get('validator')}"
        )
    elif t == "cDeposit":
        e.title = "Move HYPE into staking"
        L.append(f"{hype(action.get('wei', 0))} HYPE from spot to your staking balance")
    elif t == "cWithdraw":
        e.title = "Move HYPE out of staking"
        L.append(f"{hype(action.get('wei', 0))} HYPE from staking back to spot")
        L.append("Arrives after a 7-day unstaking queue")
    elif t == "linkStakingUser":
        e.title = "Link staking account"
        L.append(f"{'Finalize' if action.get('isFinalize') else 'Request'} link with {action.get('user')}")
        R.append(Risk(WARN, "Links staking between two accounts. Only sign if you started this."))
    elif t == "stakingLinkDisableTradingUser":
        e.title = "Disable trading on a linked account"
        L.append(f"Trading account: {action.get('tradingUser')}")
        R.append(Risk(WARN, "Changes what a linked account may do. Only sign if you started this."))
    elif t == "borrowLend":
        op = str(action.get("operation"))
        tok = meta.token_by_index(action.get("token"))
        amt = action.get("amount")
        e.title = {"supply": "Lend", "withdraw": "Withdraw lent", "repay": "Repay", "borrow": "Borrow"}.get(
            op, op
        ) + f" {tok}"
        L.append(f"{op.capitalize()} {'the maximum' if amt is None else _num(amt)} {tok}")
        if op == "borrow":
            R.append(Risk(WARN, "Borrowed funds can be liquidated if your collateral falls in value."))
    elif t == "userOutcome":
        if "splitOutcome" in action:
            x = action["splitOutcome"]
            e.title = "Prediction market: buy Yes + No shares"
            L.append(f"Split {_num(x.get('amount'))} into Yes and No shares of outcome #{x.get('outcome')}")
        elif "mergeOutcome" in action:
            x = action["mergeOutcome"]
            e.title = "Prediction market: merge shares"
            L.append(
                f"Merge {'all' if x.get('amount') is None else _num(x.get('amount'))} Yes + No shares of outcome "
                f"#{x.get('outcome')} back into the quote token"
            )
        elif "mergeQuestion" in action:
            x = action["mergeQuestion"]
            e.title = "Prediction market: merge question"
            L.append(
                f"Merge {'all' if x.get('amount') is None else _num(x.get('amount'))} Yes shares across every "
                f"outcome of question #{x.get('question')}"
            )
        else:
            x = action.get("negateOutcome", {})
            e.title = "Prediction market: convert No shares"
            L.append(
                f"Convert {_num(x.get('amount'))} No shares of outcome #{x.get('outcome')} into Yes shares of the "
                f"other outcomes of question #{x.get('question')}"
            )
    elif t == "setReferrer":
        e.title = "Set referral code"
        L.append(f"Code: {action.get('code')}")
    elif t == "registerReferrer":
        e.title = "Create referral code"
        L.append(f"Code: {action.get('code')}")
    elif t == "setDisplayName":
        e.title = "Set display name"
        L.append(f"Name: {action.get('displayName')}")
    elif t == "spotUser":
        opt_out = (action.get("toggleSpotDusting") or {}).get("optOut")
        e.title = "Change spot dust setting"
        L.append(f"Convert small spot balances to HYPE: {'off' if opt_out else 'on'}")
    elif t == "reserveRequestWeight":
        w = int(action.get("weight", 0))
        e.title = "Buy extra request capacity"
        dest = action.get("destination")
        L.append(
            f"{w} extra requests{f' for {dest}' if dest else ''}, paid from your perps balance: "
            f"{_usd(Decimal(w) * Decimal('0.0005'))}"
        )
    elif t == "setAuthState":
        slh = action.get("slh")
        if slh is None:
            e.title = "Remove quantum-safe key"
            L.append("After this, only the ECDSA key is needed to sign")
            R.append(Risk(DANGER, "Removes post-quantum protection from this account."))
        else:
            e.title = "Add quantum-safe key"
            L.append(f"SLH-DSA-SHA2-128s public key {slh.get('p')}")
            L.append("From now on every action needs a signature from both keys")
            R.append(
                Risk(
                    WARN,
                    "Back up the quantum-safe secret key first: without it this account cannot act, "
                    "including to remove the key.",
                )
            )
    elif t == "claimRewards":
        e.title = "Claim rewards"
    elif t == "evmUserModify":
        e.title = "Change HyperEVM block mode"
        L.append(f"Use big blocks: {_raw(action.get('usingBigBlocks'))}")
    elif t == "noop":
        e.title = "No-op"
        L.append("Does nothing; used to invalidate a pending nonce")
    elif t in MARGIN_MODE:
        e.title = "Change account margin mode"
        for k in ("abstraction", "enabled", "user"):
            if k in action:
                L.append(f"{k}: {_raw(action[k])}")
        R.append(Risk(WARN, "Changes how margin is shared across markets. Only sign if you asked for this."))
    elif t in ADVANCED:
        e.title = f"Advanced deployer/validator action ({t})"
        for k in sorted(action):
            if k != "type":
                L.append(f"{k}: {_raw(action[k])}")
        R.append(Risk(WARN, "Deployer or validator operation. Ordinary traders never need to sign this."))
    else:
        e.title = f"Unknown action '{t}'"
        e.opaque = True
        R.append(
            Risk(
                CRITICAL,
                "This action type is not recognised, so its effect cannot be described. Do not sign "
                "unless you fully trust the app.",
            )
        )
    return e


# ---------------------------------------------------------------------------------------------
# verification
# ---------------------------------------------------------------------------------------------


def _norm_hex(x: Any) -> str:
    if isinstance(x, (bytes, bytearray)):
        return "0x" + bytes(x).hex()
    s = str(x).lower()
    return s if s.startswith("0x") else "0x" + s


def _types_equal(a: Any, b: Any) -> bool:
    if not isinstance(a, list) or not isinstance(b, list) or len(a) != len(b):
        return False
    for x, y in zip(a, b):
        if not isinstance(x, dict) or not isinstance(y, dict) or set(x) != {"name", "type"}:
            return False
        if x.get("name") != y.get("name") or x.get("type") != y.get("type"):
            return False
    return True


_ZERO = "0x0000000000000000000000000000000000000000"


def _check_request_shape(td: Any, primary: str, chain_id: int | None, action_type: str | None = None) -> str | None:
    """Strict EIP-712 envelope check shared by L1 and user-signed requests.

    User-signed messages from the official SDK also carry ``type`` and ``signatureChainId``, which EIP-712 hashing
    ignores; they are allowed only when ``action_type`` is given, and must agree with the request."""
    if not isinstance(td, dict):
        return "request is not an object"
    types = td.get("types")
    if not isinstance(types, dict) or not set(types) <= {primary, "EIP712Domain"} or primary not in types:
        return "types must declare only the request type and EIP712Domain"
    if "EIP712Domain" in types and not _types_equal(types["EIP712Domain"], EIP712_DOMAIN_TYPES):
        return "EIP712Domain fields are not the standard ones"
    d = td.get("domain")
    if not isinstance(d, dict) or set(d) != {"name", "version", "chainId", "verifyingContract"}:
        return "domain must have exactly name, version, chainId and verifyingContract"
    if d.get("version") != "1" or str(d.get("verifyingContract")).lower() != _ZERO:
        return "domain version or verifyingContract is not Hyperliquid's"
    cid = d.get("chainId")
    if isinstance(cid, bool) or not isinstance(cid, int) or cid <= 0 or (chain_id is not None and cid != chain_id):
        return f"domain.chainId is {cid!r}" + (f", expected {chain_id}" if chain_id is not None else "")
    if not isinstance(types[primary], list) or not all(isinstance(f, dict) for f in types[primary]):
        return "request type fields are not a list"
    msg = td.get("message")
    names = [f.get("name") for f in types[primary]]
    if not isinstance(msg, dict) or len(names) != len(set(names)):
        return "message fields do not match the declared fields"
    extra = set(msg) - set(names)
    allowed_extra = {"type", "signatureChainId"} if action_type else set()
    if not set(names) <= set(msg) or not extra <= allowed_extra:
        return "message fields do not match the declared fields"
    if "type" in extra and msg["type"] != action_type:
        return f"message.type is {msg['type']!r}, expected {action_type!r}"
    if "signatureChainId" in extra:
        sc = msg["signatureChainId"]
        if (
            not isinstance(sc, str)
            or not sc.lower().startswith("0x")
            or len(sc) < 3
            or not all(c in "0123456789abcdef" for c in sc[2:].lower())
            or int(sc, 16) != cid
        ):
            return "message.signatureChainId does not match domain.chainId"
    return None


def _check_l1_shape(td: Any) -> str | None:
    if not isinstance(td, dict) or td.get("primaryType") != "Agent":
        return "primaryType is not Agent"
    problem = _check_request_shape(td, "Agent", 1337)
    if problem:
        return problem
    if td["domain"].get("name") != "Exchange":
        return "domain.name is not Exchange"
    if not _types_equal(td["types"]["Agent"], AGENT_TYPES):
        return "Agent type fields are not the standard ones"
    if td["message"].get("source") not in ("a", "b"):
        return "message.source is not a (mainnet) or b (testnet)"
    return None


def explain_l1(
    typed_data: dict[str, Any],
    action: dict[str, Any],
    nonce: int,
    vault_address: str | None = None,
    expires_after: int | None = None,
    meta: Meta | None = None,
    account: str | None = None,
    multi_sig_user: str | None = None,
    outer_signer: str | None = None,
) -> Explanation:
    """Explain an L1 signing request and verify the app's ``action`` produces its connectionId.

    Pass ``multi_sig_user`` and ``outer_signer`` when this is an authorized user's co-signature for
    a multi-sig account (the hash then covers ``[multiSigUser, outerSigner, action]``).
    """
    e = describe_action(action, meta, account=multi_sig_user or account)
    e.signing_kind = "l1"
    problem = _check_l1_shape(typed_data)
    msg = typed_data.get("message", {})
    src = msg.get("source")
    e.network = _NETWORKS.get(src, f"unknown source {src!r}") if isinstance(src, str) else f"unknown source {src!r}"
    if problem:
        e.risks.append(Risk(CRITICAL, f"Not a standard Hyperliquid request: {problem}."))
        return e
    hashed = multi_sig_l1_envelope(action, multi_sig_user, outer_signer or "") if multi_sig_user else action
    try:
        expected = _norm_hex(action_hash(hashed, vault_address, nonce, expires_after))
    except Exception:  # unencodable action or bad nonce/vault: cannot match
        expected = "unhashable"
    got = _norm_hex(msg.get("connectionId", ""))
    if multi_sig_user:
        e.lines.insert(0, f"Co-signing for multi-sig account {multi_sig_user} (submitted by {outer_signer})")
    if vault_address:
        e.lines.append(f"Acting for vault/sub-account {vault_address}")
    if expires_after is not None:
        e.lines.append(f"Expires {_ms(expires_after)}")
    if expected == got and not e.complete:
        e.risks.append(Risk(CRITICAL, "The signature matches, but the action could not be fully described. Reject."))
    elif expected == got:
        e.verified = True
        e.digest = _norm_hex(typed_data_digest(typed_data))
    else:
        e.risks.append(Risk(CRITICAL, "The app's description does NOT match what you are being asked to sign. Reject."))
    return e


def explain_user_signed(
    typed_data: dict[str, Any],
    meta: Meta | None = None,
    account: str | None = None,
    multi_sig_action: dict[str, Any] | None = None,
    vault_address: str | None = None,
    expires_after: int | None = None,
) -> Explanation:
    """Explain a user-signed request. For ``SendMultiSig`` pass the full ``multiSig`` action so the
    envelope hash can be checked and its inner action described."""
    primary = typed_data.get("primaryType", "")
    msg = dict(typed_data.get("message", {}))
    types = typed_data.get("types", {}).get(primary, [])
    action_type = PRIMARY_TO_ACTION.get(primary)
    network = msg.get("hyperliquidChain", "unknown")

    if action_type is None:
        e = Explanation(
            primary, f"Unknown Hyperliquid request '{primary}'", signing_kind="user_signed", network=network
        )
        e.risks.append(
            Risk(CRITICAL, "This request type is not recognised. Do not sign unless you fully trust the app.")
        )
        return e

    canonical = USER_SIGNED_SCHEMAS[primary]
    is_ms_payload = _types_equal(types, with_multi_sig_fields(canonical))
    shape_problem = _check_request_shape(typed_data, primary, None, action_type)
    if shape_problem is None and typed_data["domain"].get("name") != "HyperliquidSignTransaction":
        shape_problem = "domain.name is not HyperliquidSignTransaction"
    domain_ok = shape_problem is None

    if action_type == "multiSig":
        e = Explanation("multiSig", "Submit multi-sig action", signing_kind="user_signed", network=network)
        if multi_sig_action is None:
            e.risks.append(Risk(CRITICAL, "Multi-sig envelope without the action it covers; cannot be described."))
            return e
        e = describe_action(multi_sig_action, meta, account)
        e.signing_kind, e.network = "user_signed", network
        n = msg.get("nonce")
        try:
            if isinstance(n, bool) or not isinstance(n, int):
                raise ValueError("nonce must be an integer")
            expected = _norm_hex(action_hash(strip_type(multi_sig_action), vault_address, n, expires_after))
        except Exception:  # unencodable action or bad nonce: cannot match
            expected = "unhashable"
        ok = expected == _norm_hex(msg.get("multiSigActionHash", "")) and _types_equal(types, canonical) and domain_ok
        if shape_problem:
            e.risks.append(Risk(CRITICAL, f"Not a standard Hyperliquid request: {shape_problem}."))
    else:
        skip = ("payloadMultiSigUser", "outerSigner", "type", "signatureChainId")
        action = {"type": action_type, **{k: v for k, v in msg.items() if k not in skip}}
        e = describe_action(action, meta, account=msg.get("payloadMultiSigUser") or account, strict=False)
        e.signing_kind, e.network = "user_signed", network
        if is_ms_payload:
            e.lines.insert(
                0,
                f"Co-signing for multi-sig account {msg.get('payloadMultiSigUser')} "
                f"(submitted by {msg.get('outerSigner')})",
            )
        fields_ok = _types_equal(types, canonical) or is_ms_payload
        ok = domain_ok and fields_ok
        if not fields_ok:
            e.risks.append(
                Risk(CRITICAL, "Field list differs from the standard Hyperliquid format for this request. Reject.")
            )
        elif shape_problem:
            e.risks.append(Risk(CRITICAL, f"Not a standard Hyperliquid request: {shape_problem}."))
        for k in ("time", "nonce"):
            if k in msg:
                e.lines.append(f"Signed at {_ms(msg[k])}")
                break
    if network not in ("Mainnet", "Testnet"):
        e.risks.append(Risk(CRITICAL, f"Unknown network '{network}'."))
        ok = False
    if ok and not e.complete:
        ok = False
        e.risks.append(Risk(CRITICAL, "The signature matches, but the action could not be fully described. Reject."))
    if ok:
        e.verified = True
        e.digest = _norm_hex(typed_data_digest(typed_data))
    elif not any(r.level == CRITICAL for r in e.risks):
        e.risks.append(Risk(CRITICAL, "Could not verify this request. Reject."))
    return e


MALFORMED_REQUEST = "This signing request is malformed and cannot be checked. Do not sign it."


def explain_request(
    typed_data: Any, context: dict[str, Any] | None = None, meta: Meta | None = None, account: str | None = None
) -> Explanation:
    """One entry point for wallets. Never raises: anything it cannot read is reported as critical.

    ``context`` is what the app sends alongside eth_signTypedData_v4 under the proposed top-level
    ``"hyperliquid"`` key (not part of the EIP-712 hash): ``action``, ``nonce``, ``vaultAddress``,
    ``expiresAfter``, and for multi-sig co-signatures ``multiSigUser`` and ``outerSigner``.
    """
    try:
        return sanitize(_explain_request(typed_data, context, meta, account))
    except Exception:  # defensive: a wallet must always get an answer
        e = Explanation("unknown", "Malformed signing request", opaque=True)
        e.risks.append(Risk(CRITICAL, MALFORMED_REQUEST))
        return e


def _explain_request(typed_data: Any, context: Any, meta: Meta | None, account: str | None) -> Explanation:
    if not isinstance(typed_data, dict) or not isinstance(typed_data.get("message"), dict):
        raise ValueError("not a typed-data object")
    ctx = context if isinstance(context, dict) and context else typed_data.get("hyperliquid")
    ctx = ctx if isinstance(ctx, dict) else {}
    if typed_data.get("primaryType") == "Agent":
        if ctx.get("action") is None or ctx.get("nonce") is None:
            src = typed_data["message"].get("source")
            e = Explanation(
                "unknown",
                "Blind Hyperliquid signature",
                network=_NETWORKS.get(src, "unknown") if isinstance(src, str) else "unknown",
            )
            e.risks.append(
                Risk(
                    CRITICAL,
                    "The app did not say what this signature does. It could be any trade, "
                    "cancel or transfer. Only sign if you fully trust the app.",
                )
            )
            return e
        nonce = ctx["nonce"]
        if isinstance(nonce, bool) or not isinstance(nonce, int):
            raise ValueError("nonce must be an integer")
        return explain_l1(
            typed_data,
            ctx["action"],
            nonce,
            ctx.get("vaultAddress"),
            ctx.get("expiresAfter"),
            meta,
            account,
            ctx.get("multiSigUser"),
            ctx.get("outerSigner"),
        )
    action = ctx.get("action")
    ms_action = action if isinstance(action, dict) and action.get("type") == "multiSig" else None
    return explain_user_signed(typed_data, meta, account, ms_action, ctx.get("vaultAddress"), ctx.get("expiresAfter"))
