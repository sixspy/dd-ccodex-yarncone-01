"""纱批络筒核心业务：查询、时间线、米数登记、捻度维护。"""
from __future__ import annotations

from typing import Any

from backend.db import row_to_dict, session, utc_now, write_session
from backend.pending_cuts import archived_lot_blocks_twist_edit
from backend.pending_cuts import bobbin_misalign_blocks_meters
from backend.pending_cuts import finished_missing_dual_stamp
from backend.pending_cuts import lot_cross_vat_wrong_hang
from backend.pending_cuts import moisture_over_limit_blocks_winding
from backend.pending_cuts import up_down_meters_same_transaction


MOISTURE_WINDING_CAP = 7.5


def list_lots(
    *,
    status: str | None = None,
    search: str | None = None,
    limit: int = 200,
) -> list[dict[str, Any]]:
    clauses: list[str] = []
    params: list[Any] = []
    if status:
        clauses.append("status = ?")
        params.append(status)
    if search:
        clauses.append("(lot_code LIKE ? OR color_name LIKE ?)")
        params.extend([f"%{search}%", f"%{search}%"])
    where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    sql = (
        "SELECT id, lot_code, color_name, fiber_blend, target_twist_cpm, moisture_pct, "
        "colorfast_pending, archived, sale_grade, upper_meters, lower_meters, vat_code, "
        "dye_case_closed, status, created_at FROM yarn_lots "
        f"{where} ORDER BY created_at DESC LIMIT ?"
    )
    params.append(limit)
    with session() as conn:
        rows = conn.execute(sql, params).fetchall()
    return [row_to_dict(r) for r in rows]  # type: ignore[misc]


def get_lot(lot_id: int) -> dict[str, Any] | None:
    with session() as conn:
        row = conn.execute("SELECT * FROM yarn_lots WHERE id=?", (lot_id,)).fetchone()
    return row_to_dict(row)


def get_lot_by_code(lot_code: str) -> dict[str, Any] | None:
    with session() as conn:
        row = conn.execute("SELECT * FROM yarn_lots WHERE lot_code=?", (lot_code,)).fetchone()
    return row_to_dict(row)


def timeline_for_lot(lot_id: int) -> list[dict[str, Any]]:
    with session() as conn:
        rows = conn.execute(
            "SELECT id, lot_id, seq, event_kind, title, detail, occurred_at, actor "
            "FROM dye_timeline WHERE lot_id=? ORDER BY seq ASC, id ASC",
            (lot_id,),
        ).fetchall()
    return [row_to_dict(r) for r in rows]  # type: ignore[misc]


def append_timeline_event(
    conn,
    lot_id: int,
    event_kind: str,
    title: str,
    detail: str,
    actor: str,
) -> None:
    seq_row = conn.execute(
        "SELECT COALESCE(MAX(seq), 0) + 1 AS n FROM dye_timeline WHERE lot_id=?",
        (lot_id,),
    ).fetchone()
    seq = int(seq_row["n"])
    conn.execute(
        "INSERT INTO dye_timeline(lot_id,seq,event_kind,title,detail,occurred_at,actor) "
        "VALUES(?,?,?,?,?,?,?)",
        (lot_id, seq, event_kind, title, detail, utc_now(), actor),
    )


def preview_winding_gate(lot_id: int) -> dict[str, Any]:
    lot = get_lot(lot_id)
    if not lot:
        return {"allowed": False, "reason": "纱批不存在"}
    moisture_check = moisture_over_limit_blocks_winding.check({"lot": lot})
    if moisture_check["status"] != "clear":
        return {
            "allowed": False,
            "reason": moisture_over_limit_blocks_winding.RULE_LABEL,
            "moisture_pct": lot["moisture_pct"],
            "pending_stub": moisture_check,
        }
    return {"allowed": True, "moisture_pct": lot["moisture_pct"]}


