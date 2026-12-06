"""跨模块聚合查询端点：支持按地块编号、样品编号等关键字段跨模块链路查询。

五条业务链路：
  详查链路: plot_register → sample_point → sample_dispatch → detect_result → risk_grade
  修复链路: risk_grade → remedy_plan → remedy_progress → effect_assess
  管控链路: risk_grade → control_measure → monitor_well → groundwater_test
  农用地链路: agriculture_safe → detect_result → risk_grade
  管理链路: tech_review, enterprise_super, public_disclose, data_summary, quality_control, training_record
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Query, HTTPException

from app.migration.runtime import runtime

router = APIRouter(prefix="/api/cross-link", tags=["跨模块链路"])


def _find_by_field(module: str, field: str, value: str) -> list[dict[str, Any]]:
    return [row for row in runtime.rows(module) if str(row.get(field, "")).casefold() == value.casefold()]


def _partial_match(module: str, field: str, value: str) -> list[dict[str, Any]]:
    return [row for row in runtime.rows(module) if value.casefold() in str(row.get(field, "")).casefold()]


@router.get(
    "/by-plot-number",
    summary="按地块编号查询详查全链路",
    description="输入地块编号，查询该地块从登记到风险分级的完整详查链路："
    "plot_register → sample_point → sample_dispatch → detect_result → risk_grade，"
    "同时返回关联的管控措施、监测井、地下水检测、修复方案等信息。"
)
def cross_link_by_plot(plot_number: str = Query(..., description="地块编号，如 PLOT-001")):
    result: dict[str, Any] = {"plot_number": plot_number, "chains": {}}

    # 详查链路
    plot = _find_by_field("plot_register", "地块编号", plot_number)
    result["chains"]["plot_register"] = plot

    if plot:
        sample_points = _find_by_field("sample_point", "关联地块", plot_number)
        result["chains"]["sample_point"] = sample_points

        point_ids = [sp.get("点位编号", "") for sp in sample_points if sp.get("点位编号")]
        sample_dispatches = []
        for pid in point_ids:
            sample_dispatches.extend(_find_by_field("sample_dispatch", "采样点位", pid))
        result["chains"]["sample_dispatch"] = sample_dispatches

        sample_nums = [sd.get("样品编号", "") for sd in sample_dispatches if sd.get("样品编号")]
        detect_results = []
        for sn in sample_nums:
            detect_results.extend(_find_by_field("detect_result", "样品编号", sn))
        result["chains"]["detect_result"] = detect_results

        risk_grades = _find_by_field("risk_grade", "关联地块", plot_number)
        result["chains"]["risk_grade"] = risk_grades

        # 修复链路
        remedy_plans = _find_by_field("remedy_plan", "关联地块", plot_number)
        result["chains"]["remedy_plan"] = remedy_plans
        result["chains"]["remedy_progress"] = [
            rp for plan in remedy_plans
            if plan.get("id")
            for rp in _partial_match("remedy_progress", "关联方案", f"REMEDY-{plan['id']:03d}")
        ]
        result["chains"]["effect_assess"] = [
            ea for plan in remedy_plans
            if plan.get("id")
            for ea in _partial_match("effect_assess", "关联方案", f"REMEDY-{plan['id']:03d}")
        ]

        # 管控链路
        result["chains"]["control_measure"] = _find_by_field("control_measure", "关联地块", plot_number)
        result["chains"]["monitor_well"] = _find_by_field("monitor_well", "关联地块", plot_number)
        well_ids = [w.get("井位编号", "") for w in result["chains"]["monitor_well"] if w.get("井位编号")]
        result["chains"]["groundwater_test"] = [
            gt for wid in well_ids
            for gt in _find_by_field("groundwater_test", "关联监测井", wid)
        ]

        # 农用地安全
        result["chains"]["agriculture_safe"] = _find_by_field("agriculture_safe", "关联地块", plot_number)

        # 管理链路
        admin_recorded_ids = [f"REMEDY-{p['id']:03d}" for p in remedy_plans if p.get("id")]
        result["chains"]["tech_review"] = [
            tr for tr in runtime.rows("tech_review")
            if any(pid in str(tr.get("评审项目", "")) for pid in admin_recorded_ids + [plot_number])
        ]
        result["chains"]["enterprise_super"] = _find_by_field("enterprise_super", "监管地块", plot_number)
        result["chains"]["public_disclose"] = [
            pd for pd in runtime.rows("public_disclose")
            if plot_number in str(pd.get("公开事项", ""))
        ]

    result["summary"] = {
        "total_plot": len(plot),
        "total_samples": len(result["chains"].get("sample_point", [])),
        "total_detects": len(result["chains"].get("detect_result", [])),
        "high_risk": sum(1 for rg in result["chains"].get("risk_grade", []) if rg.get("风险等级") == "高风险"),
        "total_plans": len(result["chains"].get("remedy_plan", [])),
        "total_wells": len(result["chains"].get("monitor_well", [])),
    }
    return result


@router.get(
    "/dashboard",
    summary="跨模块仪表板数据",
    description="汇总5条业务链路的全局统计数据，供前端仪表板渲染。"
)
def cross_link_dashboard():
    all_plots = runtime.rows("plot_register")
    all_samples = runtime.rows("sample_point")
    all_detects = runtime.rows("detect_result")
    all_risks = runtime.rows("risk_grade")
    all_plans = runtime.rows("remedy_plan")
    all_progress = runtime.rows("remedy_progress")
    all_effects = runtime.rows("effect_assess")
    all_controls = runtime.rows("control_measure")
    all_wells = runtime.rows("monitor_well")
    all_gw_tests = runtime.rows("groundwater_test")
    all_agri = runtime.rows("agriculture_safe")
    all_reviews = runtime.rows("tech_review")
    all_supers = runtime.rows("enterprise_super")
    all_discloses = runtime.rows("public_disclose")
    all_summaries = runtime.rows("data_summary")
    all_qcs = runtime.rows("quality_control")
    all_trainings = runtime.rows("training_record")

    return {
        "chains": {
            "survey_chain": {
                "name": "详查链路",
                "desc": "地块登记 → 采样布点 → 样品流转 → 检测结果 → 风险分级",
                "modules": ["plot_register", "sample_point", "sample_dispatch", "detect_result", "risk_grade"],
                "total_plots": len(all_plots),
                "total_points": len(all_samples),
                "total_dispatches": len(runtime.rows("sample_dispatch")),
                "total_detects": len(all_detects),
                "total_risks": len(all_risks),
                "detected_plots": sum(1 for p in all_plots if p.get("status") == "已详查"),
                "high_risk_plots": sum(1 for r in all_risks if r.get("风险等级") == "高风险"),
                "abnormal_detects": sum(1 for d in all_detects if d.get("判定结论") == "超标"),
            },
            "remedy_chain": {
                "name": "修复链路",
                "desc": "风险分级 → 修复方案 → 修复进展 → 效果评估",
                "modules": ["risk_grade", "remedy_plan", "remedy_progress", "effect_assess"],
                "total_plans": len(all_plans),
                "in_progress_plans": sum(1 for p in all_plans if p.get("status") == "实施中"),
                "total_progress": len(all_progress),
                "total_assess": len(all_effects),
                "completed_plans": sum(1 for p in all_plans if p.get("status") == "已完结"),
                "compliant_assess": sum(1 for e in all_effects if e.get("达标情况") == "已达标"),
                "non_compliant_assess": sum(1 for e in all_effects if e.get("达标情况") == "未达标"),
            },
            "control_chain": {
                "name": "管控链路",
                "desc": "风险分级 → 管控措施 → 监测井 → 地下水检测",
                "modules": ["risk_grade", "control_measure", "monitor_well", "groundwater_test"],
                "total_controls": len(all_controls),
                "active_controls": sum(1 for c in all_controls if c.get("status") == "管控中"),
                "total_wells": len(all_wells),
                "active_wells": sum(1 for w in all_wells if w.get("status") == "运行中"),
                "total_gw_tests": len(all_gw_tests),
                "exceed_gw_tests": sum(1 for g in all_gw_tests if g.get("判定结论") == "超标"),
            },
            "agriculture_chain": {
                "name": "农用地安全链路",
                "desc": "农用地安全 → 检测结果 → 风险分级",
                "modules": ["agriculture_safe", "detect_result", "risk_grade"],
                "total_agri_records": len(all_agri),
                "safe_use_count": sum(1 for a in all_agri if a.get("status") == "安全利用中"),
                "adjusted_count": sum(1 for a in all_agri if a.get("status") == "已调整"),
                "related_plots": len(set(a.get("关联地块", "") for a in all_agri if a.get("关联地块"))),
            },
            "management_chain": {
                "name": "管理链路",
                "desc": "技术评审 | 企业监管 | 信息公开 | 数据汇总 | 质量控制 | 技术培训",
                "modules": ["tech_review", "enterprise_super", "public_disclose", "data_summary", "quality_control", "training_record"],
                "total_reviews": len(all_reviews),
                "approved_reviews": sum(1 for r in all_reviews if r.get("status") == "已通过"),
                "total_supervisions": len(all_supers),
                "violations": sum(1 for s in all_supers if s.get("排放达标") == "不达标"),
                "total_discloses": len(all_discloses),
                "published_discloses": sum(1 for d in all_discloses if d.get("status") in ("已公开", "已反馈", "已处理")),
                "total_summaries": len(all_summaries),
                "total_qcs": len(all_qcs),
                "failed_qcs": sum(1 for q in all_qcs if q.get("status") == "不合格"),
                "total_trainings": len(all_trainings),
                "passed_trainings": sum(1 for t in all_trainings if t.get("status") == "考核通过"),
            },
        },
        "overall": {
            "total_modules": 18,
            "plot_count": len(all_plots),
            "high_risk_total": sum(1 for r in all_risks if r.get("风险等级") == "高风险"),
            "medium_risk_total": sum(1 for r in all_risks if r.get("风险等级") == "中风险"),
            "samples_total": len(all_samples),
            "detects_total": len(all_detects),
            "abnormal_total": sum(1 for d in all_detects if d.get("判定结论") == "超标"),
            "plans_total": len(all_plans),
            "in_progress_total": sum(1 for p in all_plans if p.get("status") == "实施中"),
            "wells_total": len(all_wells),
            "gw_exceed_total": sum(1 for g in all_gw_tests if g.get("判定结论") == "超标"),
            "qc_failed_total": sum(1 for q in all_qcs if q.get("status") == "不合格"),
        },
    }


@router.get(
    "/by-sample-number",
    summary="按样品编号查询检测链路",
    description="输入样品编号，查询该样品的点位来源、流转记录和检测结果全链路。"
)
def cross_link_by_sample(sample_number: str = Query(..., description="样品编号，如 SP-2026-0001")):
    result: dict[str, Any] = {"sample_number": sample_number, "chains": {}}

    dispatches = _find_by_field("sample_dispatch", "样品编号", sample_number)
    result["chains"]["sample_dispatch"] = dispatches

    if dispatches:
        point_ids = list(set(d.get("采样点位", "") for d in dispatches if d.get("采样点位")))
        result["chains"]["sample_point"] = [
            sp for pid in point_ids
            for sp in _find_by_field("sample_point", "点位编号", pid)
        ]

        plot_numbers = list(set(sp.get("关联地块", "") for sp in result["chains"]["sample_point"] if sp.get("关联地块")))
        result["chains"]["plot_register"] = [
            p for pn in plot_numbers
            for p in _find_by_field("plot_register", "地块编号", pn)
        ]

    detects = _find_by_field("detect_result", "样品编号", sample_number)
    result["chains"]["detect_result"] = detects

    result["summary"] = {
        "sample_number": sample_number,
        "total_dispatches": len(dispatches),
        "total_detects": len(detects),
        "abnormal_detects": sum(1 for d in detects if d.get("判定结论") == "超标"),
        "related_plots": len(result["chains"].get("plot_register", [])),
    }
    return result


@router.get(
    "/management-overview",
    summary="管理模块概览",
    description="汇总6个管理模块的整体数据和状态分布。"
)
def management_overview():
    modules = [
        ("tech_review", "技术评审"),
        ("enterprise_super", "企业监管"),
        ("public_disclose", "信息公开"),
        ("data_summary", "数据汇总"),
        ("quality_control", "质量控制"),
        ("training_record", "技术培训"),
    ]
    result: dict[str, Any] = {"modules": []}
    for key, name in modules:
        rows = runtime.rows(key)
        by_status = {}
        for row in rows:
            s = row.get("status", "未知")
            by_status[s] = by_status.get(s, 0) + 1
        result["modules"].append({
            "key": key, "name": name,
            "total": len(rows),
            "abnormal": sum(1 for r in rows if r.get("abnormal")),
            "pending": sum(1 for r in rows if r.get("pending")),
            "by_status": by_status,
        })
    return result