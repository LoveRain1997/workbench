# -*- coding: utf-8 -*-
"""统一推理策略解析（Reasoning Resolver）与推理/正文预算。

设计文档：Workbench 推理控制与多协议适配技术设计 Rev.1.0。
原则：任务层只表达逻辑档位（off/low/medium/medium_high/high），厂商方言参数
（chat_template_kwargs / thinking.type / reasoning_effort / budget_tokens）全部
归适配层（llm/reasoning_adapters/），不在任务声明中出现。

两条上下文优化路线（NCE 内容线 / Storyboard 规则线）各自独立，
在此共享同一套推理控制与 Token 预算基础设施。

优先级（高→低）：
  1. Runtime Override（调用方显式 reasoning_level）
  2. Submission Override（decl.reasoning_policy，含 operations 子表）
  3. 任务操作默认策略（DEFAULT_OPERATION_LEVELS，代码级任务映射）
  4. Provider Profile Default（provider.reasoning.default_level）
  5. Adapter Default（off，保守兜底）

旧 disable_thinking 兼容（Rev.1.0 §4.2）：
  true  → 旧行为 off（LEGACY 来源）；
  false / 未提供 → 不产生约束；
  新策略明确存在时新策略优先，旧布尔值不使新策略失效。
"""
from __future__ import annotations

from dataclasses import dataclass, field

LEVELS = ("off", "low", "medium", "medium_high", "high")

# 任务操作 → 逻辑档位（两条路线的全部 LLM 任务类型；Rev.1.0 用户修正版映射表）
DEFAULT_OPERATION_LEVELS = {
    # NCE 路线（内容上下文优化）
    "nce_understand": "medium",          # 小说理解与事实抽取（六步按操作可细分）
    "nce_retrieval": "off",              # 检索与排序：纯程序，不调 LLM
    "nce_context": "off",                # Context Builder：确定性组装
    "script_scenes": "medium_high",      # 基于证据生成剧本
    # Storyboard 路线（规则上下文优化）
    "rule_planning": "medium",           # 复杂规则选择
    "storyboard_planning": "high",       # 导演分析与镜头设计
    "storyboard_generation": "medium_high",  # 结构化分镜生成
    "keyframe_planning": "low",          # 关键帧挑选（轻量：清单里选 id，2026-11-28）
    # 通用
    "generate": "medium",                # 通用生成（outline/cast/art 等）
    "repair": "low",                     # 局部修复
    "deterministic": "off",              # 程序校验：不调用模型
}

BUDGET_PROFILES = ("none", "repair", "standard", "structured_output", "scene_analysis")

# 各预算画像的正文最低预留（token）——先保正文，再给推理
ANSWER_MIN_TOKENS = {
    "none": 0,
    "repair": 8192,
    "standard": 8192,
    "structured_output": 12288,
    "scene_analysis": 12288,
}


def _norm_level(v) -> str | None:
    v = str(v or "").strip().lower()
    return v if v in LEVELS else None


@dataclass(frozen=True)
class ResolvedReasoningPolicy:
    """解析后的不可变推理策略。requested 与 effective 必须分开保留——
    适配器降级时不得悄悄改写 requested，降级原因记 fallback_reason。"""
    requested_level: str
    effective_level: str
    operation: str
    budget_profile: str
    adapter_id: str
    provider_id: str
    model: str
    source: str
    fallback_reason: str | None = None
    reasoning_budget_tokens: int | None = None
    answer_min_tokens: int = 0
    max_output_tokens: int | None = None

    def to_dict(self) -> dict:
        return {
            "requested_level": self.requested_level, "effective_level": self.effective_level,
            "operation": self.operation, "budget_profile": self.budget_profile,
            "adapter_id": self.adapter_id, "provider_id": self.provider_id,
            "model": self.model, "source": self.source,
            "fallback_reason": self.fallback_reason,
            "reasoning_budget_tokens": self.reasoning_budget_tokens,
            "answer_min_tokens": self.answer_min_tokens,
            "max_output_tokens": self.max_output_tokens,
        }


