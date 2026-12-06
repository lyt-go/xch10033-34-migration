"""风险分级领域服务：字段、状态和动作来自业务配置，数据处理骨架由基类复用。

迁移到逐行结构后，复核动作仍按原风险记录 id 办理；复核确认等等级动作会把
目标等级同步到中文字段「风险等级」，使新版页面与跨模块核对读到的评级一致。
"""
from __future__ import annotations

from typing import Any

from app.services.base import BaseModuleService

# 动作目标本身就是风险等级时，同步写入「风险等级」中文字段（旧页面口径）。
_LEVEL_ACTIONS = {"等级划分": "低风险", "管控建议": "中风险", "复核确认": "高风险"}


class RiskGradeService(BaseModuleService):
    MODULE = "risk_grade"
    ENTITY = "分级结果"
    OPERATION_TERM = "风险评估"
    ACTION_HOLD = None
    LIST_FIELDS = ["关联地块", "污染物种类", "污染程度", "风险等级", "管控建议", "评级人", "评级日期", "备注说明"]
    REQUIRED_FIELDS = ["关联地块", "污染物种类", "污染程度"]
    STATUS_ORDER = ["待评级", "已评级", "低风险", "中风险", "高风险"]
    ACTION_RULES = {"风险评估": "已评级", "等级划分": "低风险", "管控建议": "中风险", "复核确认": "高风险"}
    NEGATIVE_ACTIONS = []

    def _apply_action_changes(
        self,
        entry: dict[str, Any],
        action: str,
        target: str,
        extra: dict[str, Any],
    ) -> None:
        # 复核结果显式给出等级时以复核结论为准；否则按动作目标同步等级字段。
        review_result = str(extra.get("review_result") or "").strip()
        if review_result in self.STATUS_ORDER:
            entry["风险等级"] = review_result
        elif action in _LEVEL_ACTIONS:
            entry["风险等级"] = _LEVEL_ACTIONS[action]
        reviewer = str(extra.get("reviewer") or "").strip()
        if reviewer:
            entry["评级人"] = reviewer
        # 复核意见只进入 risk_reviews 事件台账，不覆盖存量「备注说明」，
        # 缺失备注键与空备注都保持迁移时的原始口径。