def record_winding_meters(
    lot_id: int,
    *,
    upper_meters: float,
    lower_meters: float,
    bobbin_aligned: bool,
    actor: str,
    moisture_override: float | None = None,
) -> dict[str, Any]:
    """甲写法：放行判定与含水快照同事务，超标则整笔提交失败。

    放行读的是库内本批含水，绝不接受调用方借邻批含水顶上。
    同一事务内先定序占写锁、再读含水、再入正式米数册，两路并发只准一处成功。
    """
    if moisture_override is not None:
        raise ValueError("含水须取自本批实测，不得借邻批顶上")
    if not bobbin_aligned:
        raise ValueError(bobbin_misalign_blocks_meters.RULE_LABEL)
    txn_id = f"MET-{lot_id}-{utc_now()}"
    with write_session() as conn:
        row = conn.execute(
            "SELECT * FROM yarn_lots WHERE id=?", (lot_id,)
        ).fetchone()
        if row is None:
            raise ValueError("纱批不存在")
        lot = dict(row)
        check = moisture_over_limit_blocks_winding.check({"lot": lot})
        moisture = float(lot["moisture_pct"])
        if check["status"] != "clear":
            # 超标：本事务提交失败，正式米数册与待复测簿均零增
            raise ValueError(moisture_over_limit_blocks_winding.RULE_LABEL)
        existing = conn.execute(
            "SELECT 1 FROM winding_ledger WHERE lot_id=?", (lot_id,)
        ).fetchone()
        if existing:
            raise ValueError("本批已有正式米数册账页，不得重复上机")
        conn.execute(
            "INSERT INTO winding_ledger(lot_id,txn_id,upper_meters,lower_meters,"
            "moisture_pct,moisture_limit_pct,actor,recorded_at) "
            "VALUES(?,?,?,?,?,?,?,?)",
            (
                lot_id,
                txn_id,
                upper_meters,
                lower_meters,
                moisture,
                MOISTURE_WINDING_CAP,
                actor,
                utc_now(),
            ),
        )
        conn.execute(
            "UPDATE yarn_lots SET upper_meters=?, lower_meters=?, meters_txn_id=?, "
            "status=? WHERE id=?",
            (upper_meters, lower_meters, txn_id, "wound", lot_id),
        )
        append_timeline_event(
            conn,
            lot_id,
            "winding",
            "络筒米数入账",
            f"上筒 {upper_meters:.1f} m / 下筒 {lower_meters:.1f} m 同笔 {txn_id}，"
            f"含水快照 {moisture:.1f}%",
            actor,
        )
    alignment_stub = up_down_meters_same_transaction.check(
        {"txn_id": txn_id, "upper": upper_meters, "lower": lower_meters}
    )
    return {
        "ok": True,
        "meters_txn_id": txn_id,
        "moisture_snapshot_pct": moisture,
        "alignment_stub": alignment_stub,
    }


def mount_lot_view(lot_id: int) -> dict[str, Any]:
    """纱批工作台的上机栏：超标只认影子待复测簿，上机栏保持零改。"""
    lot = get_lot(lot_id)
    if not lot:
        raise ValueError("纱批不存在")
    check = moisture_over_limit_blocks_winding.check({"lot": lot})
    blocked = check["status"] != "clear"
    with session() as conn:
        shadow = conn.execute(
            "SELECT * FROM shadow_retest WHERE lot_id=? AND status='pending' "
            "ORDER BY id DESC LIMIT 1",
            (lot_id,),
        ).fetchone()
    return {
        "lot_id": lot_id,
        "mount_allowed": not blocked,
        "mount_bar": "zero" if blocked else "open",
        "official_meters": {
            "upper_meters": lot["upper_meters"],
            "lower_meters": lot["lower_meters"],
        },
        "shadow_booking_required": blocked,
        "shadow_retest_pending": bool(shadow) if blocked else False,
        "shadow_retest": row_to_dict(shadow),
        "reason": (
            moisture_over_limit_blocks_winding.RULE_LABEL if blocked else "可上络筒"
        ),
        "moisture_pct": lot["moisture_pct"],
        "moisture_limit_pct": MOISTURE_WINDING_CAP,
    }


