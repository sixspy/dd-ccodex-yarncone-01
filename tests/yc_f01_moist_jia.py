"""甲写法：上络筒放行与含水快照绑进同一数据库事务。

正确性口径只承认这一种落库：超标则事务提交失败，络筒正式米数册零增，
且含水快照写死在米数册里（含水针不回落），不得与影子待复测簿叠写。
"""
from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from backend.cones import service as cone_svc
from backend.db import session
from backend.main import app

MIST_LOT = "YC-2604-12"       # 雾纱米，含水 8.1，上限 7.5
QUALIFIED_LOT = "YC-2603-99"  # 试样珊瑚，含水 6.0
RULE = "含水超标禁上络筒"


def _lot_id(code: str) -> int:
    lot = cone_svc.get_lot_by_code(code)
    assert lot is not None
    return int(lot["id"])


def _reset_lot(code: str, moisture: float, status: str) -> int:
    """把批恢复到未上机状态，保证各测试互不串账。"""
    lid = _lot_id(code)
    with session() as conn:
        conn.execute(
            "UPDATE yarn_lots SET upper_meters=NULL, lower_meters=NULL, "
            "meters_txn_id=NULL, moisture_pct=?, status=? WHERE id=?",
            (moisture, status, lid),
        )
        conn.execute(
            "DELETE FROM dye_timeline WHERE lot_id=? AND event_kind='winding'", (lid,)
        )
        conn.execute("DELETE FROM winding_ledger WHERE lot_id=?", (lid,))
        conn.execute("DELETE FROM shadow_retest WHERE lot_id=?", (lid,))
    return lid


def _ledger_rows(lot_id: int) -> list[dict]:
    """正式米数册中该批的账页。"""
    with session() as conn:
        rows = conn.execute(
            "SELECT * FROM winding_ledger WHERE lot_id=?", (lot_id,)
        ).fetchall()
    return [dict(r) for r in rows]


def _client() -> TestClient:
    cl = TestClient(app)
    cl.post("/api/auth/login", json={"username": "yarn01", "password": "yarn01"})
    return cl


def test_overlimit_mount_service_leaves_official_ledger_at_zero():
    """失败测甲：络筒纱批服务对超标批不得插入正式米数。"""
    lid = _reset_lot(MIST_LOT, 8.1, "queued")

    with pytest.raises(ValueError):
        cone_svc.record_winding_meters(
            lid,
            upper_meters=1000.0,
            lower_meters=1000.0,
            bobbin_aligned=True,
            actor="测试",
        )

    assert _ledger_rows(lid) == []
    lot = cone_svc.get_lot(lid)
    assert lot is not None
    assert lot["upper_meters"] is None
    assert lot["lower_meters"] is None
    assert lot["meters_txn_id"] is None
    events = [e for e in cone_svc.timeline_for_lot(lid) if e["event_kind"] == "winding"]
    assert events == []


def test_qualified_mount_writes_snapshot_and_survives_later_moisture_change():
    """含水快照与放行同事务落账；含水针不回落。"""
    lid = _reset_lot(QUALIFIED_LOT, 6.0, "dyed")

    res = cone_svc.record_winding_meters(
        lid,
        upper_meters=500.0,
        lower_meters=500.0,
        bobbin_aligned=True,
        actor="测试",
    )
    rows = _ledger_rows(lid)
    assert len(rows) == 1
    assert rows[0]["moisture_pct"] == pytest.approx(6.0)
    assert rows[0]["txn_id"] == res["meters_txn_id"]
    assert rows[0]["upper_meters"] == pytest.approx(500.0)
    assert rows[0]["lower_meters"] == pytest.approx(500.0)

    # 事后改批含水，既有米数册快照不得回落/被覆盖
    with session() as conn:
        conn.execute("UPDATE yarn_lots SET moisture_pct=6.4 WHERE id=?", (lid,))
    assert _ledger_rows(lid)[0]["moisture_pct"] == pytest.approx(6.0)


def test_borrowed_neighbor_moisture_cannot_open_winding():
    """学徒借青瓷色邻批合格含水顶上：请求里的含水覆盖必须被拒。"""
    lid = _reset_lot(MIST_LOT, 8.1, "queued")
    cl = _client()

    r = cl.post(
        f"/api/cones/{lid}/wind",
        json={
            "upper_meters": 1000.0,
            "lower_meters": 1000.0,
            "bobbin_aligned": True,
            "moisture_pct": 6.2,          # 借 YC-2604-01 青瓷色的合格值
            "moisture_source": "YC-2604-01",
        },
    )
    assert r.status_code == 422, r.text
    assert _ledger_rows(lid) == []
    assert ye_lot_meters_untouched(lid)


def ye_lot_meters_untouched(lot_id: int) -> bool:
    lot = cone_svc.get_lot(lot_id)
    return bool(lot) and lot["upper_meters"] is None and lot["lower_meters"] is None


def test_blocked_mount_does_not_double_write_shadow_retest_book():
    """两套账不得叠写：甲写法路径被拒时不得顺手在待复测簿留账。"""
    lid = _reset_lot(MIST_LOT, 8.1, "queued")
    with pytest.raises(ValueError):
        cone_svc.record_winding_meters(
            lid,
            upper_meters=900.0,
            lower_meters=900.0,
            bobbin_aligned=True,
            actor="测试",
        )
    assert _ledger_rows(lid) == []
    with session() as conn:
        shadow_rows = conn.execute(
            "SELECT * FROM shadow_retest WHERE lot_id=?", (lid,)
        ).fetchall()
    # 一次上机尝试只落一种账：正式米数册或影子待复测簿，不得两边各留一笔。
    assert shadow_rows == []
