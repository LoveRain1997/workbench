# -*- coding: utf-8 -*-
"""分镜规划固化阶段：一幕戏 → 镜头表（正式版，替代 flowproof 临时代码）。

固化职责（代码）：切镜秒数门（project.maxShotSeconds）/ 节拍覆盖校验 / shotId 连号 /
参考集自动挂接 / 契约落盘 shots-plan.json（与编排库导出格式一致）。
AI 职责：切镜设计 + 景别/运镜/构图 + 首帧提示词。
"""

import json
import logging
import re
from pathlib import Path

from config import settings
from llm import client as llm_client
from pipeline import project as proj

log = logging.getLogger("workbench.storyboard")

# Phase 1（Director Planning）产物版本：schema 或 prompt 语义变化时手动 bump——
# 版本进入 Phase 1 指纹，变化使全部旧分析产物失效（Rev.1.0 §8.3）
PLAN_SCHEMA_VERSION = "plan-v1"


def _read(path: Path):
    return json.loads(path.read_text(encoding="utf-8"))


def _char_names(outline: dict) -> dict:
    return {c["id"]: c["name"] for c in outline.get("characters", [])}


def build_director_plan(scene: dict, *, ep: int, provider: dict,
                        cast_names: dict | None = None,
                        max_shot_seconds: int = 8) -> dict:
    """Phase 1 内核：单场导演分析（high 推理，operation=storyboard_planning）。

    输入：该场剧本（sceneId/lighting/characters/flow）+ 可出场角色 + 秒数上限。
    输出：固化后的 plan（shotId 连号 + 秒数门 + validate_plan 确定性校验）。
    不落盘——落盘与指纹/缓存由 runner 的两阶段接线管理（本函数纯计算）。
    推理策略：operation 驱动 Resolver → Basalt high（思维链不关，Rev.1.0）。
    """
    names = cast_names or {}
    # 输出预算以档案为准（2026-11-27 用户定调：不硬编码）。Phase 1 输入极小（~2k token），
    # 直接复用档案 max_tokens；档案缺省时兜底 24576（high/xhigh 思维链+JSON 正文共享预算，
    # 8192 硬编码曾整段被思维链独吞 OUTPUT_LIMIT——2026-11-27 实测）。
    plan_max_tokens = int((provider or {}).get("max_tokens") or 0) or 24576
    # 遥测（与生成路径对齐）：Phase 1 是长推理调用（high 可达 10+ 分钟），
    # 不上屏提示词的话「当前提示词」面板在分析期间只有思维链在滚（2026-11-27 用户反馈）
    from robust import jobs as _jobs
    system_text = ("你是分镜规划师（导演分析阶段）。把**一幕戏**切成镜头表：连续节拍组成切；对话正反打；"
                   "关键动作独立特写；进场三件套；段末留钩。每镜秒数 ≤ {max}s（硬上限）。只输出 JSON。".format(max=max_shot_seconds))
    scene_id = scene.get("sceneId", "S01")
    user_text = json.dumps({"场景": {k: scene.get(k) for k in ("sceneId", "lighting", "characters", "flow")},
                            "可出场角色": [names[c] for c in scene.get("characters", []) if c in names]},
                           ensure_ascii=False)[:30000]
    _jobs.set_prompt(f"分镜导演分析（Phase 1）· {scene_id}", len(system_text), user_text)
    _jobs.thinking_reset(f"storyboard_planning:{scene_id}")
    raw = llm_client.complete_json(
        provider,
        system_text,
        user_text,
        schema_hint=('{"sceneId","shots":[{"shotId","seconds"(≤%.0f),"size":"extreme-wide|wide|medium|close|extreme-close",'
                     '"camera","characters":[],"dialogue":"认领台词逐字","action","frame":"首帧提示词(中文)"}]}'
                     % max_shot_seconds),
        max_tokens=plan_max_tokens,
        operation="storyboard_planning")

    shots = raw.get("shots", [])
    for i, sh in enumerate(shots, 1):
        sh["shotId"] = f"{scene_id}-{i:02d}"
        if sh.get("seconds", 0) > max_shot_seconds:
            log.warning("%s 秒数 %.1f 超项目上限，截断为 %.0f", sh["shotId"], sh["seconds"], max_shot_seconds)
            sh["seconds"] = max_shot_seconds
    return {"ep": ep, "sceneId": scene_id, "schema_version": PLAN_SCHEMA_VERSION,
            "maxShotSeconds": max_shot_seconds, "shots": shots}


def plan_scene(project_root: Path, ep: int = 1, scene_idx: int = 0, *, provider: dict | None = None) -> dict:
    """一幕戏 → 镜头表（AI 切镜 + 固化校验/挂接/落盘）。手测/单场入口；
    流水线两阶段接线走 runner 的 plan 缓存（_director_plan_for_unit）。"""
    provider = provider or settings.get_active()
    cfg = proj.load(project_root)
    outline = _read(project_root / "outline.json")
    script = _read(project_root / "script.json")
    episode = next(e for e in script["episodes"] if e["ep"] == ep)
    scene = episode["scenes"][scene_idx]
    names = _char_names(outline)

    plan = build_director_plan(scene, ep=ep, provider=provider,
                               cast_names=names, max_shot_seconds=cfg["maxShotSeconds"])
    shots = plan["shots"]

    issues = validate_plan(project_root, plan, scene)
    if issues:
        plan["gate_issues"] = issues
        log.warning("分镜表校验 %d 条：%s", len(issues), issues[:5])
    out = project_root / "shots-plan.json"
    out.write_text(json.dumps(plan, ensure_ascii=False, indent=1), encoding="utf-8")
    log.info("分镜表落盘：%s（%d 镜）", out, len(shots))
    return plan


def validate_plan(project_root: Path, plan: dict, scene: dict) -> list[str]:
    """固化质量门（与编排库前端镜像同一套规则）：秒数门 + 节拍覆盖门。"""
    issues = []
    cfg = proj.load(project_root)
    for sh in plan.get("shots", []):
        if sh.get("seconds", 0) > cfg["maxShotSeconds"]:
            issues.append(f"{sh.get('shotId')} 秒数 {sh['seconds']} 超上限 {cfg['maxShotSeconds']}")
        if not (sh.get("frameBrief") or sh.get("frame")):
            issues.append(f"{sh.get('shotId')} 缺首帧提示词")
    # 节拍覆盖：剧本台词行必须被认领（dialogue 子串匹配，未认领=「未入镜」）
    beats = [b.get("line", "") for b in scene.get("flow", []) if b.get("line")]
    claimed = [sh.get("dialogue", "") for sh in plan.get("shots", []) if sh.get("dialogue")]
    for line in beats:
        if not any(line[:10] in c or c[:10] in line for c in claimed if c):
            issues.append(f"台词未入镜：{line[:18]}…")
    return issues


def save_edited(project_root: Path, plan: dict) -> dict:
    """人工编辑后的分镜表保存（重跑固化校验，含秒数门）。"""
    scene_id = plan.get("sceneId")
    outline = _read(project_root / "outline.json")
    script = _read(project_root / "script.json")
    episode = next(e for e in script["episodes"] if e["ep"] == plan.get("ep", 1))
    scene = next((s for s in episode["scenes"] if s.get("sceneId") == scene_id), episode["scenes"][0])
    issues = validate_plan(project_root, plan, scene)
    plan["gate_issues"] = issues
    (project_root / "shots-plan.json").write_text(json.dumps(plan, ensure_ascii=False, indent=1), encoding="utf-8")
    return {"saved": True, "shots": len(plan.get("shots", [])), "gate_issues": issues}
