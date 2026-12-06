"""迁移切换台与跨版本回执回查接口。

这些固定路径必须在 resource 通配路由（``/api/{module}``、``/api/{module}/{entry_id}``）
之前注册，否则 ``/api/migration/...`` 会被当成模块名分派。
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from app.migration.actions import dispatch_action
from app.migration.ledger import ReceiptConflict, action_ledger
from app.migration.manager import SwitchError, migration_manager
from app.schemas import ActionPayload

router = APIRouter(prefix="/api", tags=["迁移切换与回执"])


class SwitchPayload(BaseModel):
    batch_id: str | None = None
    switch_token: str | None = None
    reason: str | None = None
    mode: str = "abort"  # abort | rollback（中止切换 / 回原版本）


class SnapshotPayload(BaseModel):
    batch_id: str | None = None


@router.get("/migration/status")
def migration_status() -> dict[str, Any]:
    return migration_manager.status()


@router.post("/migration/snapshot")
def migration_snapshot(payload: SnapshotPayload | None = None) -> dict[str, Any]:
    try:
        return migration_manager.snapshot(batch_id=payload.batch_id if payload else None)
    except Exception as exc:  # 搬迁失败要让调用方看到原因
        raise HTTPException(status_code=500, detail=f"存量搬迁快照失败：{exc}") from exc


@router.post("/migration/commit")
def migration_commit(payload: SwitchPayload | None = None) -> dict[str, Any]:
    token = payload.switch_token if payload else None
    try:
        return migration_manager.commit(switch_token=token)
    except SwitchError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.post("/migration/abort")
def migration_abort(payload: SwitchPayload | None = None) -> dict[str, Any]:
    body = payload or SwitchPayload()
    try:
        return migration_manager.abort(
            reason=body.reason,
            switch_token=body.switch_token,
            mode=body.mode if body.mode in ("abort", "rollback") else "abort",
        )
    except SwitchError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.post("/migration/switch")
def migration_switch(payload: SwitchPayload) -> dict[str, Any]:
    """统一切换入口：按 mode/阶段语义分派 snapshot/commit/abort。"""
    if payload.mode == "snapshot":
        return migration_manager.snapshot(batch_id=payload.batch_id)
    if payload.mode == "commit":
        return migration_manager.commit(switch_token=payload.switch_token)
    return migration_manager.abort(
        reason=payload.reason,
        switch_token=payload.switch_token,
        mode=payload.mode if payload.mode in ("abort", "rollback") else "abort",
    )


@router.get("/migration/trace")
def migration_trace(
    plot: str | None = None,
    risk_id: int | None = None,
    receipt_id: str | None = None,
) -> dict[str, Any]:
    return migration_manager.trace(plot_number=plot, risk_id=risk_id, receipt_id=receipt_id)


@router.get("/migration/receipts")
def migration_receipts(kind: str | None = None, module: str | None = None,
                      entry_id: int | None = None, limit: int = 100) -> dict[str, Any]:
    """迁移回执 + 动作回执统一回查；kind=migration|action 过滤台账类型。"""
    out: dict[str, Any] = {}
    if kind in (None, "migration"):
        from app.migration.schema import connect

        conn = connect()
        try:
            rows = conn.execute(
                "SELECT * FROM migration_receipts ORDER BY created_at DESC LIMIT ?",
                (max(1, min(limit, 500)),),
            ).fetchall()
            out["migration_receipts"] = [dict(r) for r in rows]
        finally:
            conn.close()
    if kind in (None, "action"):
        out["action_receipts"] = action_ledger.list_receipts(module=module, entry_id=entry_id, limit=limit)
    return out


@router.get("/receipts/{receipt_id}")
def get_receipt(receipt_id: str) -> dict[str, Any]:
    receipt = action_ledger.get(receipt_id)
    if receipt is None:
        raise HTTPException(status_code=404, detail=f"回执 {receipt_id} 不存在")
    reviews = []
    if receipt.get("module") == "risk_grade" and receipt.get("entry_id") is not None:
        reviews = action_ledger.reviews_for(int(receipt["entry_id"]))
    return {"receipt": receipt, "reviews": reviews}


@router.post("/receipts/{receipt_id}/redeliver")
def redeliver_receipt(receipt_id: str) -> dict[str, Any]:
    """用同一旧回执号重投原操作：幂等闸返回首次结果，不重复落地。"""
    receipt = action_ledger.get(receipt_id)
    if receipt is None:
        raise HTTPException(status_code=404, detail=f"回执 {receipt_id} 不存在")
    payload = ActionPayload(
        action=receipt["action"],
        receipt_id=receipt_id,
        remark=(receipt.get("request") or {}).get("remark"),
        reviewer=(receipt.get("request") or {}).get("reviewer"),
        review_result=(receipt.get("request") or {}).get("review_result"),
        opinion=(receipt.get("request") or {}).get("opinion"),
    )
    try:
        result = dispatch_action(
            receipt["module"],
            int(receipt["entry_id"]),
            payload,
            header_key=receipt_id,
        )
    except KeyError:
        raise HTTPException(status_code=404, detail=f"未知业务模块：{receipt['module']}")
    except ReceiptConflict as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return result.model_dump()
