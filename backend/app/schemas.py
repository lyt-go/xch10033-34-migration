"""通用接口契约；模块字段由领域服务持有，不再为每个模块复制一份模型类。"""
from __future__ import annotations

from typing import Any, Generic, TypeVar

from pydantic import BaseModel, Field

T = TypeVar("T")


class PageResult(BaseModel, Generic[T]):
    items: list[T]
    total: int
    page: int = 1
    size: int = 20


class ActionResult(BaseModel):
    ok: bool
    message: str
    entry: dict[str, Any] | None = None
    # 跨版本回执幂等：每次动作携带/生成回执号；重投命中同一回执时 replayed=True。
    receipt_id: str | None = None
    replayed: bool = False
    receipt: dict[str, Any] | None = None


class EntryPayload(BaseModel):
    values: dict[str, Any] = Field(default_factory=dict)
    remark: str | None = None


class ActionPayload(BaseModel):
    action: str
    remark: str | None = None
    # 旧页面送交复核结果时携带的旧回执号；同一回执在两个版本只消费一次。
    receipt_id: str | None = None
    idempotency_key: str | None = None
    # 评级复核附带信息（进入 risk_reviews 复核事件，不破坏存量备注口径）。
    reviewer: str | None = None
    review_result: str | None = None
    opinion: str | None = None
