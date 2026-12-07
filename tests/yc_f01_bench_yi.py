"""乙写法：超标纱只准先记入影子待复测簿，络筒上机栏在升正前保持零改。

复测合格后再原子升正。正确性口径只承认这一种落库，不得与甲写法混用。
"""
from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from backend.cones import service as cone_svc
from backend.db import session
from backend.main import app

MIST_LOT = "YC-2604-12"


def _lot_id(code: str) -> int:
    lot = cone_svc.get_lot_by_code(code)
    assert lot is not None
    return int(lot["id"])


def _reset(code: str, moisture: float, status: str = "queued") -> int:
    lid = _lot_id(code)
    with session() as conn:
        conn.execute(
            "UPDATE yarn_lots SET upper_meters=NULL, lower_meters=NULL, "
            "meters_txn_id=NULL, moisture_pct=?, status=? WHERE id=?",
            (moisture, status, lid),
        )
        conn.execute("DELETE FROM winding_ledger WHERE lot_id=?", (lid,))
        conn.execute("DELETE FROM shadow_retest WHERE lot_id=?", (lid,))
    return lid


def _client() -> TestClient:
    cl = TestClient(app)
    cl.post("/api/auth/login", json={"username": "yarn01", "password": "yarn01"})
    return cl


def test_workbench_never_paints_mist_lot_as_mountable():
    """失败测乙：纱批工作台不得把雾纱米画成可上机。"""
    lid = _reset(MIST_LOT, 8.1)
    cl = _client()
    r = cl.get(f"/api/cones/{lid}/mount")
    assert r.status_code == 200, r.text
    body = r.json()

    # 上机栏（正式放行位）必须保持零改
    assert body["mount_allowed"] is False
    assert body["official_meters"] == {"upper_meters": None, "lower_meters": None}
    # 超标纱的合规落账位只能是影子待复测簿，不得指向正式上机
    assert body["shadow_booking_required"] is True
    assert body["mount_bar"] == "zero"
    assert "含水超标禁上络筒" in body["reason"]


def test_shadow_booking_keeps_official_bar_zero():
    """乙写法落库：超标只进影子待复测簿，正式上机栏零改。"""
    lid = _reset(MIST_LOT, 8.1)
    cl = _client()

    r = cl.post(f"/api/cones/{lid}/shadow-mount", json={"upper_meters": 800.0, "lower_meters": 800.0})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["shadow_retest_pending"] is True
    assert body["promoted"] is False

    detail = cl.get(f"/api/cones/{lid}").json()
    assert detail["lot"]["upper_meters"] is None
    assert detail["lot"]["lower_meters"] is None
    assert detail["lot"]["meters_txn_id"] is None
    assert detail["lot"]["status"] == "queued"

    # 影子簿里只能有一笔影账
    shadow = cl.get(f"/api/cones/{lid}/mount").json()["shadow_retest"]
    assert shadow is not None
    assert shadow["upper_meters"] == pytest.approx(800.0)


def test_shadow_cannot_be_promoted_before_retest_passes():
    """末复测合格前不得升正。"""
    lid = _reset(MIST_LOT, 8.1)
    cl = _client()
    cl.post(f"/api/cones/{lid}/shadow-mount", json={"upper_meters": 700.0, "lower_meters": 700.0})

    r = cl.post(f"/api/cones/{lid}/promote-shadow")
    assert r.status_code == 409, r.text
    lot = cone_svc.get_lot(lid)
    assert lot["upper_meters"] is None
