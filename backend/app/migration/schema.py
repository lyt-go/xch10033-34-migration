"""迁移到新版本（逐行可更新）后的 SQLite 结构与共享回执台账。

同一个数据库文件同时承载：
- 旧版本整段 JSON：``modules(name, records)``（v1 旧入口继续读写，保持原口径）；
- 新版本逐行表：``plot_register_v2`` / ``risk_grade_v2``（v2 新入口逐条 UPDATE）；
- 迁移回执：``migration_receipts``（每一条存量地块/评级一张回执 + 批次/切换事件）；
- 跨版本动作回执：``action_receipts``（旧入口受理、新入口回查、重投只消费一次）；
- 评级复核事件：``risk_reviews``（第三条复核这类逐次复核，按原风险记录编号挂接）。

两个版本的进程可以打开同一个 SQLite 文件：开启 WAL 与 busy_timeout，
所有状态翻转与回执写入都在短事务内完成。
"""
from __future__ import annotations

import os
import sqlite3
from pathlib import Path

MIGRATED_MODULES: tuple[str, ...] = ("plot_register", "risk_grade")

# 旧模块 key -> 新版本逐行表
V2_TABLES: dict[str, str] = {
    "plot_register": "plot_register_v2",
    "risk_grade": "risk_grade_v2",
}

# 旧模块 key -> 存量自然编号所在的中文字段
NATURAL_FIELDS: dict[str, str | None] = {
    "plot_register": "地块编号",
    "risk_grade": None,  # 风险记录以原 id 为原编号，关联地块单独保留
}

PLOT_NUMBER_FIELD = "地块编号"
PLOT_LINK_FIELD = "关联地块"
REMARK_FIELD = "备注说明"


def db_path() -> Path:
    """与 app.store.Store 使用同一个 WORKBENCH_DB，保证是“同一安装”的同一个库。"""
    return Path(os.environ.get("WORKBENCH_DB", "runtime/workbench.sqlite3"))


def connect(path: str | Path | None = None) -> sqlite3.Connection:
    """打开一个带外键与忙等的连接；调用方负责关闭。"""
    target = Path(path) if path is not None else db_path()
    target.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(target), timeout=15)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout=15000")
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


_DDL: tuple[str, ...] = (
    # 迁移/切换状态机（单行）
    """
    CREATE TABLE IF NOT EXISTS migration_state (
        id INTEGER PRIMARY KEY CHECK (id = 1),
        phase TEXT NOT NULL DEFAULT 'legacy',
        active_entry TEXT NOT NULL DEFAULT 'old',
        batch_id TEXT,
        switch_token TEXT,
        snapshot_at TEXT,
        committed_at TEXT,
        aborted_at TEXT,
        abort_reason TEXT,
        updated_at TEXT
    )
    """,
    # 新版本：地块登记，一条存量地块一行，可逐条更新
    """
    CREATE TABLE IF NOT EXISTS plot_register_v2 (
        id INTEGER PRIMARY KEY,
        plot_number TEXT NOT NULL UNIQUE,
        status TEXT,
        pending INTEGER NOT NULL DEFAULT 0,
        abnormal INTEGER NOT NULL DEFAULT 0,
        remark TEXT,
        remark_key_present INTEGER NOT NULL DEFAULT 1,
        payload TEXT NOT NULL,
        migration_receipt_id TEXT,
        row_version INTEGER NOT NULL DEFAULT 1,
        created_at TEXT,
        updated_at TEXT
    )
    """,
    # 新版本：风险分级，一条存量风险记录一行，可逐条更新
    """
    CREATE TABLE IF NOT EXISTS risk_grade_v2 (
        id INTEGER PRIMARY KEY,
        plot_number TEXT NOT NULL,
        status TEXT,
        risk_level TEXT,
        pending INTEGER NOT NULL DEFAULT 0,
        abnormal INTEGER NOT NULL DEFAULT 0,
        remark TEXT,
        remark_key_present INTEGER NOT NULL DEFAULT 1,
        payload TEXT NOT NULL,
        migration_receipt_id TEXT,
        row_version INTEGER NOT NULL DEFAULT 1,
        created_at TEXT,
        updated_at TEXT
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_risk_v2_plot ON risk_grade_v2(plot_number)",
    "CREATE INDEX IF NOT EXISTS idx_risk_v2_status ON risk_grade_v2(status)",
    # 迁移回执：地块/评级逐行回执 + 批次与切换事件
    """
    CREATE TABLE IF NOT EXISTS migration_receipts (
        receipt_id TEXT PRIMARY KEY,
        batch_id TEXT NOT NULL,
        kind TEXT NOT NULL,
        module TEXT,
        source_id INTEGER,
        natural_key TEXT,
        target_table TEXT,
        target_id INTEGER,
        source_checksum TEXT,
        remark_key_present INTEGER,
        status TEXT NOT NULL DEFAULT 'issued',
        detail TEXT,
        created_at TEXT,
        verified_at TEXT
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_mig_receipts_batch ON migration_receipts(batch_id)",
    "CREATE INDEX IF NOT EXISTS idx_mig_receipts_module ON migration_receipts(module, source_id)",
    # 跨版本动作回执台账：同一回执号全局只允许落地一次业务效果
    """
    CREATE TABLE IF NOT EXISTS action_receipts (
        receipt_id TEXT PRIMARY KEY,
        idempotency_key TEXT NOT NULL UNIQUE,
        entry TEXT NOT NULL,
        module TEXT NOT NULL,
        entry_id INTEGER,
        natural_key TEXT,
        action TEXT NOT NULL,
        request_json TEXT NOT NULL,
        result_json TEXT,
        before_json TEXT,
        after_json TEXT,
        destination TEXT,
        state TEXT NOT NULL DEFAULT 'accepted',
        apply_count INTEGER NOT NULL DEFAULT 0,
        delivery_count INTEGER NOT NULL DEFAULT 0,
        first_seen_at TEXT NOT NULL,
        last_seen_at TEXT NOT NULL,
        consumed_by TEXT,
        forwarded_at TEXT,
        forwarded_to TEXT,
        batch_id TEXT
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_action_receipts_module ON action_receipts(module, entry_id)",
    "CREATE INDEX IF NOT EXISTS idx_action_receipts_state ON action_receipts(state)",
    # 评级复核事件：按原风险记录 id 编号，回执唯一约束保证重投不产生第二条复核
    """
    CREATE TABLE IF NOT EXISTS risk_reviews (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        seq INTEGER NOT NULL,
        risk_id INTEGER NOT NULL,
        plot_number TEXT,
        receipt_id TEXT UNIQUE,
        action TEXT NOT NULL DEFAULT '复核确认',
        result_level TEXT,
        reviewer TEXT,
        opinion TEXT,
        source_entry TEXT,
        created_at TEXT,
        UNIQUE(risk_id, seq)
    )
    """,
)

_STATE_INSERT = (
    "INSERT OR IGNORE INTO migration_state (id, phase, active_entry, updated_at) "
    "VALUES (1, 'legacy', 'old', ?)"
)


def ensure_schema(path: str | Path | None = None) -> None:
    """创建新版本结构与回执表（幂等），并把数据库切到 WAL 以支持双进程切换。"""
    conn = connect(path)
    try:
        conn.execute("PRAGMA journal_mode=WAL")
        for statement in _DDL:
            conn.execute(statement)
        from app.migration.clock import now_iso

        conn.execute(_STATE_INSERT, (now_iso(),))
        conn.commit()
    finally:
        conn.close()


def table_exists(conn: sqlite3.Connection, name: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)
    ).fetchone()
    return row is not None