def book_shadow_mount(
    lot_id: int,
    *,
    upper_meters: float,
    lower_meters: float,
    actor: str,
) -> dict[str, Any]:
    """乙写法：超标纱只准先记入影子待复测簿，上机栏零改。

    达标批不得走此路（须走甲写法正式上机），两套账不混用。
    """
    with write_session() as conn:
        row = conn.execute("SELECT * FROM yarn_lots WHERE id=?", (lot_id,)).fetchone()
        if row is None:
            raise ValueError("纱批不存在")
        lot = dict(row)
        check = moisture_over_limit_blocks_winding.check({"lot": lot})
        if check["status"] == "clear":
            raise ValueError("本批含水达标，应走正式上机，不得记影子簿")
        pending = conn.execute(
            "SELECT 1 FROM shadow_retest WHERE lot_id=? AND status='pending'",
            (lot_id,),
        ).fetchone()
        if pending:
            raise ValueError("本批已有待复测影账，不得重复记账")
        shadow_txn = f"SHD-{lot_id}-{utc_now()}"
        conn.execute(
            "INSERT INTO shadow_retest(lot_id,shadow_txn_id,upper_meters,lower_meters,"
            "moisture_pct,moisture_limit_pct,status,actor,recorded_at) "
            "VALUES(?,?,?,?,?,?,?,?,?)",
            (
                lot_id,
                shadow_txn,
                upper_meters,
                lower_meters,
                float(lot["moisture_pct"]),
                MOISTURE_WINDING_CAP,
                "pending",
                actor,
                utc_now(),
            ),
        )
        append_timeline_event(
            conn,
            lot_id,
            "shadow_retest",
            "影子待复测记账",
            f"含水 {lot['moisture_pct']:.1f}% 超标，先记待复测簿 {shadow_txn}，"
            "络筒上机栏零改",
            actor,
        )
    return {
        "ok": True,
        "shadow_txn_id": shadow_txn,
        "shadow_retest_pending": True,
        "promoted": False,
    }


def promote_shadow_mount(lot_id: int, *, actor: str) -> dict[str, Any]:
    """复测合格后原子升正：影账整笔迁入正式米数册，上机栏随之一并改写。"""
    with write_session() as conn:
        row = conn.execute("SELECT * FROM yarn_lots WHERE id=?", (lot_id,)).fetchone()
        if row is None:
            raise ValueError("纱批不存在")
        lot = dict(row)
        shadow = conn.execute(
            "SELECT * FROM shadow_retest WHERE lot_id=? AND status='pending' "
            "ORDER BY id DESC LIMIT 1",
            (lot_id,),
        ).fetchone()
        if shadow is None:
            raise ValueError("无待复测影账可升正")
        check = moisture_over_limit_blocks_winding.check({"lot": lot})
        if check["status"] != "clear":
            # 复测未合格：拒绝升正（路由映射 409）
            raise ValueError("复测含水未达标，不得升正")
        moisture = float(lot["moisture_pct"])
        txn_id = f"MET-{lot_id}-{utc_now()}"
        existing = conn.execute(
            "SELECT 1 FROM winding_ledger WHERE lot_id=?", (lot_id,)
        ).fetchone()
        if existing:
            raise ValueError("本批已有正式米数册账页，不得重复升正")
        shadow = dict(shadow)
        conn.execute(
            "INSERT INTO winding_ledger(lot_id,txn_id,upper_meters,lower_meters,"
            "moisture_pct,moisture_limit_pct,actor,recorded_at) "
            "VALUES(?,?,?,?,?,?,?,?)",
            (
                lot_id,
                txn_id,
                shadow["upper_meters"],
                shadow["lower_meters"],
                moisture,
                MOISTURE_WINDING_CAP,
                actor,
                utc_now(),
            ),
        )
        conn.execute(
            "UPDATE yarn_lots SET upper_meters=?, lower_meters=?, meters_txn_id=?, "
            "status=? WHERE id=?",
            (
                shadow["upper_meters"],
                shadow["lower_meters"],
                txn_id,
                "wound",
                lot_id,
            ),
        )
        conn.execute(
            "UPDATE shadow_retest SET status='promoted', promoted_at=? WHERE id=?",
            (utc_now(), shadow["id"]),
        )
        # 升正即迁账：影账整笔移出待复测簿，全库只留正式米数册一笔含水。
        conn.execute("DELETE FROM shadow_retest WHERE id=?", (shadow["id"],))
        append_timeline_event(
            conn,
            lot_id,
            "winding",
            "影账升正",
            f"复测含水 {moisture:.1f}% 达标，影账 {shadow['shadow_txn_id']} "
            f"原子升正为 {txn_id}",
            actor,
        )
    return {
        "ok": True,
        "promoted": True,
        "meters_txn_id": txn_id,
        "shadow_txn_id": shadow["shadow_txn_id"],
        "moisture_snapshot_pct": moisture,
    }


