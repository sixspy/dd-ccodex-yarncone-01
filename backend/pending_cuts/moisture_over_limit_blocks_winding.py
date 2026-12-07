"""裁切：含水超标禁上络筒"""

from __future__ import annotations

from typing import Any

RULE_LABEL = "含水超标禁上络筒"
MOISTURE_WINDING_CAP = 7.5


def check(context: dict[str, Any] | None = None) -> dict[str, Any]:
    """按批含水与上限判定：超标即 blocked，达标即 clear。"""
    ctx = context or {}
    lot = ctx.get("lot") or {}
    cap = float(ctx.get("cap", MOISTURE_WINDING_CAP))
    moisture = lot.get("moisture_pct", ctx.get("moisture_pct"))
    if moisture is None:
        return {
            "status": "pending",
            "rule": RULE_LABEL,
            "module": "moisture_over_limit_blocks_winding",
            "context": ctx,
        }
    moisture = float(moisture)
    status = "blocked" if moisture > cap else "clear"
    return {
        "status": status,
        "rule": RULE_LABEL,
        "module": "moisture_over_limit_blocks_winding",
        "moisture_pct": moisture,
        "cap": cap,
        "context": ctx,
    }


def enforce(context: dict[str, Any]) -> None:
    result = check(context)
    if result["status"] != "clear":
        raise ValueError(RULE_LABEL)
