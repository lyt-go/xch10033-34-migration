"""搬迁切换命令行：供脚本化演练与运维使用，HTTP 接口与 CLI 共用同一个 Manager。

用法（WORKBENCH_DB 指定同一个 SQLite 库）：
    python -m app.migration.cli status
    python -m app.migration.cli snapshot [--batch-id B]
    python -m app.migration.cli commit [--token T]
    python -m app.migration.cli abort [--reason ...] [--rollback] [--token T]
    python -m app.migration.cli trace [--plot PLOT-001] [--risk-id 2] [--receipt RCP-...]
    python -m app.migration.cli receipts [--module risk_grade]
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

# 允许从 backend 目录直接运行，也允许把仓库根加入 PYTHONPATH。
if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
    os.chdir(Path(__file__).resolve().parents[2])  # 让默认 runtime/ 落在 backend 下

from app.migration.ledger import action_ledger  # noqa: E402
from app.migration.manager import SwitchError, migration_manager  # noqa: E402
from app.migration.schema import ensure_schema  # noqa: E402


def _print(obj: object) -> None:
    print(json.dumps(obj, ensure_ascii=False, indent=2, default=str))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="地块登记/风险分级 JSON 存量 -> 逐行新版本迁移与切换")
    parser.add_argument("--db", help="SQLite 路径（等价于 WORKBENCH_DB）")
    sub = parser.add_subparsers(dest="cmd", required=True)

    sub.add_parser("status")
    sub.add_parser("schema")

    p_snap = sub.add_parser("snapshot")
    p_snap.add_argument("--batch-id")

    p_commit = sub.add_parser("commit")
    p_commit.add_argument("--token")

    p_abort = sub.add_parser("abort")
    p_abort.add_argument("--reason", default="")
    p_abort.add_argument("--token")
    p_abort.add_argument("--rollback", action="store_true", help="按回原版本语义记录")

    p_trace = sub.add_parser("trace")
    p_trace.add_argument("--plot")
    p_trace.add_argument("--risk-id", type=int)
    p_trace.add_argument("--receipt")

    p_rec = sub.add_parser("receipts")
    p_rec.add_argument("--module")
    p_rec.add_argument("--entry-id", type=int)
    p_rec.add_argument("--limit", type=int, default=100)

    args = parser.parse_args(argv)
    if args.db:
        os.environ["WORKBENCH_DB"] = args.db

    ensure_schema()
    try:
        if args.cmd == "status":
            _print(migration_manager.status())
        elif args.cmd == "schema":
            print("schema ensured at", os.environ.get("WORKBENCH_DB", "runtime/workbench.sqlite3"))
        elif args.cmd == "snapshot":
            _print(migration_manager.snapshot(batch_id=args.batch_id))
        elif args.cmd == "commit":
            _print(migration_manager.commit(switch_token=args.token))
        elif args.cmd == "abort":
            _print(migration_manager.abort(
                reason=args.reason, switch_token=args.token,
                mode="rollback" if args.rollback else "abort",
            ))
        elif args.cmd == "trace":
            _print(migration_manager.trace(
                plot_number=args.plot, risk_id=args.risk_id, receipt_id=args.receipt))
        elif args.cmd == "receipts":
            _print(action_ledger.list_receipts(module=args.module, entry_id=args.entry_id, limit=args.limit))
    except SwitchError as exc:
        print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
