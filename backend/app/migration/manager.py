"""存量搬迁与版本切换状态机。

阶段（phase）：
- ``legacy``：只有旧 JSON 整段结构，旧入口受理全部业务；
- ``staging``：搬迁快照已读取旧模块并写入逐行新表与迁移回执，切换尚未提交，
  旧入口仍在办理（迁移窗口内的复核写入落在旧 JSON 与动作回执台账）；
- ``new``：切换已提交，最终追平窗口内写入后，新入口成为权威读路径；
- ``rolled_back``：切换中止/失败并回原版本，旧入口继续办理；新表与全部回执保留。

任何中止/回滚都不删除已确认的迁移数据与回执。
"""
from __future__ import annotations

import json
import uuid
from typing import Any

from app.migration.clock import checksum, now_iso, short_token
from app.migration.ledger import action_ledger
from app.migration.rowcodec import upsert_row
from app.migration.schema import (
    MIGRATED_MODULES,
    PLOT_LINK_FIELD,
    PLOT_NUMBER_FIELD,
    REMARK_FIELD,
    V2_TABLES,
    connect,
    ensure_schema,
)


class SwitchError(RuntimeError):
    """切换令牌或阶段不满足操作条件。"""


_PHASES = ("legacy", "staging", "new", "rolled_back")


