#!/usr/bin/env python3
"""端到端场景演练：老库 PLOT-001 与风险记录 2 作为存量，搬迁窗口内在旧页提交第三条复核，
重开新版页面按原编号查询，然后中止一次切换并验证同一旧回执在两个版本只消费一次。

会真实启动两个 uvicorn 进程（旧入口 WORKBENCH_ENTRY=old / 新入口 WORKBENCH_ENTRY=new），
共用同一个 SQLite 库，全部断言通过则退出码 0。

用法：
    python scripts/run_migration_scenario.py [--data-dir /tmp/soil-migration-scenario] \
        [--python /workspace/backend/.venv/bin/python] [--keep]
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import signal
import sqlite3
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

BACKEND = Path("/workspace/backend")
sys.path.insert(0, str(BACKEND))
from app.seed import SEED_ROWS  # noqa: E402

# ---------- 极小 HTTP 客户端（仅标准库） ----------

def http(method: str, url: str, body=None, headers=None, timeout: int = 20):
    data = json.dumps(body, ensure_ascii=False).encode("utf-8") if body is not None else None
    req = urllib.request.Request(
        url, data=data, method=method,
        headers={"Content-Type": "application/json; charset=utf-8", **(headers or {})},
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8")
            return resp.status, json.loads(raw) if raw else {}
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8", "replace")
        try:
            return exc.code, json.loads(raw)
        except json.JSONDecodeError:
            return exc.code, {"_raw": raw}


class Server:
    def __init__(self, name: str, port: int, db: Path, entry: str, py: str, log_dir: Path):
        self.name, self.port, self.db, self.entry = name, port, db, entry
        self.py = py
        self.log_path = log_dir / f"server-{name}-{port}.log"
        self.log_f = open(self.log_path, "w", encoding="utf-8")
        env = {
            **os.environ,
            "WORKBENCH_DB": str(db),
            "WORKBENCH_ENTRY": entry,
            "PYTHONPATH": str(BACKEND),
            "PYTHONUNBUFFERED": "1",
        }
        self.proc = subprocess.Popen(
            [py, "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1",
             "--port", str(port), "--log-level", "info"],
            cwd=str(BACKEND), env=env, stdout=self.log_f,
            stderr=subprocess.STDOUT, start_new_session=True,
        )

    def base(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    def wait_health(self, timeout: float = 45.0) -> dict:
        deadline = time.time() + timeout
        last = None
        while time.time() < deadline:
            try:
                status, body = http("GET", f"{self.base()}/api/health", timeout=3)
                if status == 200 and body.get("ok"):
                    return body
                last = body
            except Exception as exc:  # 启动中
                last = str(exc)
            time.sleep(0.4)
        raise RuntimeError(f"{self.name} ({self.port}) 健康检查超时；最后状态：{last}\n日志：{self.log_path}")

    def stop(self) -> None:
        if self.proc.poll() is None:
            try:
                os.killpg(os.getpgid(self.proc.pid), signal.SIGTERM)
                self.proc.wait(timeout=10)
            except Exception:
                try:
                    os.killpg(os.getpgid(self.proc.pid), signal.SIGKILL)
                except Exception:
                    pass
        self.log_f.close()


# ---------- 老库构造：完全复刻 v1 的 modules 整段 JSON 格式 ----------

def build_legacy_db(db: Path, extra_risk=None, extra_plot=None) -> None:
    db.parent.mkdir(parents=True, exist_ok=True)
    for suffix in ("", "-wal", "-shm"):
        p = Path(str(db) + suffix)
        if p.exists():
            p.unlink()
    conn = sqlite3.connect(str(db))
    try:
        conn.execute("CREATE TABLE modules (name TEXT PRIMARY KEY, records TEXT NOT NULL)")
        rows = {k: [dict(r) for r in v] for k, v in SEED_ROWS.items()}
        if extra_risk:
            rows["risk_grade"].extend(extra_risk)
        if extra_plot:
            rows["plot_register"].extend(extra_plot)
        conn.executemany(
            "INSERT INTO modules (name, records) VALUES (?, ?)",
            [(name, json.dumps(records, ensure_ascii=False)) for name, records in rows.items()],
        )
        conn.commit()
    finally:
        conn.close()


EDGE_RISK = [
    {"id": 901, "status": "低风险", "pending": False, "abnormal": False,
     "关联地块": "PLOT-901", "污染物种类": "镉", "污染程度": "轻微污染",
     "风险等级": "低风险", "管控建议": "保持监测", "评级人": "赵博文", "评级日期": "2026-08-01"},
    # 注意：901 刻意没有「备注说明」键；902 的备注为空串
    {"id": 902, "status": "低风险", "pending": False, "abnormal": False,
     "关联地块": "PLOT-902", "污染物种类": "汞", "污染程度": "轻微污染",
     "风险等级": "低风险", "管控建议": "保持监测", "评级人": "赵博文", "评级日期": "2026-08-02",
     "备注说明": ""},
]
EDGE_PLOT = [
    {"id": 901, "status": "已登记", "pending": True, "abnormal": False,
     "地块编号": "PLOT-901", "地块位置": "边缘测试地块A", "地块类型": "农用地",
     "地块面积": "1000㎡", "历史用途": "种植", "权属单位": "测试单位",
     "登记日期": "2026-08-01"},  # 无备注键
    {"id": 902, "status": "已登记", "pending": True, "abnormal": False,
     "地块编号": "PLOT-902", "地块位置": "边缘测试地块B", "地块类型": "农用地",
     "地块面积": "2000㎡", "历史用途": "种植", "权属单位": "测试单位",
     "登记日期": "2026-08-02", "备注说明": ""},
]


class Report:
    def __init__(self):
        self.failures: list[str] = []
        self.passes = 0
        self.lines: list[str] = []

    def check(self, cond: bool, label: str, detail: str = "") -> None:
        tag = "PASS" if cond else "FAIL"
        line = f"[{tag}] {label}" + (f"  -- {detail}" if detail and not cond else "")
        print(line, flush=True)
        self.lines.append(line)
        if cond:
            self.passes += 1
        else:
            self.failures.append(f"{label} :: {detail}")

    def banner(self, title: str) -> None:
        bar = "=" * 72
        print(f"\n{bar}\n{title}\n{bar}", flush=True)
        self.lines.append(f"\n{bar}\n{title}\n{bar}")

    def info(self, msg: str) -> None:
        print(f"    · {msg}", flush=True)
        self.lines.append(f"    · {msg}")


def action(server: Server, risk_id: int, receipt: str, action_name: str = "复核确认",
           extra: dict | None = None, headers: dict | None = None):
    body = {"action": action_name, "receipt_id": receipt, **(extra or {})}
    return http("POST", f"{server.base()}/api/risk_grade/{risk_id}/actions", body, headers=headers)


def run_cycle_a(data_dir: Path, py: str, rep: Report, keep: bool) -> None:
    rep.banner("场景 A（主线）：搬迁窗口内第三条复核 -> 新版按原编号查询 -> 中止切换 -> 双版本重投")
    db = data_dir / "cycle-a.sqlite3"
    build_legacy_db(db, extra_risk=EDGE_RISK, extra_plot=EDGE_PLOT)
    rep.info(f"老库已构造（modules 整段 JSON）：{db}")

    old = Server("old-a", 8011, db, "old", py, data_dir)
    new = Server("new-a", 8012, db, "new", py, data_dir)
    try:
        h_old = old.wait_health()
        rep.check(h_old.get("entry") == "old" and h_old.get("phase") == "legacy",
                  "旧入口启动且处于 legacy/old", str(h_old))

        # 前置两次复核，使搬迁窗口内的 OLD-REVIEW-003 成为风险记录 2 的第三条复核
        s1, b1 = action(old, 2, "OLD-REVIEW-001", extra={"reviewer": "赵博文"})
        rep.check(s1 == 200 and b1.get("ok") and not b1.get("replayed"), "前两次复核 1/2 已在旧页受理",
                  f"{s1} {b1}")
        s2, b2 = action(old, 2, "OLD-REVIEW-002", extra={"reviewer": "赵博文"})
        rep.check(s2 == 200 and b2.get("ok"), "前两次复核 2/2 已在旧页受理", f"{s2} {b2}")

        # 存量搬迁：读取旧模块、写逐行新表与迁移回执（此时切换尚未提交）
        st, snap = http("POST", f"{old.base()}/api/migration/snapshot", {})
        rep.check(st == 200 and snap.get("ok"), "搬迁快照完成并生成批次/令牌", f"{st} {snap}")
        batch, token = snap["batch_id"], snap["switch_token"]
        rep.info(f"批次 {batch}，切换令牌 {token}")
        st, status = http("GET", f"{old.base()}/api/migration/status")
        rep.check(status["phase"] == "staging" and status["active_entry"] == "old",
                  "快照后阶段=staging，权威入口仍为旧版本", str(status["phase"]))
        rep.check(status["counts"]["v2_rows"]["plot_register"] == 7
                  and status["counts"]["v2_rows"]["risk_grade"] == 7,
                  "新逐行表各 7 行（5 存量 + 2 备注口径边界行）", str(status["counts"]["v2_rows"]))

        # 新入口进程已在构造时启动（首次启动）；先在旧页送交第三条复核，还原滚动窗口
        s3, b3 = action(old, 2, "OLD-REVIEW-003",
                        extra={"reviewer": "办事人·周敏", "review_result": "高风险",
                               "opinion": "第三条复核：检测线齐全，维持高风险并纳入管控"})
        rep.check(s3 == 200 and b3.get("ok") and b3.get("receipt_id") == "OLD-REVIEW-003"
                  and not b3.get("replayed"), "搬迁窗口内旧页第三条复核被受理（旧回执 OLD-REVIEW-003）",
                  f"{s3} {b3}")
        row3 = b3.get("entry") or {}
        rep.check(row3.get("id") == 2 and row3.get("关联地块") == "PLOT-002",
                  "第三条复核仍挂在原风险记录 2 / 原关联地块 PLOT-002（未被改到 PLOT-001）",
                  json.dumps(row3, ensure_ascii=False)[:300])
        rep.check(row3.get("status") == "高风险" and row3.get("风险等级") == "高风险",
                  "复核结果生效：风险状态与中文风险等级同步为高风险", f"status={row3.get('status')} level={row3.get('风险等级')}")

        h_new = new.wait_health()
        rep.check(h_new.get("entry") == "new", "新入口完成首次启动（WORKBENCH_ENTRY=new）", str(h_new))

        # 旧回执在旧入口可回查，落点是旧 JSON 模块
        st, rcpt_old = http("GET", f"{old.base()}/api/receipts/OLD-REVIEW-003")
        rep.check(st == 200 and rcpt_old["receipt"]["state"] == "applied"
                  and rcpt_old["receipt"]["destination"] == "modules:risk_grade#2",
                  "旧入口已受理回执可回查，首次落点 modules:risk_grade#2", json.dumps(rcpt_old, ensure_ascii=False)[:300])
        reviews = rcpt_old.get("reviews", [])
        r3_review = next((rv for rv in reviews if rv.get("receipt_id") == "OLD-REVIEW-003"), None)
        rep.check(len(reviews) == 3 and r3_review is not None and r3_review["seq"] == 3,
                  "风险记录 2 共三条复核事件，OLD-REVIEW-003 序号为 3（第三条复核）",
                  str([(r.get("seq"), r.get("receipt_id")) for r in reviews]))

        # 完成切换：最终追平窗口写入并翻转新入口
        st, commit = http("POST", f"{new.base()}/api/migration/commit", {"switch_token": token})
        rep.check(st == 200 and commit.get("ok") and commit["stage"] == "commit",
                  "新入口提交切换，窗口内写入被追平", f"{st} {commit}")
        rep.check(any(f["receipt_id"] == "OLD-REVIEW-003" for f in commit.get("forwarded_receipts", [])),
                  "OLD-REVIEW-003 落点转发到 risk_grade_v2#2", str(commit.get("forwarded_receipts")))

        # ---- 重开新版页面，按原编号查询 ----
        st, r2_new = http("GET", f"{new.base()}/api/risk_grade/2")
        rep.check(st == 200 and r2_new.get("id") == 2, "新版页面按原编号查到风险记录 2", f"{st}")
        rep.check(r2_new.get("status") == "高风险" and r2_new.get("风险等级") == "高风险"
                  and r2_new.get("关联地块") == "PLOT-002",
                  "新版风险 2 保留原 ID/中文状态/地块关联且含第三条复核结果",
                  json.dumps(r2_new, ensure_ascii=False)[:300])

        st, listed = http("GET", f"{new.base()}/api/risk_grade?size=200")
        items = listed.get("items", [])
        ids = [r.get("id") for r in items]
        rep.check(len(ids) == len(set(ids)) and len(items) == 7,
                  "新版风险列表每条原记录仅一条有效评级（无新旧双份）", f"ids={ids}")
        r2_listed = next((r for r in items if r["id"] == 2), None)
        rep.check(r2_listed is not None and r2_listed["关联地块"] == "PLOT-002",
                  "列表中风险 2 关联地块仍为 PLOT-002，未覆盖另一个地块")

        st, plot1 = http("GET", f"{new.base()}/api/plot_register/1")
        rep.check(st == 200 and plot1.get("地块编号") == "PLOT-001"
                  and plot1.get("地块位置") == "城南化工区A-12号地块",
                  "新版按原编号查到 PLOT-001 且中文字段完整保留", json.dumps(plot1, ensure_ascii=False)[:200])

        st, trace_plot = http("GET", f"{new.base()}/api/migration/trace?plot=PLOT-001")
        rep.check(trace_plot["plot"]["migration_receipt"]["receipt_id"] == "MIG-PLOT-1",
                  "PLOT-001 持有地块迁移回执 MIG-PLOT-1")
        p1_risk_ids = [rt["risk_id"] for rt in trace_plot["risk_records"]]
        rep.check(1 in p1_risk_ids and all(rt["migration_receipt"] for rt in trace_plot["risk_records"]),
                  "PLOT-001 的评级均有评级迁移回执并由风险分级核对", str(p1_risk_ids))
        rep.check(trace_plot["verification"]["plot_migrated_with_receipt"]
                  and trace_plot["verification"]["no_dual_effective_rating"]
                  and trace_plot["verification"]["associations_preserved"],
                  "追溯校验：回执齐备/关联不变/无双重有效评级", json.dumps(trace_plot["verification"], ensure_ascii=False)[:400])

        st, trace_r2 = http("GET", f"{new.base()}/api/migration/trace?risk_id=2")
        all_dests = [d for rt in trace_r2["risk_records"] for d in
                     [{"receipt_id": a["receipt_id"], "first_landing": a.get("destination"),
                       "forwarded_to": a.get("forwarded_to"), "apply_count": a["apply_count"]}
                      for a in rt["action_receipts"]]]
        d3 = next((d for d in all_dests if d["receipt_id"] == "OLD-REVIEW-003"), None)
        rep.check(d3 is not None and d3["first_landing"] == "modules:risk_grade#2"
                  and d3["forwarded_to"] == "risk_grade_v2#2" and d3["apply_count"] == 1,
                  "按风险原编号追溯到第三条复核的真实去向（旧 JSON -> 新逐行表）", str(d3))

        # 备注旧口径：缺键 / 空串
        st, r901 = http("GET", f"{new.base()}/api/risk_grade/901")
        st2, r902 = http("GET", f"{new.base()}/api/risk_grade/902")
        rep.check(st == 200 and "备注说明" not in r901 and r901.get("备注说明", "") == "",
                  "缺失「备注说明」键的记录仍按旧口径读为空（不补造键）", f"keys={list(r901.keys())}")
        rep.check(st2 == 200 and r902.get("备注说明") == "",
                  "空备注记录仍读到空串", repr(r902.get("备注说明")))
        st, tr = http("GET", f"{new.base()}/api/migration/trace?risk_id=901")
        sem = tr["remark_semantics"]["risk_grade"]
        rep.check(901 in sem["missing_remark_ids"] and 902 in sem["empty_remark_ids"]
                  and sem["v2_matches_old_accessor"], "迁移追溯显式确认缺备注/空备注口径一致", str(sem))

        # ---- 中止一次切换（回原版本） ----
        st, ab = http("POST", f"{old.base()}/api/migration/abort",
                      {"mode": "rollback", "reason": "演练：中止切换，回原版本继续办理"})
        rep.check(st == 200 and ab.get("ok") and ab["status"]["phase"] == "rolled_back"
                  and ab["status"]["active_entry"] == "old",
                  "中止切换成功，状态回到 rolled_back/old", f"{st} {ab.get('status', {}).get('phase')}")
        st, status2 = http("GET", f"{old.base()}/api/migration/status")
        rep.check(status2["counts"]["v2_rows"]["risk_grade"] == 7
                  and status2["counts"]["migration_receipts"]["plot"] == 7
                  and status2["counts"]["migration_receipts"]["risk"] == 7,
                  "回滚后新表与全部迁移回执仍在（已确认迁移数据不消失）", str(status2["counts"]))

        # ---- 验证重投：同一旧回执分别重投旧入口、新入口、redeliver 端点 ----
        st, replay_old = action(old, 2, "OLD-REVIEW-003")
        rep.check(st == 200 and replay_old.get("replayed") and replay_old.get("ok"),
                  "R3 重投旧入口：命中回执，返回首次结果", replay_old.get("message", ""))
        st, replay_new = action(new, 2, "OLD-REVIEW-003")
        rep.check(st == 200 and replay_new.get("replayed") and replay_new.get("ok"),
                  "R3 重投新入口：同一旧回执跨版本回查成功", replay_new.get("message", ""))
        st, redel = http("POST", f"{new.base()}/api/receipts/OLD-REVIEW-003/redeliver")
        rep.check(st == 200 and redel.get("replayed"), "redeliver 端点重投同样只回查不执行", f"{st}")

        st, rcpt_after_old = http("GET", f"{old.base()}/api/receipts/OLD-REVIEW-003")
        st2, rcpt_after_new = http("GET", f"{new.base()}/api/receipts/OLD-REVIEW-003")
        r = rcpt_after_old["receipt"]
        rep.check(r["apply_count"] == 1, "数据库回执 apply_count 恒为 1（业务效果只消费一次）", str(r["apply_count"]))
        rep.check(r["delivery_count"] == 4, "回执投递计数=首次+3次重投=4", str(r["delivery_count"]))
        rep.check(rcpt_after_new["receipt"]["receipt_id"] == "OLD-REVIEW-003",
                  "两个版本回查的是同一条旧回执")
        conn = sqlite3.connect(str(db))
        try:
            n_reviews = conn.execute(
                "SELECT COUNT(*) FROM risk_reviews WHERE receipt_id='OLD-REVIEW-003'").fetchone()[0]
            seq3 = conn.execute("SELECT seq FROM risk_reviews WHERE receipt_id='OLD-REVIEW-003'").fetchone()
            n_risk = conn.execute("SELECT COUNT(*) FROM risk_grade_v2").fetchone()[0]
            n_legacy_risk = json.loads(conn.execute(
                "SELECT records FROM modules WHERE name='risk_grade'").fetchone()[0])
            legacy_r2 = next(x for x in n_legacy_risk if x["id"] == 2)
            v2_r2 = json.loads(conn.execute(
                "SELECT payload FROM risk_grade_v2 WHERE id=2").fetchone()[0])
            r1_untouched = json.loads(conn.execute(
                "SELECT records FROM modules WHERE name='risk_grade'").fetchone()[0])
            r1 = next(x for x in r1_untouched if x["id"] == 1)
        finally:
            conn.close()
        rep.check(n_reviews == 1 and seq3[0] == 3, "R3 仅生成一条复核事件且序号=3（重投不生成第二条评级/复核）",
                  f"reviews={n_reviews} seq={seq3}")
        rep.check(n_risk == 7, "新版本风险记录总数未因重投增加", str(n_risk))
        rep.check(legacy_r2["status"] == "高风险" and legacy_r2["关联地块"] == "PLOT-002",
                  "旧库风险 2 复核效果保留且地块关联正确")
        rep.check(v2_r2["status"] == "高风险", "新表风险 2 状态一致")
        rep.check(r1["关联地块"] == "PLOT-001" and r1["status"] == "高风险",
                  "PLOT-001 的风险记录 1 全程未被串单覆盖")

        # 回滚后旧版本继续办理新复核 R4，随后重新切换，写入不得丢失
        st, r4 = action(old, 2, "OLD-REVIEW-004", extra={"reviewer": "办事人·周敏"})
        rep.check(st == 200 and r4.get("ok") and not r4.get("replayed"), "回滚后旧页可继续办理（R4 受理）", f"{st} {r4}")
        st, recom = http("POST", f"{old.base()}/api/migration/commit", {})
        rep.check(st == 200 and recom.get("ok") and recom["stage"] == "commit",
                  "再次完成切换，回滚期间写入被追平", f"{st} {recom.get('detail','')}")
        st, r2_final = http("GET", f"{new.base()}/api/risk_grade/2")
        rep.check(r2_final.get("status") == "高风险", "重切后新版仍按原编号看到风险 2 的最新复核状态")
        st, trace_final = http("GET", f"{new.base()}/api/migration/trace?receipt_id=OLD-REVIEW-004")
        rep.check(st == 200 and trace_final["receipt"]["receipt_id"] == "OLD-REVIEW-004"
                  and trace_final["verification"]["same_old_receipt_consumed_once"],
                  "R4 去向可追溯且同样只消费一次")

    finally:
        if not keep:
            old.stop()
            new.stop()
        else:
            rep.info("--keep：保留两个服务进程与日志，端口 8011/8012 仍在监听")


def run_cycle_b(data_dir: Path, py: str, rep: Report) -> None:
    rep.banner("场景 B（时序）：快照后、提交前中止切换 -> 旧回执重投 -> 再提交追平")
    db = data_dir / "cycle-b.sqlite3"
    build_legacy_db(db)
    old = Server("old-b", 8021, db, "old", py, data_dir)
    new = Server("new-b", 8022, db, "new", py, data_dir)
    try:
        old.wait_health()
        new.wait_health()
        st, snap = http("POST", f"{old.base()}/api/migration/snapshot", {})
        rep.check(st == 200, "B：快照搬迁完成", f"{st}")
        st, b3 = action(old, 2, "OLD-B-R3", extra={"reviewer": "备用办事员"})
        rep.check(st == 200 and b3.get("ok") and not b3.get("replayed"), "B：窗口内旧页送交复核 OLD-B-R3", f"{st} {b3}")
        # 不提交，直接中止切换（切换失败回原版本）
        st, ab = http("POST", f"{old.base()}/api/migration/abort",
                      {"mode": "abort", "reason": "B：提交前中止"})
        rep.check(st == 200 and ab["status"]["phase"] == "rolled_back", "B：提交前中止成功", f"{st}")
        # 旧库中复核已确认生效
        conn = sqlite3.connect(str(db))
        legacy = json.loads(conn.execute("SELECT records FROM modules WHERE name='risk_grade'").fetchone()[0])
        r2 = next(x for x in legacy if x["id"] == 2)
        conn.close()
        rep.check(r2["status"] == "高风险", "B：已确认的迁移期间写入在中止后仍在旧库", r2["status"])
        # 新入口（仍在运行，读 staging 新表）重投同一旧回执：幂等返回，不重复执行
        st, rep_new = action(new, 2, "OLD-B-R3")
        rep.check(st == 200 and rep_new.get("replayed") and rep_new.get("ok"),
                  "B：新入口重投旧回执只回查", rep_new.get("message", ""))
        st, rcpt = http("GET", f"{new.base()}/api/receipts/OLD-B-R3")
        rep.check(rcpt["receipt"]["apply_count"] == 1 and rcpt["receipt"]["forwarded_to"] is None
                  and rcpt["receipt"]["destination"] == "modules:risk_grade#2",
                  "B：回执仅消费一次且尚未转发（未提交切换）", str({k: rcpt["receipt"][k] for k in ("apply_count", "forwarded_to", "destination")}))
        # 重新提交切换 -> 追平 -> 新表见到复核与去向
        st, com = http("POST", f"{old.base()}/api/migration/commit", {})
        rep.check(st == 200 and com.get("ok"), "B：重新提交切换成功", f"{st} {com.get('detail','')}")
        st, v2r2 = http("GET", f"{new.base()}/api/risk_grade/2")
        rep.check(v2r2.get("status") == "高风险", "B：追平后新入口风险 2 含复核结果", v2r2.get("status"))
        st, rep_again = action(new, 2, "OLD-B-R3")
        rep.check(rep_again.get("replayed"), "B：追平后再次重投仍不重复执行")
    finally:
        old.stop()
        new.stop()


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--data-dir", default="/tmp/soil-migration-scenario")
    parser.add_argument("--python", default="/workspace/backend/.venv/bin/python")
    parser.add_argument("--keep", action="store_true")
    args = parser.parse_args()

    data_dir = Path(args.data_dir)
    data_dir.mkdir(parents=True, exist_ok=True)
    py = args.python if Path(args.python).exists() else sys.executable
    rep = Report()
    started = time.strftime("%Y-%m-%d %H:%M:%S")
    rep.banner(f"土壤详查系统 迁移切换端到端演练  start={started}  python={py}")
    try:
        run_cycle_a(data_dir, py, rep, args.keep)
        run_cycle_b(data_dir, py, rep)
    except Exception as exc:
        import traceback
        traceback.print_exc()
        rep.check(False, "场景执行异常中断", repr(exc))

    transcript = data_dir / "transcript.txt"
    transcript.write_text("\n".join(rep.lines) + "\n", encoding="utf-8")
    print(f"\n{'#' * 72}\n结果：{rep.passes} 通过 / {len(rep.failures)} 失败")
    if rep.failures:
        print("失败项：")
        for f in rep.failures:
            print("  -", f)
        print(f"完整记录：{transcript}；服务日志：{data_dir}/server-*.log")
        return 1
    print(f"全部场景断言通过。记录：{transcript}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
