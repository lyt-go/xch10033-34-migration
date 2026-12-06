"""时间与校验和小工具：回执时间戳统一为 UTC ISO8601 秒级。"""
from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from typing import Any


def now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def short_token(prefix: str = "RCP") -> str:
    import uuid

    return f"{prefix}-{datetime.now(timezone.utc).strftime('%Y%m%d%H%M%S')}-{uuid.uuid4().hex[:8]}"


def checksum(row: dict[str, Any]) -> str:
    """对存量行做规范化摘要，迁移前后比对可发现迁移窗口内的迟到写入。"""
    canonical = json.dumps(row, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:16]