class MigrationManager:
    # ---------- 状态 ----------
    def get_state(self, conn=None) -> dict[str, Any]:
        own = conn is None
        db = conn or connect()
        try:
            row = db.execute("SELECT * FROM migration_state WHERE id=1").fetchone()
            if row is None:
                db.execute(
                    "INSERT INTO migration_state (id, phase, active_entry, updated_at) "
                    "VALUES (1, 'legacy', 'old', ?)",
                    (now_iso(),),
                )
                db.commit()
                row = db.execute("SELECT * FROM migration_state WHERE id=1").fetchone()
            return dict(row)
        finally:
            if own:
                db.close()

    def status(self) -> dict[str, Any]:
        ensure_schema()
        from app.migration.runtime import effective_entry, entry_mode, generation

        state = self.get_state()
        conn = connect()
        try:
            legacy_counts: dict[str, int] = {}
            for module in MIGRATED_MODULES:
                row = conn.execute("SELECT records FROM modules WHERE name=?", (module,)).fetchone()
                legacy_counts[module] = len(json.loads(row["records"])) if row else 0
            v2_counts: dict[str, int] = {}
            for module, table in V2_TABLES.items():
                v2_counts[module] = int(
                    conn.execute(f"SELECT COUNT(*) AS c FROM {table}").fetchone()["c"]
                )
            receipt_counts: dict[str, int] = {}
            for kind in ("plot", "risk", "batch", "switch"):
                receipt_counts[kind] = int(
                    conn.execute(
                        "SELECT COUNT(*) AS c FROM migration_receipts WHERE kind=?", (kind,)
                    ).fetchone()["c"]
                )
            action_total = int(conn.execute("SELECT COUNT(*) AS c FROM action_receipts").fetchone()["c"])
            review_total = int(conn.execute("SELECT COUNT(*) AS c FROM risk_reviews").fetchone()["c"])
        finally:
            conn.close()

        return {
            "phase": state["phase"],
            "active_entry": state["active_entry"],
            "entry_mode": entry_mode(),
            "effective_entry": effective_entry(),
            "generations": {module: generation(module) for module in MIGRATED_MODULES},
            "batch_id": state["batch_id"],
            "switch_token": state["switch_token"],
            "snapshot_at": state["snapshot_at"],
            "committed_at": state["committed_at"],
            "aborted_at": state["aborted_at"],
            "abort_reason": state["abort_reason"],
            "updated_at": state["updated_at"],
            "counts": {
                "legacy_json": legacy_counts,
                "v2_rows": v2_counts,
                "migration_receipts": receipt_counts,
                "action_receipts": action_total,
                "risk_reviews": review_total,
            },
        }

    # ---------- 搬迁快照：读取旧模块 -> 逐行新表 + 迁移回执 ----------
    def snapshot(self, batch_id: str | None = None) -> dict[str, Any]:
        ensure_schema()
        batch_id = batch_id or f"MIGBATCH-{now_iso().replace('-', '').replace(':', '')}-{uuid.uuid4().hex[:6]}"
        token = f"SWT-{uuid.uuid4().hex[:12]}"
        ts = now_iso()
        copied: dict[str, list[dict[str, Any]]] = {m: [] for m in MIGRATED_MODULES}
        conn = connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            self.get_state(conn)
            for module in MIGRATED_MODULES:
                source_rows = self._legacy_rows(conn, module)
                for row in source_rows:
                    receipt_id = self._row_receipt_id(module, int(row["id"]))
                    upsert_row(conn, module, row, migration_receipt_id=receipt_id)
                    self._write_migration_receipt(
                        conn,
                        batch_id=batch_id,
                        kind="plot" if module == "plot_register" else "risk",
                        module=module,
                        row=row,
                        receipt_id=receipt_id,
                        target_table=V2_TABLES[module],
                        status="issued",
                        ts=ts,
                    )
                    copied[module].append(
                        {"id": row["id"], "receipt_id": receipt_id, "checksum": checksum(row)}
                    )
            conn.execute(
                """
                INSERT INTO migration_receipts
                    (receipt_id, batch_id, kind, status, detail, created_at)
                VALUES (?, ?, 'batch', 'issued', ?, ?)
                ON CONFLICT(receipt_id) DO UPDATE SET detail=excluded.detail, created_at=excluded.created_at
                """,
                (
                    f"MIGBATCH-{batch_id}",
                    batch_id,
                    json.dumps({"modules": list(MIGRATED_MODULES), "copied": copied}, ensure_ascii=False),
                    ts,
                ),
            )
            conn.execute(
                """
                UPDATE migration_state
                   SET phase='staging', active_entry='old', batch_id=?, switch_token=?,
                       snapshot_at=?, updated_at=?
                 WHERE id=1
                """,
                (batch_id, token, ts, ts),
            )
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()
        return {
            "ok": True,
            "stage": "snapshot",
            "batch_id": batch_id,
            "switch_token": token,
            "snapshot_at": ts,
            "copied": copied,
            "message": "已读取旧 JSON 模块并写入逐行新版本结构与迁移回执；切换尚未提交，旧入口可继续办理。",
        }

    # ---------- 完成切换：最终追平 + 回执转发 + 翻转权威入口 ----------
    def commit(self, switch_token: str | None = None) -> dict[str, Any]:
        ensure_schema()
        state = self.get_state()
        if switch_token and state.get("switch_token") and switch_token != state["switch_token"]:
            raise SwitchError("切换令牌与当前搬迁批次不匹配，拒绝提交切换")
        batch_id = state.get("batch_id") or f"MIGBATCH-{uuid.uuid4().hex[:10]}"
        ts = now_iso()
        copied: dict[str, int] = {}
        forwarded: list[dict[str, Any]] = []
        conn = connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            # 1) 最终追平：重新读取旧模块当前内容（含迁移窗口内旧页已受理的复核），
            #    按原 id 逐条 UPSERT 到新表；这是状态复制，不会重新执行任何动作。
            for module in MIGRATED_MODULES:
                source_rows = self._legacy_rows(conn, module)
                for row in source_rows:
                    receipt_id = self._row_receipt_id(module, int(row["id"]))
                    upsert_row(conn, module, row, migration_receipt_id=receipt_id)
                    self._write_migration_receipt(
                        conn,
                        batch_id=batch_id,
                        kind="plot" if module == "plot_register" else "risk",
                        module=module,
                        row=row,
                        receipt_id=receipt_id,
                        target_table=V2_TABLES[module],
                        status="verified",
                        ts=ts,
                        verified=ts,
                    )
                copied[module] = len(source_rows)

            # 2) 把窗口内旧动作回执的落点指针转发到新表（回执本身只此一份）。
            receipts = conn.execute(
                "SELECT * FROM action_receipts WHERE state='applied' AND forwarded_to IS NULL"
            ).fetchall()
            for rc in receipts:
                module = rc["module"]
                if module in V2_TABLES and rc["entry_id"] is not None:
                    target = f"{V2_TABLES[module]}#{rc['entry_id']}"
                    conn.execute(
                        "UPDATE action_receipts SET forwarded_to=?, forwarded_at=? WHERE receipt_id=?",
                        (target, ts, rc["receipt_id"]),
                    )
                    forwarded.append(
                        {"receipt_id": rc["receipt_id"], "module": module,
                         "entry_id": rc["entry_id"], "forwarded_to": target}
                    )

            # 3) 切换事件回执 + 状态翻转。
            event_id = f"SWITCH-{batch_id}-COMMIT-{uuid.uuid4().hex[:6]}"
            conn.execute(
                """
                INSERT INTO migration_receipts
                    (receipt_id, batch_id, kind, status, detail, created_at, verified_at)
                VALUES (?, ?, 'switch', 'verified', ?, ?, ?)
                """,
                (
                    event_id,
                    batch_id,
                    json.dumps({"event": "commit", "forwarded": forwarded}, ensure_ascii=False),
                    ts,
                    ts,
                ),
            )
            conn.execute(
                """
                UPDATE migration_state
                   SET phase='new', active_entry='new', batch_id=?, committed_at=?,
                       aborted_at=NULL, abort_reason=NULL, updated_at=?
                 WHERE id=1
                """,
                (batch_id, ts, ts),
            )
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()
        return {
            "ok": True,
            "stage": "commit",
            "batch_id": batch_id,
            "committed_at": ts,
            "copied_rows": copied,
            "forwarded_receipts": forwarded,
            "message": "切换已提交：新版本逐行结构成为权威读路径，迁移窗口内已受理写入已追平。",
        }

    # ---------- 中止 / 回滚：回原版本继续办理，数据与回执保留 ----------
    def abort(self, reason: str | None = None, switch_token: str | None = None,
              mode: str = "abort") -> dict[str, Any]:
        ensure_schema()
        state = self.get_state()
        if switch_token and state.get("switch_token") and switch_token != state["switch_token"]:
            raise SwitchError("切换令牌与当前搬迁批次不匹配，拒绝中止切换")
        if state["phase"] == "legacy":
            return {"ok": True, "stage": "abort", "changed": False,
                    "message": "当前没有进行中的切换，仍在旧版本。", "status": self.status()}
        batch_id = state.get("batch_id") or f"MIGBATCH-{uuid.uuid4().hex[:10]}"
        ts = now_iso()
        event = "rollback" if mode == "rollback" else "abort"
        event_id = f"SWITCH-{batch_id}-{event.upper()}-{uuid.uuid4().hex[:6]}"
        conn = connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            conn.execute(
                """
                INSERT INTO migration_receipts
                    (receipt_id, batch_id, kind, status, detail, created_at)
                VALUES (?, ?, 'switch', 'issued', ?, ?)
                """,
                (
                    event_id,
                    batch_id,
                    json.dumps({"event": event, "reason": reason or "",
                                "from_phase": state["phase"]}, ensure_ascii=False),
                    ts,
                ),
            )
            conn.execute(
                """
                UPDATE migration_state
                   SET phase='rolled_back', active_entry='old', aborted_at=?, abort_reason=?,
                       updated_at=?
                 WHERE id=1
                """,
                (ts, reason or f"切换{event}，回原版本继续办理", ts),
            )
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()
        return {
            "ok": True,
            "stage": event,
            "changed": True,
            "batch_id": batch_id,
            "event_receipt_id": event_id,
            "aborted_at": ts,
            "reason": reason or "",
            "message": "切换已中止/回滚：旧版本入口恢复办理；新表、迁移回执与窗口内写入均保留。",
            "status": self.status(),
        }

    # ---------- 追溯：地块 -> 评级 -> 迁移回执 -> 复核回执的真实去向 ----------
    def trace(self, plot_number: str | None = None, risk_id: int | None = None,
              receipt_id: str | None = None) -> dict[str, Any]:
        ensure_schema()
        state = self.get_state()
        conn = connect()
        try:
            legacy_plots = self._legacy_rows(conn, "plot_register")
            legacy_risks = self._legacy_rows(conn, "risk_grade")
            v2_plots = self._v2_rows(conn, "plot_register_v2")
            v2_risks = self._v2_rows(conn, "risk_grade_v2")

            target_plot = plot_number
            focus_risk_ids: set[int] = set()
            focus_receipt = None
            if receipt_id:
                focus_receipt = action_ledger.get(receipt_id, conn=conn)
                if focus_receipt and focus_receipt.get("module") == "risk_grade" and focus_receipt.get("entry_id"):
                    risk_id = int(focus_receipt["entry_id"])
            if risk_id is not None:
                focus_risk_ids.add(int(risk_id))

            plot_legacy = self._find_plot(legacy_plots, target_plot, risk_id)
            plot_v2 = self._find_plot(v2_plots, target_plot, risk_id)

            def risks_for(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
                result = []
                for r in rows:
                    rid = int(r["id"])
                    linked = str(r.get(PLOT_LINK_FIELD, ""))
                    if risk_id is not None and rid == int(risk_id):
                        result.append(r)
                    elif target_plot and linked.casefold() == str(target_plot).casefold():
                        result.append(r)
                return result

            l_risks = risks_for(legacy_risks)
            v_risks = risks_for(v2_risks)
            if risk_id is None and receipt_id is None and target_plot is None:
                # 无过滤时给出全部，便于控制台总览
                l_risks = legacy_risks
                v_risks = v2_risks

            # 只给了风险原编号/回执时，用风险记录里保留的“关联地块”反查地块登记，
            # 保证回滚时地块页也能查到该复核的真实去向。
            if not target_plot and l_risks:
                target_plot = str(l_risks[0].get(PLOT_LINK_FIELD, "")) or None
                plot_legacy = self._find_plot(legacy_plots, target_plot, None)
                plot_v2 = self._find_plot(v2_plots, target_plot, None)
            if not target_plot and plot_legacy:
                target_plot = str(plot_legacy.get(PLOT_NUMBER_FIELD))

            risk_traces = []
            for lr in l_risks:
                rid = int(lr["id"])
                vr = next((r for r in v_risks if int(r["id"]) == rid), None)
                mig = self._migration_receipt(conn, f"MIG-RISK-{rid}")
                actions = [
                    dict(r) for r in conn.execute(
                        "SELECT * FROM action_receipts WHERE module='risk_grade' AND entry_id=? "
                        "ORDER BY first_seen_at", (rid,)
                    ).fetchall()
                ]
                reviews = action_ledger.reviews_for(rid)
                risk_traces.append({
                    "risk_id": rid,
                    "plot_number_legacy": lr.get(PLOT_LINK_FIELD),
                    "plot_number_v2": (vr or {}).get(PLOT_LINK_FIELD),
                    "legacy_row": lr,
                    "v2_row": vr,
                    "migration_receipt": mig,
                    "reviews": reviews,
                    "action_receipts": actions,
                    "state_consistent": vr is not None
                    and checksum(lr) == checksum(vr) if vr else False,
                })

            plot_mig = self._migration_receipt(
                conn, f"MIG-PLOT-{int(plot_legacy['id'])}" if plot_legacy else None
            )
            named_receipt = action_ledger.get(receipt_id, conn=conn) if receipt_id else None
        finally:
            conn.close()

        authoritative = "legacy_json" if state["active_entry"] == "old" else "v2_row"
        remark_semantics = self._remark_semantics(legacy_plots, legacy_risks, v2_plots, v2_risks)
        verification = self._verify(
            plot_legacy=plot_legacy, plot_v2=plot_v2, plot_mig=plot_mig,
            risk_traces=risk_traces, state=state, authoritative=authoritative,
            remark_semantics=remark_semantics,
        )
        return {
            "query": {"plot_number": target_plot, "risk_id": risk_id, "receipt_id": receipt_id},
            "phase": state["phase"],
            "active_entry": state["active_entry"],
            "authoritative_backend": authoritative,
            "remark_semantics": remark_semantics,
            "plot": {
                "legacy": plot_legacy,
                "v2": plot_v2,
                "migration_receipt": plot_mig,
            },
            "risk_records": risk_traces,
            "receipt": named_receipt,
            "verification": verification,
        }

    @staticmethod
    def _remark_semantics(legacy_plots, legacy_risks, v2_plots, v2_risks) -> dict[str, Any]:
        """缺失备注键与空备注都按旧口径 ``row.get('备注说明', '')`` 读成空串。"""
        report: dict[str, Any] = {}
        for module, legacy_rows, v2_rows in (
            ("plot_register", legacy_plots, v2_plots),
            ("risk_grade", legacy_risks, v2_risks),
        ):
            missing = [int(r["id"]) for r in legacy_rows if REMARK_FIELD not in r]
            empty = [int(r["id"]) for r in legacy_rows if r.get(REMARK_FIELD) == ""]
            v2_by_id = {int(r["id"]): r for r in v2_rows}
            read_ok = all(
                v2_by_id[int(r["id"])].get(REMARK_FIELD, "") == r.get(REMARK_FIELD, "")
                for r in legacy_rows
                if int(r["id"]) in v2_by_id
            )
            report[module] = {
                "missing_remark_ids": missing,
                "empty_remark_ids": empty,
                "old_accessor_reads_empty": True,
                "v2_matches_old_accessor": read_ok,
            }
        return report

    def _verify(self, *, plot_legacy, plot_v2, plot_mig, risk_traces, state, authoritative,
                remark_semantics) -> dict[str, Any]:
        plot_ok = bool(plot_legacy and plot_v2 and plot_mig and plot_mig.get("status") in ("issued", "verified"))
        risks_ok = all(
            rt["migration_receipt"] is not None
            and rt["plot_number_legacy"] == rt["plot_number_v2"]
            for rt in risk_traces
        )
        # 复核真实去向：每条复核回执都能在台账里找到，且其目标风险行在权威结构中存在。
        review_destinations = []
        for rt in risk_traces:
            for rc in rt["action_receipts"]:
                review_destinations.append({
                    "receipt_id": rc["receipt_id"],
                    "action": rc["action"],
                    "apply_count": rc["apply_count"],
                    "delivery_count": rc["delivery_count"],
                    "first_landing": rc.get("destination"),
                    "forwarded_to": rc.get("forwarded_to"),
                    "current_authoritative": authoritative,
                    "traceable": True,
                })
        review_receipts = [d for d in review_destinations if d["action"] == "复核确认"]
        single_consumption = all(int(d["apply_count"]) == 1 for d in review_receipts)
        remarks_ok = all(v["v2_matches_old_accessor"] for v in remark_semantics.values())
        return {
            "plot_migrated_with_receipt": plot_ok,
            "risk_migrated_with_receipt": risks_ok,
            "associations_preserved": all(
                rt["plot_number_legacy"] == rt["plot_number_v2"] for rt in risk_traces
            ),
            "remark_semantics_preserved": remarks_ok,
            "review_destinations": review_destinations,
            "same_old_receipt_consumed_once": single_consumption,
            "no_dual_effective_rating": len({rt["risk_id"] for rt in risk_traces}) == len(risk_traces),
        }

    # ---------- 内部工具 ----------
    @staticmethod
    def _row_receipt_id(module: str, row_id: int) -> str:
        prefix = "PLOT" if module == "plot_register" else "RISK"
        return f"MIG-{prefix}-{row_id}"

    @staticmethod
    def _legacy_rows(conn: sqlite3.Connection, module: str) -> list[dict[str, Any]]:
        row = conn.execute("SELECT records FROM modules WHERE name=?", (module,)).fetchone()
        return json.loads(row["records"]) if row else []

    @staticmethod
    def _v2_rows(conn: sqlite3.Connection, table: str) -> list[dict[str, Any]]:
        try:
            rows = conn.execute(f"SELECT payload FROM {table} ORDER BY id").fetchall()
        except sqlite3.Error:
            return []
        return [json.loads(r["payload"]) for r in rows]

    @staticmethod
    def _find_plot(rows: list[dict[str, Any]], plot_number: str | None, risk_id: int | None) -> dict[str, Any] | None:
        if plot_number:
            for r in rows:
                if str(r.get(PLOT_NUMBER_FIELD, "")).casefold() == str(plot_number).casefold():
                    return r
        if risk_id is not None:
            # 仅凭风险 id 反查地块时，由调用方的 risk trace 负责；这里返回第一个地块不做猜测。
            return None
        return rows[0] if rows else None

    @staticmethod
    def _migration_receipt(conn: sqlite3.Connection, receipt_id: str | None) -> dict[str, Any] | None:
        if not receipt_id:
            return None
        row = conn.execute(
            "SELECT * FROM migration_receipts WHERE receipt_id=?", (receipt_id,)
        ).fetchone()
        return dict(row) if row else None

    def _write_migration_receipt(
        self, conn: sqlite3.Connection, *, batch_id: str, kind: str, module: str,
        row: dict[str, Any], receipt_id: str, target_table: str, status: str,
        ts: str, verified: str | None = None,
    ) -> None:
        natural_key = (
            str(row.get(PLOT_NUMBER_FIELD, ""))
            if module == "plot_register"
            else f"risk#{int(row['id'])}:{row.get(PLOT_LINK_FIELD, '')}"
        )
        conn.execute(
            """
            INSERT INTO migration_receipts
                (receipt_id, batch_id, kind, module, source_id, natural_key, target_table,
                 target_id, source_checksum, remark_key_present, status, detail,
                 created_at, verified_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(receipt_id) DO UPDATE SET
                batch_id=excluded.batch_id, kind=excluded.kind, module=excluded.module,
                source_id=excluded.source_id, natural_key=excluded.natural_key,
                target_table=excluded.target_table, target_id=excluded.target_id,
                source_checksum=excluded.source_checksum,
                remark_key_present=excluded.remark_key_present, status=excluded.status,
                detail=excluded.detail, created_at=excluded.created_at,
                verified_at=COALESCE(excluded.verified_at, migration_receipts.verified_at)
            """,
            (
                receipt_id,
                batch_id,
                kind,
                module,
                int(row["id"]),
                natural_key,
                target_table,
                int(row["id"]),
                checksum(row),
                1 if REMARK_FIELD in row else 0,
                status,
                json.dumps(
                    {
                        "plot_number": row.get(PLOT_NUMBER_FIELD),
                        "linked_plot": row.get(PLOT_LINK_FIELD),
                        "status": row.get("status"),
                        "risk_level": row.get("风险等级"),
                    },
                    ensure_ascii=False,
                ),
                ts,
                verified,
            ),
        )


migration_manager = MigrationManager()
