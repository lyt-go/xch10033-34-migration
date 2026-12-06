"""地块登记与风险分级的 JSON 整段存量 -> 逐行新版本结构迁移套件。

公开入口：
- ``ensure_schema``：幂等建表；
- ``MigrationManager``：快照搬迁 / 完成切换 / 中止回滚 / 回执回查 / 去向追溯；
- ``dispatch_action``：带跨版本回执幂等闸的业务动作分派；
- ``runtime``：按安装入口（old/new/auto）选择旧 JSON 后端或新逐行后端。
"""
from __future__ import annotations

from app.migration.schema import (
    MIGRATED_MODULES,
    V2_TABLES,
    REMARK_FIELD,
    PLOT_NUMBER_FIELD,
    PLOT_LINK_FIELD,
    connect,
    ensure_schema,
    db_path,
)
from app.migration.manager import MigrationManager, SwitchError, migration_manager
from app.migration.actions import dispatch_action
from app.migration.ledger import ActionLedger, ReceiptConflict, action_ledger
from app.migration.runtime import runtime

__all__ = [
    "MIGRATED_MODULES",
    "V2_TABLES",
    "REMARK_FIELD",
    "PLOT_NUMBER_FIELD",
    "PLOT_LINK_FIELD",
    "connect",
    "ensure_schema",
    "db_path",
    "MigrationManager",
    "SwitchError",
    "migration_manager",
    "ActionLedger",
    "ReceiptConflict",
    "action_ledger",
    "dispatch_action",
    "runtime",
]