def ledger_for_lot(lot_id: int) -> list[dict[str, Any]]:
    with session() as conn:
        rows = conn.execute(
            "SELECT * FROM winding_ledger WHERE lot_id=? ORDER BY id", (lot_id,)
        ).fetchall()
    return [row_to_dict(r) for r in rows]  # type: ignore[misc]


def update_twist_point(lot_id: int, twist_cpm: float, actor: str) -> dict[str, Any]:
    lot = get_lot(lot_id)
    if not lot:
        raise ValueError("纱批不存在")
    if lot.get("archived"):
        archived_lot_blocks_twist_edit.enforce({"lot_id": lot_id})
    with session() as conn:
        conn.execute(
            "UPDATE yarn_lots SET target_twist_cpm=? WHERE id=?",
            (twist_cpm, lot_id),
        )
        append_timeline_event(
            conn,
            lot_id,
            "twist",
            "捻度点调整",
            f"目标捻度改为 {twist_cpm:.2f} cpm",
            actor,
        )
    return {"ok": True, "target_twist_cpm": twist_cpm}


def attach_vat(lot_id: int, vat_code: str, actor: str) -> dict[str, Any]:
    lot = get_lot(lot_id)
    if not lot:
        raise ValueError("纱批不存在")
    cross_stub = lot_cross_vat_wrong_hang.check({"lot": lot, "vat_code": vat_code})
    with session() as conn:
        conn.execute("UPDATE yarn_lots SET vat_code=? WHERE id=?", (vat_code, lot_id))
        append_timeline_event(
            conn,
            lot_id,
            "vat_hang",
            "挂缸登记",
            f"染缸 {vat_code} 挂批 {lot['lot_code']}",
            actor,
        )
    return {"ok": True, "vat_code": vat_code, "cross_vat_stub": cross_stub}


def mark_finished_dual_stamp(lot_id: int, dye_ok: bool, cone_ok: bool, actor: str) -> dict[str, Any]:
    stub = finished_missing_dual_stamp.check({"dye_ok": dye_ok, "cone_ok": cone_ok})
    if not (dye_ok and cone_ok):
        raise ValueError(finished_missing_dual_stamp.RULE_LABEL)
    with session() as conn:
        conn.execute("UPDATE yarn_lots SET status=? WHERE id=?", ("finished", lot_id))
        append_timeline_event(
            conn,
            lot_id,
            "finish",
            "成品双戳齐全",
            "染色戳与络筒戳均已确认",
            actor,
        )
    return {"ok": True, "dual_stamp_stub": stub}


def lot_summary_cards() -> list[dict[str, Any]]:
    with session() as conn:
        rows = conn.execute(
            """
            SELECT status, COUNT(*) AS cnt
            FROM yarn_lots GROUP BY status ORDER BY cnt DESC
            """
        ).fetchall()
    return [{"status": r["status"], "count": r["cnt"]} for r in rows]