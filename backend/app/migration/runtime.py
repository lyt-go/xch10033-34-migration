"""运行时后端选择：同一套领域服务，按“安装入口版本”读取旧 JSON 整段或新逐行表。

入口由环境变量 ``WORKBENCH_ENTRY`` 决定：
- ``old``：旧版本入口，始终读写 SQLite ``modules`` 里的整段 JSON（原口径）；
- ``new``：新版本入口，地块登记/风险分级读写 ``*_v2`` 逐行表，其余模块仍走 JSON；
- ``auto``（默认）：跟随 ``migration_state.active_entry``，搬迁提交后切到新结构，
  中止/回滚后回到旧结构。

两个版本的进程可以同时对着同一个库运行：动作回执台账在 ``ActionGate`` 里做
跨进程去重，因此同一旧回执在两个入口重投只会落地一次业务效果。
"""
from __future__ import annotations

import json
import os
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any, Iterator

from app.migration.rowcodec import upsert_row
from app.migration.schema import (
    MIGRATED_MODULES,
    V2_TABLES,
    connect,
    ensure_schema,
)
from app.store import store


def entry_mode() -> str:
    mode = os.environ.get("WORKBENCH_ENTRY", "auto").strip().lower()
    return mode if mode in ("old", "new", "auto") else "auto"


def _state_active_entry() -> str:
    """从迁移状态表读取当前生效入口；表不存在时默认旧版本。"""
    try:
        conn = connect()
        try:
            row = conn.execute(
                "SELECT active_entry FROM migration_state WHERE id=1"
            ).fetchone()
            return str(row["active_entry"]) if row else "old"
        finally:
            conn.close()
    except Exception:
        return "old"


def effective_entry() -> str:
    """当前进程实际使用的入口版本：old-v1 或 new-v2。"""
    mode = entry_mode()
    if mode == "old":
        return "old"
    if mode == "new":
        return "new"
    return _state_active_entry() or "old"


def entry_tag() -> str:
    return "old-v1" if effective_entry() == "old" else "new-v2"


def generation(module: str) -> str:
    """该模块当前由哪种存储结构支撑。"""
    if module in MIGRATED_MODULES and effective_entry() == "new":
        return "v2-row"
    return "v1-json"


class RowBackend:
    """新版本逐行后端：每条记录一行，动作只 UPDATE 命中的那一行。"""

    def __init__(self) -> None:
        self._active: ContextVar[tuple[str, list[dict[str, Any]]] | None] = ContextVar(
            "workbench_row_transaction", default=None
        )

    def _load_all(self, module: str) -> list[dict[str, Any]]:
        table = V2_TABLES[module]
        ensure_schema()
        conn = connect()
        try:
            rows = conn.execute(
                f"SELECT payload FROM {table} ORDER BY id"  # 表名来自白名单
            ).fetchall()
            return [json.loads(row["payload"]) for row in rows]
        finally:
            conn.close()

    def rows(self, module: str) -> list[dict[str, Any]]:
        active = self._active.get()
        if active is not None:
            current, records = active
            if current == module:
                return records
        return self._load_all(module)

    def find(self, module: str, entry_id: int) -> dict[str, Any] | None:
        return next((row for row in self.rows(module) if row.get("id") == entry_id), None)

    @contextmanager
    def edit(self, module: str) -> Iterator[list[dict[str, Any]]]:
        records = self._load_all(module)
        token = self._active.set((module, records))
        try:
            yield records
        finally:
            self._active.reset(token)
            self._persist_all(module, records)

    def _persist_all(self, module: str, records: list[dict[str, Any]]) -> None:
        conn = connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            for row in records:
                # 领域动作只改命中的那条 dict；这里按原 id 逐条 UPSERT，
                # 不再像旧版那样把整个模块的 JSON 数组整体覆写。
                upsert_row(conn, module, row)
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()


row_backend = RowBackend()


class Runtime:
    """领域服务与路由统一通过这里取数/开写事务。"""

    def rows(self, module: str) -> list[dict[str, Any]]:
        if generation(module) == "v2-row":
            return row_backend.rows(module)
        return store.rows(module)

    def find(self, module: str, entry_id: int) -> dict[str, Any] | None:
        if generation(module) == "v2-row":
            return row_backend.find(module, entry_id)
        return store.find(module, entry_id)

    @contextmanager
    def edit(self, module: str) -> Iterator[list[dict[str, Any]]]:
        if generation(module) == "v2-row":
            with row_backend.edit(module) as records:
                yield records
        else:
            with store.edit(module) as records:
                yield records

    def overview(self) -> dict[str, Any]:
        """与 Store.overview 同构，但已迁移模块按当前生效后端计数。"""
        module_names = sorted(store.module_names())
        modules: list[dict[str, Any]] = []
        for key in module_names:
            rows = self.rows(key)
            modules.append(
                dict(
                    name=key,
                    created=len(rows),
                    pending=sum(bool(r.get("pending")) for r in rows),
                    abnormal=sum(bool(r.get("abnormal")) for r in rows),
                    generation=generation(key),
                )
            )
        cards = [{"label": "业务模块", "value": len(modules)}]
        for field, label in [
            ("created", "记录总数"),
            ("pending", "待处理"),
            ("abnormal", "异常量"),
        ]:
            cards.append({"label": label, "value": sum(row[field] for row in modules)})
        return {"cards": cards, "modules": modules}


runtime = Runtime()
