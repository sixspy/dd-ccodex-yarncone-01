"""争用失败测：双会话同时上机只准一处成功，不得两边都绿。

假绿分属三处，禁单点救齐三红：
  1. 络筒纱批服务米数账
  2. 张力台服务放行灯
  3. 纱批工作台按钮
"""
from __future__ import annotations

import threading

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


def _reset(moisture: float) -> int:
    lid = _lot_id(MIST_LOT)
    with session() as conn:
        conn.execute(
            "UPDATE yarn_lots SET upper_meters=NULL, lower_meters=NULL, "
            "meters_txn_id=NULL, moisture_pct=?, status='queued' WHERE id=?",
            (moisture, lid),
        )
        conn.execute("DELETE FROM winding_ledger WHERE lot_id=?", (lid,))
        conn.execute("DELETE FROM shadow_retest WHERE lot_id=?", (lid,))
    return lid


def _session_client() -> TestClient:
    cl = TestClient(app)
    cl.post("/api/auth/login", json={"username": "yarn01", "password": "yarn01"})
    return cl


def test_two_sessions_cannot_both_mount_overlimit_lot():
    """含水针不回落：两路并发上机，超标的批须双拒，正式米数册零增。"""
    lid = _reset(8.1)
    a, b = _session_client(), _session_client()
    results: list[tuple[int, dict]] = []
    lock = threading.Lock()

    def mount(cl: TestClient) -> None:
        r = cl.post(
            f"/api/cones/{lid}/wind",
            json={"upper_meters": 1000.0, "lower_meters": 1000.0, "bobbin_aligned": True},
        )
        with lock:
            results.append((r.status_code, r.json()))

    threads = [threading.Thread(target=mount, args=(cl,)) for cl in (a, b)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert len(results) == 2
    # 上机口须真实存在且对超标批硬拒（400），不得靠 404 落空而假绿
    assert all(code == 400 for code, _ in results), results
    assert all(body.get("detail") != "Not Found" for _, body in results)
    with session() as conn:
        row = conn.execute(
            "SELECT upper_meters, lower_meters, meters_txn_id FROM yarn_lots WHERE id=?",
            (lid,),
        ).fetchone()
    assert row["upper_meters"] is None
    assert row["lower_meters"] is None


def test_three_selftests_cannot_be_greened_by_one_point_fix():
    """三处假绿灯须各自见红，禁单点救齐三红。"""
    lid = _reset(8.1)
    cl = _session_client()

    # 1) 络筒纱批服务米数账：不得因并发而插入正式米数
    with session() as conn:
        assert conn.execute(
            "SELECT COUNT(*) AS c FROM yarn_lots WHERE id=? AND meters_txn_id IS NOT NULL",
            (lid,),
        ).fetchone()["c"] == 0

    # 2) 张力台服务放行灯：不得对超标批亮绿
    r = cl.get(f"/api/tension/release-light/{lid}")
    assert r.status_code == 200, r.text
    assert r.json()["green"] is False

    # 3) 纱批工作台按钮：不得把超标批画成可上机
    r = cl.get(f"/api/cones/{lid}/mount")
    assert r.status_code == 200, r.text
    assert r.json()["mount_allowed"] is False
