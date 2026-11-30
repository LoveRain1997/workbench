# -*- coding: utf-8 -*-
"""Basalt / Qwen 方言适配（本地 llama-server，--jinja Chat Template）。

2026-11-27 实测（Qwen3.8-Flash-Next @ Basalt 0.5.7）：
- chat_template_kwargs.enable_thinking=false → reasoning_content=0 字符（关闭生效）
- chat_template_kwargs.reasoning_effort ∈ {low, medium, xhigh} → 档位生效
  （Chat Template 只认这三个值；high 被归一化为 xhigh；数值型 reasoning_effort
  是 OpenAI 语义，Qwen 模板不认——不发）
- off 与 enabled 档位不得混发冲突参数（enable_thinking:false + reasoning_effort 同发禁止）

档位映射（Rev.1.0 §5.2）：medium_high 在 Basalt 三档（low/medium/xhigh）粒度下
向上映射 xhigh（含用户当前"思维链不关、推理要够"的意图），diagnostics 记录粒度映射。
"""
from llm.reasoning_adapters.base import ReasoningRequest

_TEMPLATE_EFFORT = {"low": "low", "medium": "medium",
                    "medium_high": "xhigh", "high": "xhigh"}


class BasaltQwenAdapter:
    id = "basalt_qwen"

    def build_request(self, policy, provider: dict | None = None,
                      *, input_tokens: int = 0) -> ReasoningRequest:
        level = policy.effective_level
        diag: dict = {"adapter": self.id, "requested_level": policy.requested_level}
        if level == "off":
            # off：只发关闭参数，确保无残留高推理配置（§5.2 冲突禁止）
            return ReasoningRequest(
                extra_params={"chat_template_kwargs": {"enable_thinking": False}},
                effective_level="off", adapter_id=self.id, diagnostics=diag, policy=policy)
        effort = _TEMPLATE_EFFORT.get(level)
        if effort is None:                     # 未知档位——保守按 off 处理并报告
            diag["code"] = "REASONING_UNSUPPORTED"
            diag["detail"] = f"未知档位 {level}，保守降为 off"
            return ReasoningRequest(
                extra_params={"chat_template_kwargs": {"enable_thinking": False}},
                effective_level="off", adapter_id=self.id, diagnostics=diag, policy=policy)
        if level == "medium_high":
            diag["mapped"] = "medium_high→xhigh（Basalt 三档粒度，向上映射）"
        # 预算：reasoning_budget_tokens 字段的 API 语义未在当前版本实测确认，
        # 第一批不发送（避免与 chat_template_kwargs 冲突）；确认后由 capability 开启
        return ReasoningRequest(
            extra_params={"chat_template_kwargs": {
                "enable_thinking": True, "reasoning_effort": effort}},
            effective_level=level, adapter_id=self.id, diagnostics=diag, policy=policy)
