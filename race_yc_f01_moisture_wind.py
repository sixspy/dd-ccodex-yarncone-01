"""并发双请求打上机口：race_yc_f01_moisture_wind.py

用法：
    # 进程内并发（默认，自带临时库，不碰 data/yarncone.db）
    python -m pytest -q race_yc_f01_moisture_wind.py

    # 打已在 13611 端口起服的真实上机口（先起 uvicorn）
    RACE_LIVE=1 python -m pytest -q race_yc_f01_moisture_wind.py -k live

口径：
  1. 超标批（含水 8.1 > 7.5）双路并发须双拒，正式米数册零增；
  2. 达标批双路并发上机只准一处成功，另一处拒（不得双账）。
"""
from __future__ import annotations

import os
import tempfile
import threading
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

# 先定库再导后端：独立跑此脚本时不写只读的 data/yarncone.db。
# RACE_LIVE=1 时须与 13611 上起服的 uvicorn 共用同一个 YARNCONE_DB。
if os.environ.get("RACE_LIVE") == "1":
    os.environ.setdefault("YARNCONE_DB", "/tmp/live_yc_f01.db")
else:
    os.environ.setdefault(
        "YARNCONE_DB", str(Path(tempfile.gettempdir()) / f"race_yc_f01_{os.getpid()}.db")
    )

from backend.cones import service as cone_svc  # noqa: E402
from backend.db import init_db, session  # noqa: E402
from backend.main import app  # noqa: E402
from backend.seed_loader import load_seed  # noqa: E402

BASE = "http://127.0.0.1:13611"
MIST_LOT = "YC-2604-12"
QUALIFIED_LOT = "YC-2603-99"


def _ensure_seed() -> None:
    init_db()
    with session() as conn:
        if conn.execute("SELECT COUNT(*) AS c FROM yarn_lots").fetchone()["c"] == 0:
            load_seed()


_ensure_seed()


def _lot_id(code: str) -> int:
    lot = cone_svc.get_lot_by_code(code)
    assert lot is not None
    return int(lot["id"])


def _reset(code: str, moisture: float, status: str) -> int:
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


def _race(workers):
    out: list = []
    lock = threading.Lock()

    def wrap(fn):
        res = fn()
        with lock:
            out.append(res)

    threads = [threading.Thread(target=wrap, args=(w,)) for w in workers]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    return out


def _live_available() -> bool:
    if os.environ.get("RACE_LIVE") != "1":
        return False
    try:
        httpx.get(f"{BASE}/api/auth/me", timeout=2)
        return True
    except Exception:
        return False


def _inproc_race(lot_id: int, sessions: int = 2):
    def mount():
        cl = TestClient(app)
        cl.post("/api/auth/login", json={"username": "yarn01", "password": "yarn01"})
        r = cl.post(
            f"/api/cones/{lot_id}/wind",
            json={"upper_meters": 1000.0, "lower_meters": 1000.0, "bobbin_aligned": True},
        )
        return (r.status_code, r.json())

    return _race([mount] * sessions)


@pytest.mark.skipif(not _live_available(), reason="需 RACE_LIVE=1 且 uvicorn 已在 13611 起服")
def test_live_overlimit_double_wind_both_rejected():
    lid = _reset(MIST_LOT, 8.1, "queued")
    s1, s2 = httpx.Client(), httpx.Client()
    for s in (s1, s2):
        s.post(
            f"{BASE}/api/auth/login",
            json={"username": "yarn01", "password": "yarn01"},
            timeout=10,
        )

    def call(s):
        r = s.post(
            f"{BASE}/api/cones/{lid}/wind",
            json={"upper_meters": 1000.0, "lower_meters": 1000.0, "bobbin_aligned": True},
            timeout=15,
        )
        return (r.status_code, r.json())

    results = _race([lambda: call(s1), lambda: call(s2)])
    assert all(code == 400 for code, _ in results), results
    with session() as conn:
        assert conn.execute(
            "SELECT COUNT(*) FROM winding_ledger WHERE lot_id=?", (lid,)
        ).fetchone()[0] == 0


def test_inproc_overlimit_double_wind_both_rejected():
    lid = _reset(MIST_LOT, 8.1, "queued")
    results = _inproc_race(lid)
    assert all(code == 400 for code, _ in results), results
    with session() as conn:
        assert conn.execute(
            "SELECT COUNT(*) FROM winding_ledger WHERE lot_id=?", (lid,)
        ).fetchone()[0] == 0


def test_inproc_qualified_double_wind_single_success():
    lid = _reset(QUALIFIED_LOT, 6.0, "dyed")
    results = _inproc_race(lid)
    codes = [code for code, _ in results]
    assert codes.count(200) == 1, results
    assert codes.count(400) == 1, results
    with session() as conn:
        rows = conn.execute(
            "SELECT * FROM winding_ledger WHERE lot_id=?", (lid,)
        ).fetchall()
    assert len(rows) == 1
    assert rows[0]["moisture_pct"] == pytest.approx(6.0)
