"""带跨版本回执幂等闸的业务动作分派。

路由层只负责把 HTTP 请求翻译成 ``dispatch_action``；这里保证：
1. 每个动作有一个回执号（客户端旧回执优先，否则服务端生成）；
2. 同一回执号首次投递才执行领域动作，回执与结果落 ``action_receipts``；
3. 重投（无论打到旧入口还是新入口、无论第几次）直接回查首次结果，
   ``apply_count`` 恒为 1，不会生成第二条评级、不会改到别的地块；
4. 同一回执号被换用到不同记录/动作时抛 ``ReceiptConflict``（HTTP 409）。
"""
from __future__ import annotations

import time
from typing import Any

from app.migration.clock import short_token
from app.migration.ledger import ActionLedger, ReceiptConflict, action_ledger
from app.migration.runtime import effective_entry, entry_tag, generation, runtime
from app.migration.schema import PLOT_LINK_FIELD, PLOT_NUMBER_FIELD, V2_TABLES
from app.schemas import ActionPayload, ActionResult


def resolve_receipt_id(payload: ActionPayload | None, header_key: str | None) -> str:
    candidate = ""
    if payload is not None:
        candidate = (
            (payload.receipt_id or payload.idempotency_key or "").strip()
        )
    if not candidate and header_key:
        candidate = header_key.strip()
    return candidate or short_token("RCP")


def _natural_key(module: str, entry_id: int) -> str | None:
    row = runtime.find(module, entry_id)
    if not row:
        return None
    if module == "plot_register":
        return str(row.get(PLOT_NUMBER_FIELD) or "") or None
    if module == "risk_grade":
        # 风险记录以原 id 为编号；自然键同时保留其关联地块，便于按地块回查去向。
        return str(row.get(PLOT_LINK_FIELD) or "") or f"risk#{entry_id}"
    return None


def _public_receipt(receipt: dict[str, Any] | None, review: dict[str, Any] | None = None) -> dict[str, Any] | None:
    if receipt is None:
        return None
    data = {
        "receipt_id": receipt.get("receipt_id"),
        "entry": receipt.get("entry"),
        "module": receipt.get("module"),
        "entry_id": receipt.get("entry_id"),
        "natural_key": receipt.get("natural_key"),
        "action": receipt.get("action"),
        "state": receipt.get("state"),
        "apply_count": receipt.get("apply_count"),
        "delivery_count": receipt.get("delivery_count"),
        "destination": receipt.get("destination"),
        "forwarded_to": receipt.get("forwarded_to"),
        "first_seen_at": receipt.get("first_seen_at"),
        "last_seen_at": receipt.get("last_seen_at"),
        "consumed_by": receipt.get("consumed_by"),
        "result": receipt.get("result"),
    }
    if review is not None:
        data["review"] = review
    return data


def _wait_for_final(receipt_id: str, timeout: float = 6.0) -> dict[str, Any] | None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        current = action_ledger.get(receipt_id)
        if current is None or current.get("state") != "accepted":
            return current
        time.sleep(0.15)
    return action_ledger.get(receipt_id)


def dispatch_action(
    module: str,
    entry_id: int,
    payload: ActionPayload,
    *,
    header_key: str | None = None,
    ledger: ActionLedger = action_ledger,
) -> ActionResult:
    # 延迟导入，避免 app.services <-> app.migration 包初始化循环。
    from app.services import service_for

    service = service_for(module)
    if service is None:
        raise KeyError(module)

    action = payload.action.strip()
    key = resolve_receipt_id(payload, header_key)
    consumer = entry_tag()
    request_snapshot = payload.model_dump(exclude_none=True)

    receipt, created = ledger.begin(
        receipt_id=key,
        entry=consumer,
        module=module,
        entry_id=entry_id,
        natural_key=_natural_key(module, entry_id),
        action=action,
        request=request_snapshot,
    )

    if not created and receipt is not None:
        ledger.assert_same_operation(receipt, module=module, entry_id=entry_id, action=action)
        if receipt.get("state") == "accepted" and not receipt.get("result"):
            receipt = _wait_for_final(key) or receipt
        ledger.note_delivery(key, consumer)
        receipt = ledger.get(key) or receipt
        stored = receipt.get("result") if isinstance(receipt.get("result"), dict) else {}
        if receipt.get("state") == "failed" or stored.get("ok") is False:
            return ActionResult(
                ok=False,
                message=stored.get("message") or f"回执 {key} 首次操作未成功",
                entry=stored.get("entry"),
                receipt_id=key,
                replayed=True,
                receipt=_public_receipt(receipt),
            )
        return ActionResult(
            ok=True,
            message=stored.get("message") or f"回执 {key} 已受理，本次为重投回查，未重复执行",
            entry=stored.get("entry"),
            receipt_id=key,
            replayed=True,
            receipt=_public_receipt(receipt),
        )

    # 首次投递：先留受理回执（唯一键占坑），再执行业务动作。
    before = runtime.find(module, entry_id)
    try:
        entry, message = service.run_action(
            entry_id,
            action,
            extra={
                "remark": payload.remark,
                "reviewer": payload.reviewer,
                "review_result": payload.review_result,
                "opinion": payload.opinion,
            },
        )
    except Exception as exc:  # 业务异常不落“已生效”回执
        ledger.mark_failed(key, f"动作执行异常：{exc}")
        raise

    if entry is None:
        ledger.mark_failed(key, message)
        return ActionResult(ok=False, message=message, receipt_id=key)

    backend = generation(module)
    destination = (
        f"{V2_TABLES[module]}#{entry_id}"
        if backend == "v2-row" and module in V2_TABLES
        else f"modules:{module}#{entry_id}"
    )
    result_body = {"ok": True, "message": message, "entry": entry}
    ledger.finalize_applied(
        key,
        result=result_body,
        before=before,
        after=entry,
        destination=destination,
    )

    review_info: dict[str, Any] | None = None
    if module == "risk_grade" and action == "复核确认":
        review_info = ledger.add_review(
            risk_id=entry_id,
            receipt_id=key,
            action=action,
            after=entry,
            request=request_snapshot,
            entry=consumer,
        )

    final_receipt = ledger.get(key)
    return ActionResult(
        ok=True,
        message=message,
        entry=entry,
        receipt_id=key,
        replayed=False,
        receipt=_public_receipt(final_receipt, review=review_info),
    )
