# -*- coding: utf-8 -*-
"""AI 原著理解与制作方案（Rev.3.2 · W-A）：book.txt → content_analysis.json → production_plan.json。

产品定稿（用户拍板）：
- 新建项目 = 导入原著 → AI 理解原著 → AI 制定制作方案 → 用户确认 → 自动生产。
- 用户不填集数/时长/画幅——AI 从剧情结构、人物曲线、情节密度计算，给出推荐方案 + 理由，
  紧凑/标准/完整三选展开；画幅结合发行用途推荐（非小说客观属性）。
- 两阶段产物独立持久化：分析失败不丢原著；方案失败不丢分析。引擎参数（单镜上限等）
  不在方案里——由 Adapter capabilities 动态提供（W-B 解耦）。
"""

import json
import logging
import time
from pathlib import Path

from glue import gateway
from llm import client as llm_client
from robust import errors as wb_errors
from robust import jobs

log = logging.getLogger("workbench.analysis")

ANALYSIS_SYSTEM = (
    "你是资深短剧改编策划。分析给定的小说原文，输出 JSON 对象（不输出解释文字）：\n"
    "{\"story\": {\"background\": ..., \"core_conflict\": ..., \"main_line\": ..., "
    "\"turning_points\": [...], \"ending\": ...},\n"
    " \"characters\": [{\"name\":..., \"role\": \"主角|重要配角|配角\", \"arc\": ..., \"relations\": [...]}],\n"
    " \"locations\": [{\"name\":..., \"density\": \"高|中|低\"}],\n"
    " \"plot_density\": {\"acts\": N, \"pacing\": \"快|中|慢\", \"emotional_beats\": [...]},\n"
    " \"adaptation\": {\"suitability\": \"高|中|低\", \"difficulty\": ..., \"notes\": [...]},\n"
    " \"summary_preview\": \"300 字内剧情理解摘要\"}\n"
    "要求：只依据原文，不虚构；人物关系写明两人之间的动态； turning_points 按时间序。")

PLAN_SYSTEM = (
    "你是短剧制作规划师。基于给定的原著分析 JSON，输出制作方案 JSON 对象：\n"
    "{\"recommended\": {\"aspect_ratio\": \"9:16|16:9\", \"episode_count\": N, "
    "\"episode_duration_min\": F, \"total_minutes\": F, \"estimated_shots\": N, "
    "\"adaptation_strategy\": \"紧凑改编|标准改编|完整改编\", \"reason\": \"推荐理由（引用剧情结构证据）\"}},\n"
    " \"alternatives\": [{\"strategy\": \"紧凑改编\", \"episode_count\": N, \"episode_duration_min\": F, "
    "\"reason\": ...}, {\"strategy\": \"标准改编\", ...}, {\"strategy\": \"完整改编\", ...}],\n"
    " \"episode_outlines\": [{\"ep\": 1, \"title\": ..., \"beats\": [...]}]}\n"
    "规则：集数/时长由剧情密度与人物曲线计算（不按章节数均分）；画幅结合题材与发行场景"
    "推荐（手机短剧 9:16 / 横屏剧集 16:9），说明理由；三个备选方案覆盖紧凑/标准/完整。")


def _llm_json(provider: dict, system: str, user: str, *, root: Path, target: str,
              max_tokens: int = 8192) -> dict:
    """经 glue.llm_complete（快照/429/TRUNCATED 协议不变）拿 JSON 对象。"""
    from glue.adapters import LLMAdapter
    from glue.contracts import PromptSpec, TaskRequest
    ad = LLMAdapter(provider)
    req = TaskRequest(task_type="llm.generate", task_role=target.split("-")[0] if "-" in target else target,
                      target=target,
                      prompt=PromptSpec(semantic_instruction=user, system_override=system,
                                        compiler_id="llm_compiler"))
    if max_tokens:
        req.params["max_tokens"] = max_tokens
    rep = gateway._run(ad.validate(req))
    if not rep.ok:
        raise wb_errors.WorkbenchError("CONFIG", "LLM 请求校验未通过：" + "\n".join(rep.issues))
    result = gateway._run(ad.execute(req))
    result.snapshot_id = gateway.save_snapshot(root, req, compiled={"system_chars": len(system),
                                                                   "user_chars": len(user)}, result=result)
    raw = (result.artifacts[0].meta or {}).get("text") or \
        (result.diagnostics.get("engine") or {}).get("text") or ""
    from llm.json_utils import extract_json
    obj = extract_json(raw)
    if not isinstance(obj, dict):
        raise wb_errors.WorkbenchError("TRUNCATED", "LLM 返回非 JSON 对象（拆细重跑）")
    return obj


def analyze_book(project_root: Path, book_path: Path, provider: dict, *,
                 force: bool = False) -> dict:
    """阶段 1：book.txt → content_analysis.json（LLM）。产物持久化，失败可重试。"""
    out = project_root / "content_analysis.json"
    if out.is_file() and not force:
        return json.loads(out.read_text(encoding="utf-8"))
    book = book_path.read_text(encoding="utf-8")
    if len(book) > 60000:
        book = book[:60000] + "\n…（超长截断——分卷分析属后续能力）"
    jobs.report("analysis", "原著理解", 0, 1, "全文结构/人物/密度分析中")
    obj = _llm_json(provider, ANALYSIS_SYSTEM, book, root=project_root, target="content_analysis",
                    max_tokens=16384)
    obj.setdefault("schema_version", 1)
    obj["analyzed_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
    obj["source_chars"] = len(book)
    out.write_text(json.dumps(obj, ensure_ascii=False, indent=1), encoding="utf-8")
    jobs.report("analysis", "原著理解", 1, 1, out.name)
    return obj


def make_plan(project_root: Path, provider: dict, *, force: bool = False) -> dict:
    """阶段 2：content_analysis.json → production_plan.json（推荐方案+三备选+分集大纲）。"""
    out = project_root / "production_plan.json"
    if out.is_file() and not force:
        return json.loads(out.read_text(encoding="utf-8"))
    ana_p = project_root / "content_analysis.json"
    if not ana_p.is_file():
        raise wb_errors.WorkbenchError("FILE", "先跑原著分析（content_analysis.json 缺失）——方案失败不丢分析")
    ana = json.loads(ana_p.read_text(encoding="utf-8"))
    jobs.report("analysis", "制作方案", 0, 1, "集数/时长/画幅计算中")
    obj = _llm_json(provider, PLAN_SYSTEM, json.dumps(ana, ensure_ascii=False),
                    root=project_root, target="production_plan", max_tokens=16384)
    obj.setdefault("schema_version", 1)
    obj["planned_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
    obj.setdefault("recommended", {})
    obj.setdefault("alternatives", [])
    out.write_text(json.dumps(obj, ensure_ascii=False, indent=1), encoding="utf-8")
    jobs.report("analysis", "制作方案", 1, 1, out.name)
    return obj


def load_all(project_root: Path) -> dict:
    """前端一次拉取：分析 + 方案（缺则 null——不报错，新项目全空合法）。"""
    root = Path(project_root)
    def _rd(p):
        return json.loads(p.read_text(encoding="utf-8")) if p.is_file() else None
    return {"analysis": _rd(root / "content_analysis.json"),
            "plan": _rd(root / "production_plan.json")}
