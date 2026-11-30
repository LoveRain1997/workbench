# -*- coding: utf-8 -*-
"""OpenAI Compatible 在线厂商通用适配（保守版）。

不同厂商的 thinking 参数互不相同（GLM thinking.type / DeepSeek / Kimi …），
不能因为都兼容 OpenAI SDK 就认定接受相同扩展参数（Rev.1.0 §5.3）。

当前实现：
- off：仅当 provider.reasoning.disable_param 声明了厂商关闭方言时发送
  （如 "glm" → thinking.type=disabled——storyboard_fix 历史实证有效）；
  未声明则不发送猜测参数，记 REASONING_ADAPTER_UNKNOWN。
- 启用档位（low/medium/medium_high/high）：二元方言厂商全部映射 enabled
  并记录 INTENSITY_UNAVAILABLE，不冒称档位控制生效。
按厂商逐一实证后再加专用 adapter（第三批）。
"""
from llm.reasoning_adapters.base import ReasoningRequest

# 已实证的厂商关闭方言（provider.reasoning.disable_param 引用）
_DISABLE_DIALECTS = {
    "glm": {"thinking": {"type": "disabled"}},
}


class OpenAIGenericAdapter:
    id = "openai_generic"

    def build_request(self, policy, provider: dict | None = None,
                      *, input_tokens: int = 0) -> ReasoningRequest:
        level = policy.effective_level
        rconf = (provider or {}).get("reasoning") if isinstance((provider or {}).get("reasoning"), dict) else {}
        dialect = str(rconf.get("disable_param") or "").strip()
        diag: dict = {"adapter": self.id, "requested_level": policy.requested_level}
        if level == "off":
            if dialect in _DISABLE_DIALECTS:
                return ReasoningRequest(
                    extra_params=dict(_DISABLE_DIALECTS[dialect]),
                    effective_level="off", adapter_id=self.id, diagnostics=diag, policy=policy)
            diag["code"] = "REASONING_ADAPTER_UNKNOWN"
            diag["detail"] = "未声明 reasoning.disable_param——不发送关闭参数（服务端默认行为）"
            return ReasoningRequest(extra_params={}, effective_level="off",
                                    adapter_id=self.id, diagnostics=diag, policy=policy)
        if dialect in _DISABLE_DIALECTS:
            diag["code"] = "INTENSITY_UNAVAILABLE"
            diag["detail"] = f"{dialect} 方言仅支持开/关二元——档位 {level} 映射为 enabled，强度控制不可用"
            return ReasoningRequest(
                extra_params={"thinking": {"type": "enabled"}},
                effective_level=level, adapter_id=self.id, diagnostics=diag, policy=policy)
        diag["code"] = "REASONING_ADAPTER_UNKNOWN"
        diag["detail"] = "未识别厂商方言——不发送猜测参数"
        return ReasoningRequest(extra_params={}, effective_level=level,
                                adapter_id=self.id, diagnostics=diag, policy=policy)
