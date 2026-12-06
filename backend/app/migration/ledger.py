"""跨版本动作回执台账。

回执号（receipt_id，同时作为幂等键）由旧页面在送交复核结果时生成并随请求带来；
旧入口第一次受理时写入 ``action_receipts``，业务效果只允许落地一次。
同一个回执号之后无论重投到旧入口还是新入口，都直接回查并返回首次回执结果，
不会再次执行评级动作、不会生成第二条评级、也不会改到另一个地块。
"""
from __future__ import annotations

import json
import sqlite3
from typing import Any

from app.migration.clock import now_iso
from app.migration.schema import PLOT_LINK_FIELD, connect, ensure_schema


class ReceiptConflict(RuntimeError):
    """同一回执号被用于不同操作（module/记录/动作不一致）时拒绝，防止串单覆盖。"""


def _row_to_dict(row: sqlite3.Row | None) -> dict[str, Any] | None:
    if row is None:
        return None
    data = dict(row)
    for key in ("request_json", "result_json", "before_json", "after_json"):
        if data.get(key):
            try:
                data[key[: -len("_json")]] = json.loads(data[key])
            except json.JSONDecodeError:
                pass
    return data


class ActionLedger:
    def begin(
        self,
        *,
        receipt_id: str,
        entry: str,
        module: str,
        entry_id: int | None,
        natural_key: str | None,
        action: str,
        request: dict[str, Any],
    ) -> tuple[dict[str, Any] | None, bool]:
        """登记一次投递。

        返回 ``(receipt, created)``：``created=True`` 表示本次拿到了首次受理权；
        ``created=False`` 表示回执已存在，调用方必须走回查重放路径。
        """
        ensure_schema()
        ts = now_iso()
        conn = connect()
        try:
            try:
                conn.execute(
                    """
                    INSERT INTO action_receipts
                        (receipt_id, idempotency_key, entry, module, entry_id, natural_key,
                         action, request_json, state, apply_count, delivery_count,
                         first_seen_at, last_seen_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'accepted', 0, 1, ?, ?)
                    """,
                    (
                        receipt_id,
                        receipt_id,
                        entry,
                        module,
                        entry_id,
                        natural_key,
                        action,
                        json.dumps(request, ensure_ascii=False),
                        ts,
                        ts,
                    ),
                )
                conn.commit()
            except sqlite3.IntegrityError:
                conn.rollback()
                existing = self.get(receipt_id, conn=conn)
                return existing, False
            return self.get(receipt_id, conn=conn), True
        finally:
            conn.close()

    def get(self, receipt_id: str, conn: sqlite3.Connection | None = None) -> dict[str, Any] | None:
        own = conn is None
        db = conn or connect()
        try:
            row = db.execute(
                "SELECT * FROM action_receipts WHERE receipt_id=? OR idempotency_key=?",
                (receipt_id, receipt_id),
            ).fetchone()
            return _row_to_dict(row)
        finally:
            if own:
                db.close()

    def note_delivery(self, receipt_id: str, consumer: str) -> dict[str, Any] | None:
        """记录一次重投/回查投递（不改变业务效果）。"""
        conn = connect()
        try:
            conn.execute(
                "UPDATE action_receipts SET delivery_count=delivery_count+1, "
                "last_seen_at=?, consumed_by=? WHERE receipt_id=?",
                (now_iso(), consumer, receipt_id),
            )
            conn.commit()
            return self.get(receipt_id, conn=conn)
        finally:
            conn.close()

    def finalize_applied(
        self,
        receipt_id: str,
        *,
        result: dict[str, Any],
        before: dict[str, Any] | None,
        after: dict[str, Any] | None,
        destination: str,
    ) -> None:
        conn = connect()
        try:
            # 只有首次受理者能把 apply_count 从 0 置 1，数据库层兜底 exactly-once。
            conn.execute(
                """
                UPDATE action_receipts
                   SET state='applied', apply_count=1,
                       result_json=?, before_json=?, after_json=?, destination=?,
                       last_seen_at=?
                 WHERE receipt_id=? AND apply_count=0
                """,
                (
                    json.dumps(result, ensure_ascii=False),
                    json.dumps(before, ensure_ascii=False) if before is not None else None,
                    json.dumps(after, ensure_ascii=False) if after is not None else None,
                    destination,
                    now_iso(),
                    receipt_id,
                ),
            )
            conn.commit()
        finally:
            conn.close()

    def mark_failed(self, receipt_id: str, message: str) -> None:
        conn = connect()
        try:
            conn.execute(
                "UPDATE action_receipts SET state='failed', result_json=?, last_seen_at=? "
                "WHERE receipt_id=?",
                (json.dumps({"ok": False, "message": message}, ensure_ascii=False), now_iso(), receipt_id),
            )
            conn.commit()
        finally:
            conn.close()

    def assert_same_operation(self, receipt: dict[str, Any], *, module: str, entry_id: int | None, action: str) -> None:
        if receipt["module"] != module or receipt["action"] != action:
            raise ReceiptConflict(
                f"回执 {receipt['receipt_id']} 已用于 {receipt['module']}/{receipt['action']}，"
                "不能换作其它操作重投"
            )
        old_id = receipt.get("entry_id")
        if old_id is not None and entry_id is not None and int(old_id) != int(entry_id):
            raise ReceiptConflict(
                f"回执 {receipt['receipt_id']} 对应记录 id={old_id}，"
                f"本次却指向 id={entry_id}，拒绝跨记录重投（防止覆盖另一个地块/评级）"
            )

    def add_review(
        self,
        *,
        risk_id: int,
        receipt_id: str,
        action: str,
        after: dict[str, Any],
        request: dict[str, Any],
        entry: str,
    ) -> dict[str, Any]:
        """追加一条评级复核事件；receipt_id 唯一，重投不会产生第二条复核。"""
        conn = connect()
        try:
            row = conn.execute(
                "SELECT COALESCE(MAX(seq), 0) + 1 AS next_seq FROM risk_reviews WHERE risk_id=?",
                (risk_id,),
            ).fetchone()
            seq = int(row["next_seq"])
            conn.execute(
                """
                INSERT OR IGNORE INTO risk_reviews
                    (seq, risk_id, plot_number, receipt_id, action, result_level,
                     reviewer, opinion, source_entry, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    seq,
                    risk_id,
                    after.get(PLOT_LINK_FIELD) or request.get("plot_number"),
                    receipt_id,
                    action,
                    after.get("风险等级") or request.get("review_result"),
                    request.get("reviewer") or after.get("评级人"),
                    request.get("remark") or request.get("opinion"),
                    entry,
                    now_iso(),
                ),
            )
            conn.commit()
            created = conn.execute(
                "SELECT * FROM risk_reviews WHERE receipt_id=?", (receipt_id,)
            ).fetchone()
            return dict(created) if created else {"seq": seq, "risk_id": risk_id, "receipt_id": receipt_id}
        finally:
            conn.close()

    def reviews_for(self, risk_id: int) -> list[dict[str, Any]]:
        conn = connect()
        try:
            rows = conn.execute(
                "SELECT * FROM risk_reviews WHERE risk_id=? ORDER BY seq", (risk_id,)
            ).fetchall()
            return [dict(r) for r in rows]
        finally:
            conn.close()

    def list_receipts(self, module: str | None = None, entry_id: int | None = None, limit: int = 100) -> list[dict[str, Any]]:
        sql = "SELECT * FROM action_receipts"
        clauses: list[str] = []
        params: list[Any] = []
        if module:
            clauses.append("module=?")
            params.append(module)
        if entry_id is not None:
            clauses.append("entry_id=?")
            params.append(entry_id)
        if clauses:
            sql += " WHERE " + " AND ".join(clauses)
        sql += " ORDER BY first_seen_at DESC, receipt_id DESC LIMIT ?"
        params.append(limit)
        conn = connect()
        try:
            return [_row_to_dict(r) or {} for r in conn.execute(sql, params).fetchall()]
        finally:
            conn.close()


action_ledger = ActionLedger()