def resolve_reasoning_policy(provider: dict, *, operation: str | None = None,
                             decl: dict | None = None,
                             runtime_level: str | None = None,
                             global_level: str | None = None) -> ResolvedReasoningPolicy:
    """按优先级解析推理策略。只读 provider/decl，不发请求、不改全局状态。

    完整层级（Rev.1.0 §4，Global 原有语义保留）：Runtime Override > Submission
    Override > Registry Operation Policy（builtin 操作映射）> **Global Policy**
    （llm.yaml 顶层 reasoning.default_level）> Provider Profile Default > Adapter。
    """
    provider = provider or {}
    operation = str(operation).strip() if operation else None   # None=任务意图未声明
    pid = str(provider.get("id") or "?")
    model = str(provider.get("model") or "?")
    rconf = provider.get("reasoning") if isinstance(provider.get("reasoning"), dict) else {}

    # —— Submission Override（decl.reasoning_policy：顶层 level 或 operations[op].level）——
    decl_policy = (decl or {}).get("reasoning_policy") or {}
    if not isinstance(decl_policy, dict):
        decl_policy = {}
    ops = decl_policy.get("operations") if isinstance(decl_policy.get("operations"), dict) else {}
    op_conf = ops.get(operation) if isinstance(ops.get(operation), dict) else {}

    requested = None
    source = None
    if runtime_level and _norm_level(runtime_level):
        requested, source = _norm_level(runtime_level), "runtime_override"
    elif _norm_level(op_conf.get("level")):
        requested, source = _norm_level(op_conf.get("level")), f"decl.operation.{operation}"
    elif _norm_level(decl_policy.get("level")):
        requested, source = _norm_level(decl_policy.get("level")), "decl.default"
    elif _norm_level(decl_policy.get(operation)):        # 简写：reasoning_policy: {repair: low}
        requested, source = _norm_level(decl_policy.get(operation)), "decl.operation_shorthand"
    elif operation and operation in DEFAULT_OPERATION_LEVELS:
        requested, source = DEFAULT_OPERATION_LEVELS[operation], "builtin.operation_default"
    elif _norm_level(global_level):
        requested, source = _norm_level(global_level), "global.default_level"
    elif _norm_level(rconf.get("default_level")):
        requested, source = _norm_level(rconf.get("default_level")), "provider.default_level"
    else:
        requested, source = "off", "adapter_default"

    # —— 旧 disable_thinking 兼容：仅当没有更高优先级来源（builtin 及以上都算"明确存在"）——
    legacy = provider.get("disable_thinking")
    if source in ("provider.default_level", "adapter_default") and legacy is True:
        requested, source, fb = "off", "legacy.disable_thinking", "LEGACY_THINKING_CONFIG_APPLIED"
    else:
        fb = "LEGACY_THINKING_CONFIG_OVERRIDDEN" if legacy is True and requested != "off" else None

    budget_profile = str(op_conf.get("budget_profile")
                         or decl_policy.get("budget_profile")
                         or ("none" if requested == "off" else "standard"))
    if budget_profile not in BUDGET_PROFILES:
        budget_profile = "standard"

    return ResolvedReasoningPolicy(
        requested_level=requested, effective_level=requested,
        operation=operation or "generate", budget_profile=budget_profile,
        adapter_id=str(rconf.get("adapter") or ""),          # 适配层最终裁决（registry 填充）
        provider_id=pid, model=model, source=source,
        fallback_reason=fb,
        answer_min_tokens=ANSWER_MIN_TOKENS.get(budget_profile, 8192),
        max_output_tokens=provider.get("max_tokens") if isinstance(provider.get("max_tokens"), int) else None,
    )


def calculate_reasoning_budget(*, context_window: int, input_tokens: int = 0,
                               safety_margin: int = 4096,
                               provider_output_limit: int | None = None,
                               task_output_limit: int | None = None,
                               reasoning_target: int | None = None,
                               answer_min_tokens: int = 0) -> dict:
    """推理/正文预算分离计算（Rev.1.0 §6.1）。

    共享输出额度模式的通用规则：先保正文（answer_min），再给推理；
    空间不足时优先缩减推理预算，仍不足由适配层明确报告，不静默硬塞。
    """
    remaining_context = int(context_window or 0) - int(input_tokens or 0) - int(safety_margin)
    caps = [c for c in (remaining_context, provider_output_limit, task_output_limit)
            if isinstance(c, int) and c > 0]
    output_cap = min(caps) if caps else max(remaining_context, 0)
    reasoning_budget = None
    if reasoning_target:
        reasoning_budget = max(0, min(int(reasoning_target), output_cap - int(answer_min_tokens or 0)))
    return {
        "remaining_context": remaining_context,
        "output_cap": output_cap,
        "reasoning_budget_tokens": reasoning_budget,
        "answer_min_tokens": int(answer_min_tokens or 0),
        "sufficient": output_cap > int(answer_min_tokens or 0),
    }
