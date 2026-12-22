"""Asset-id -> human name resolution, using the same id scheme as hyperliquid-python-sdk.

perps: index in meta.universe; spot: 10000 + spot index;
builder-deployed (HIP-3) perp dexs: 110000 + i*10000 + index, i = position in perpDexs()[1:].
"""

from __future__ import annotations

from typing import Any

from dataclasses import dataclass, field


@dataclass
class AssetInfo:
    asset: int
    name: str  # display name, e.g. "BTC", "PURR/USDC", "xyz:NVDA"
    kind: str  # "perp" | "spot" | "hip3"
    sz_decimals: int | None = None


@dataclass
class Meta:
    assets: dict[int, AssetInfo] = field(default_factory=dict)
    spot_tokens: dict[str, str] = field(default_factory=dict)  # "NAME:0x..tokenId" / name -> name

    def name(self, asset: int) -> str:
        info = self.assets.get(asset)
        if info:
            return info.name
        if asset >= 110000:
            return f"builder-market asset #{asset}"
        if asset >= 10000:
            return f"spot pair #{asset - 10000}"
        return f"perp asset #{asset}"

    def kind(self, asset: int) -> str:
        info = self.assets.get(asset)
        if info:
            return info.kind
        return "hip3" if asset >= 110000 else ("spot" if asset >= 10000 else "perp")

    def _add_spot(self, spot_meta: dict[str, Any]) -> None:
        tokens = {t["index"]: t for t in spot_meta.get("tokens", [])}
        for t in tokens.values():
            self.spot_tokens[t["name"]] = t["name"]
            self.spot_tokens[f'#{t["index"]}'] = t["name"]
            if t.get("tokenId"):
                self.spot_tokens[f'{t["name"]}:{t["tokenId"]}'] = t["name"]
        for u in spot_meta.get("universe", []):
            b, q = tokens.get(u["tokens"][0]), tokens.get(u["tokens"][1])
            name = f'{b["name"]}/{q["name"]}' if b and q else u["name"]
            self.assets[10000 + u["index"]] = AssetInfo(
                10000 + u["index"], name, "spot", b.get("szDecimals") if b else None
            )

    @classmethod
    def from_payloads(
        cls,
        meta: dict[str, Any],
        spot_meta: dict[str, Any] | None = None,
        hip3: list[tuple[str, dict[str, Any]]] | None = None,
    ) -> Meta:
        """hip3: list of (dex_name, meta_payload) in perpDexs()[1:] order."""
        m = cls()
        for i, a in enumerate(meta.get("universe", [])):
            m.assets[i] = AssetInfo(i, a["name"], "perp", a.get("szDecimals"))
        if spot_meta:
            m._add_spot(spot_meta)
        for i, (_dex, dm) in enumerate(hip3 or []):
            off = 110000 + i * 10000
            for j, a in enumerate(dm.get("universe", [])):
                m.assets[off + j] = AssetInfo(off + j, a["name"], "hip3", a.get("szDecimals"))
        return m

    @classmethod
    def from_info(cls, info: Any, include_hip3: bool = True) -> Meta:
        """Build from an SDK ``hyperliquid.info.Info`` instance (uses its connection and base URL)."""
        hip3 = []
        if include_hip3:
            for d in (info.perp_dexs() or [])[1:]:
                if d and d.get("name"):
                    hip3.append((d["name"], info.meta(dex=d["name"])))
        return cls.from_payloads(info.meta(), info.spot_meta(), hip3)

    def token_by_index(self, index: Any) -> str:
        return self.spot_tokens.get(f"#{index}", f"token #{index}")

    def token_name(self, token: str) -> str:
        """spotSend/sendAsset tokens look like 'PURR:0xc4bf...'."""
        if token in self.spot_tokens:
            return self.spot_tokens[token]
        return token.split(":")[0] if ":" in token else token
