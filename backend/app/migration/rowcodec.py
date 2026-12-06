"""新旧结构之间的行编解码与逐条 UPSERT（迁移与新入口写入共用同一套口径）。"""
from __future__ import annotations

import json
import sqlite3
from typing import Any

from app.migration.clock import now_iso
from app.migration.schema import PLOT_LINK_FIELD, PLOT_NUMBER_FIELD, REMARK_FIELD, V2_TABLES


def columns_for_row(module: str, row: dict[str, Any]) -> dict[str, Any]:
    remark = row.get(REMARK_FIELD)
    columns: dict[str, Any] = {
        "id": int(row["id"]),
        "status": row.get("status"),
        "pending": 1 if row.get("pending") else 0,
        "abnormal": 1 if row.get("abnormal") else 0,
        "remark": remark if remark is not None else None,
        "remark_key_present": 1 if REMARK_FIELD in row else 0,
        "payload": json.dumps(row, ensure_ascii=False),
        "updated_at": now_iso(),
    }
    if module == "plot_register":
        columns["plot_number"] = str(row.get(PLOT_NUMBER_FIELD, ""))
    elif module == "risk_grade":
        columns["plot_number"] = str(row.get(PLOT_LINK_FIELD, ""))
        columns["risk_level"] = row.get("风险等级")
    return columns


def upsert_sql(module: str) -> str:
    table = V2_TABLES[module]
    if module == "plot_register":
        return f"""
            INSERT INTO {table}
                (id, plot_number, status, pending, abnormal, remark,
                 remark_key_present, payload, migration_receipt_id, row_version,
                 created_at, updated_at)
            VALUES (:id, :plot_number, :status, :pending, :abnormal, :remark,
                    :remark_key_present, :payload, :migration_receipt_id, 1,
                    :created_at, :updated_at)
            ON CONFLICT(id) DO UPDATE SET
                plot_number=excluded.plot_number,
                status=excluded.status,
                pending=excluded.pending,
                abnormal=excluded.abnormal,
                remark=excluded.remark,
                remark_key_present=excluded.remark_key_present,
                payload=excluded.payload,
                migration_receipt_id=COALESCE(excluded.migration_receipt_id, {table}.migration_receipt_id),
                row_version={table}.row_version + 1,
                updated_at=excluded.updated_at
        """
    return f"""
        INSERT INTO {table}
            (id, plot_number, status, risk_level, pending, abnormal, remark,
             remark_key_present, payload, migration_receipt_id, row_version,
             created_at, updated_at)
        VALUES (:id, :plot_number, :status, :risk_level, :pending, :abnormal,
                :remark, :remark_key_present, :payload, :migration_receipt_id, 1,
                :created_at, :updated_at)
        ON CONFLICT(id) DO UPDATE SET
            plot_number=excluded.plot_number,
            status=excluded.status,
            risk_level=excluded.risk_level,
            pending=excluded.pending,
            abnormal=excluded.abnormal,
            remark=excluded.remark,
            remark_key_present=excluded.remark_key_present,
            payload=excluded.payload,
            migration_receipt_id=COALESCE(excluded.migration_receipt_id, {table}.migration_receipt_id),
            row_version={table}.row_version + 1,
            updated_at=excluded.updated_at
    """


def upsert_row(
    conn: sqlite3.Connection,
    module: str,
    row: dict[str, Any],
    *,
    migration_receipt_id: str | None = None,
) -> None:
    """逐条写入/更新一行新版本记录（不触碰其它行）。"""
    cols = columns_for_row(module, row)
    cols["migration_receipt_id"] = migration_receipt_id
    cols["created_at"] = cols["updated_at"]
    conn.execute(upsert_sql(module), cols)
