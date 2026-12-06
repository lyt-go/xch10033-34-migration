"""迁移与回执幂等核心不变量的单元测试（无需起 HTTP 服务，直接走领域+台账+管理器）。

运行（使用后端虚拟环境）：
    /workspace/backend/.venv/bin/python /workspace/tests/test_migration_core.py
或：
    cd /workspace/backend && .venv/bin/python -m unittest discover -s /workspace/tests -v

端到端双进程故事见 /workspace/scripts/run_migration_scenario.py（52 项 HTTP/数据库断言）。
"""
from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1] / "backend"
sys.path.insert(0, str(BACKEND))

# 必须在导入 app.* 之前指定一个全新的库，Store 会按旧格式 modules 写入示例存量。
DATA_DIR = Path(tempfile.mkdtemp(prefix="mig-test-"))
os.environ["WORKBENCH_DB"] = str(DATA_DIR / "test.sqlite3")
os.environ.setdefault("WORKBENCH_ENTRY", "auto")

from app.migration.actions import dispatch_action  # noqa: E402
from app.migration.ledger import ReceiptConflict, action_ledger  # noqa: E402
from app.migration.manager import migration_manager  # noqa: E402
from app.migration.runtime import generation  # noqa: E402
from app.migration.schema import connect  # noqa: E402
from app.schemas import ActionPayload  # noqa: E402
from app.store import store  # noqa: E402


def review(receipt: str, risk_id: int = 2, reviewer: str = "办事人"):
    return dispatch_action(
        "risk_grade",
        risk_id,
        ActionPayload(action="复核确认", receipt_id=receipt, reviewer=reviewer,
                     review_result="高风险", opinion=f"复核 {receipt}"),
    )


class MigrationScenarioTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.db = os.environ["WORKBENCH_DB"]

    def test_01_stock_named_entities_exist(self) -> None:
        plot = store.find("plot_register", 1)
        risk = store.find("risk_grade", 2)
        self.assertIsNotNone(plot)
        self.assertEqual(plot["地块编号"], "PLOT-001")
        self.assertIsNotNone(risk)
        self.assertEqual(risk["id"], 2)
        self.assertEqual(risk["关联地块"], "PLOT-002")  # 种子真实关联，迁移必须原样保留

    def test_02_snapshot_migrates_to_row_tables_with_receipts(self) -> None:
        os.environ["WORKBENCH_ENTRY"] = "old"
        snap = migration_manager.snapshot(batch_id="B-UNIT")
        self.assertEqual(snap["stage"], "snapshot")
        self.assertEqual(len(snap["copied"]["plot_register"]), 5)
        self.assertEqual(len(snap["copied"]["risk_grade"]), 5)
        status = migration_manager.status()
        self.assertEqual(status["phase"], "staging")
        self.assertEqual(status["counts"]["v2_rows"]["plot_register"], 5)
        self.assertEqual(status["counts"]["v2_rows"]["risk_grade"], 5)
        conn = connect(self.db)
        try:
            self.assertIsNotNone(
                conn.execute("SELECT 1 FROM migration_receipts WHERE receipt_id='MIG-PLOT-1'").fetchone()
            )
            self.assertIsNotNone(
                conn.execute("SELECT 1 FROM migration_receipts WHERE receipt_id='MIG-RISK-2'").fetchone()
            )
        finally:
            conn.close()

    def test_03_third_review_and_cross_version_replay_consume_once(self) -> None:
        os.environ["WORKBENCH_ENTRY"] = "old"
        r1 = review("UNIT-R1")
        r2 = review("UNIT-R2")
        r3 = review("UNIT-R3", reviewer="办事人·周敏")
        self.assertTrue(r1.ok and r2.ok and r3.ok)
        self.assertFalse(r3.replayed)
        # 第三条复核在 risk_reviews 中序号为 3
        reviews = action_ledger.reviews_for(2)
        self.assertEqual([r["seq"] for r in reviews], [1, 2, 3])
        self.assertEqual(next(r for r in reviews if r["receipt_id"] == "UNIT-R3")["seq"], 3)

        # 同一旧回执分别重投旧入口、新入口
        os.environ["WORKBENCH_ENTRY"] = "old"
        replay_old = review("UNIT-R3")
        os.environ["WORKBENCH_ENTRY"] = "new"
        replay_new = review("UNIT-R3")
        self.assertTrue(replay_old.replayed and replay_new.replayed)

        receipt = action_ledger.get("UNIT-R3")
        self.assertEqual(receipt["apply_count"], 1)
        self.assertEqual(receipt["delivery_count"], 3)  # 首次 + 旧重投 + 新重投
        self.assertEqual(receipt["consumed_by"], "new-v2")
        self.assertEqual(len(action_ledger.reviews_for(2)), 3)  # 没有第二条复核

        # 业务效果只发生一次：风险 2 仍只有一条状态，且关联地块未变
        os.environ["WORKBENCH_ENTRY"] = "old"
        legacy_r2 = store.find("risk_grade", 2)
        self.assertEqual(legacy_r2["status"], "高风险")
        self.assertEqual(legacy_r2["风险等级"], "高风险")
        self.assertEqual(legacy_r2["关联地块"], "PLOT-002")

    def test_04_receipt_cannot_be_reused_for_another_record(self) -> None:
        with self.assertRaises(ReceiptConflict):
            dispatch_action(
                "risk_grade", 1,
                ActionPayload(action="复核确认", receipt_id="UNIT-R3"),
            )
        # PLOT-001 名下风险记录 1 未被串单
        os.environ["WORKBENCH_ENTRY"] = "old"
        risk1 = store.find("risk_grade", 1)
        self.assertEqual(risk1["关联地块"], "PLOT-001")

    def test_05_commit_catches_window_write_and_forwards_receipt(self) -> None:
        snap_state = migration_manager.status()
        committed = migration_manager.commit(switch_token=snap_state["switch_token"])
        self.assertEqual(committed["stage"], "commit")
        self.assertTrue(any(f["receipt_id"] == "UNIT-R3" for f in committed["forwarded_receipts"]))
        self.assertEqual(migration_manager.status()["phase"], "new")
        os.environ["WORKBENCH_ENTRY"] = "auto"
        self.assertEqual(generation("risk_grade"), "v2-row")
        conn = connect(self.db)
        try:
            payload = json.loads(
                conn.execute("SELECT payload FROM risk_grade_v2 WHERE id=2").fetchone()["payload"]
            )
            forwarded = conn.execute(
                "SELECT forwarded_to FROM action_receipts WHERE receipt_id='UNIT-R3'"
            ).fetchone()["forwarded_to"]
        finally:
            conn.close()
        self.assertEqual(payload["status"], "高风险")
        self.assertEqual(forwarded, "risk_grade_v2#2")

    def test_06_abort_rollback_keeps_data_and_returns_to_old(self) -> None:
        result = migration_manager.abort(reason="单元测试中止", mode="rollback")
        self.assertTrue(result["ok"])
        status = migration_manager.status()
        self.assertEqual(status["phase"], "rolled_back")
        self.assertEqual(status["active_entry"], "old")
        os.environ["WORKBENCH_ENTRY"] = "auto"
        self.assertEqual(generation("risk_grade"), "v1-json")
        conn = connect(self.db)
        try:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM risk_grade_v2").fetchone()[0], 5)
            self.assertGreaterEqual(
                conn.execute("SELECT COUNT(*) FROM migration_receipts").fetchone()[0], 12
            )
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM action_receipts").fetchone()[0], 3)
        finally:
            conn.close()
        # 回滚后旧版本仍可继续办理新操作
        r4 = review("UNIT-R4")
        self.assertTrue(r4.ok and not r4.replayed)
        self.assertEqual(len(action_ledger.reviews_for(2)), 4)

    def test_07_missing_and_empty_remarks_use_old_read_semantics(self) -> None:
        conn = connect(self.db)
        try:
            recs = json.loads(
                conn.execute("SELECT records FROM modules WHERE name='risk_grade'").fetchone()["records"]
            )
            recs.append({"id": 901, "status": "低风险", "pending": False, "abnormal": False,
                          "关联地块": "PLOT-901", "污染物种类": "X", "污染程度": "轻",
                          "风险等级": "低风险"})  # 无备注说明键
            recs.append({"id": 902, "status": "低风险", "pending": False, "abnormal": False,
                          "关联地块": "PLOT-902", "污染物种类": "Y", "污染程度": "轻",
                          "风险等级": "低风险", "备注说明": ""})  # 空备注
            conn.execute("UPDATE modules SET records=? WHERE name='risk_grade'",
                         (json.dumps(recs, ensure_ascii=False),))
            conn.commit()
        finally:
            conn.close()
        migration_manager.snapshot(batch_id="B-REMARK")
        trace = migration_manager.trace(risk_id=901)
        sem = trace["remark_semantics"]["risk_grade"]
        self.assertIn(901, sem["missing_remark_ids"])
        self.assertIn(902, sem["empty_remark_ids"])
        self.assertTrue(sem["v2_matches_old_accessor"])
        conn = connect(self.db)
        try:
            p901 = json.loads(conn.execute("SELECT payload FROM risk_grade_v2 WHERE id=901").fetchone()["payload"])
            p902 = json.loads(conn.execute("SELECT payload FROM risk_grade_v2 WHERE id=902").fetchone()["payload"])
        finally:
            conn.close()
        self.assertNotIn("备注说明", p901)
        self.assertEqual(p901.get("备注说明", ""), "")
        self.assertEqual(p902.get("备注说明"), "")

    def test_08_trace_reports_real_destination(self) -> None:
        trace = migration_manager.trace(receipt_id="UNIT-R3")
        self.assertEqual(trace["receipt"]["receipt_id"], "UNIT-R3")
        dest = next(
            d for d in trace["verification"]["review_destinations"] if d["receipt_id"] == "UNIT-R3"
        )
        self.assertEqual(dest["first_landing"], "modules:risk_grade#2")
        self.assertEqual(dest["forwarded_to"], "risk_grade_v2#2")
        self.assertEqual(dest["apply_count"], 1)
        self.assertTrue(trace["verification"]["same_old_receipt_consumed_once"])
        # 按 PLOT-001 也能拿到地块迁移回执与该地块评级回执
        plot_trace = migration_manager.trace(plot_number="PLOT-001")
        self.assertEqual(plot_trace["plot"]["migration_receipt"]["receipt_id"], "MIG-PLOT-1")
        self.assertIn(1, [rt["risk_id"] for rt in plot_trace["risk_records"]])

    @classmethod
    def tearDownClass(cls) -> None:
        shutil.rmtree(DATA_DIR, ignore_errors=True)


if __name__ == "__main__":
    unittest.main(verbosity=2)
