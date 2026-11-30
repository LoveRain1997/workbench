# -*- coding: utf-8 -*-
"""Provider 方言适配层：逻辑档位 → 厂商请求参数（Rev.1.0 §3.3/§5）。

职责边界：识别方言、映射档位、处理预算限制、报告不支持/降级。
不负责：生成 Prompt、拼接 System Prompt、解析任务业务内容。

原则（§5.1）：不再用 URL 是否含 127.0.0.1 猜协议——adapter 由
provider.reasoning.adapter 显式声明，缺省按 preset 已知映射，再缺省
按 protocol 保守处理。未知方言不发送猜测参数。
"""
from llm.reasoning_adapters.basalt_qwen import BasaltQwenAdapter
from llm.reasoning_adapters.base import ReasoningRequest
from llm.reasoning_adapters.openai_generic import OpenAIGenericAdapter

# 已知 preset → adapter（显式 reasoning.adapter 声明优先于此表）
_PRESET_ADAPTERS = {"local_qwen": "basalt_qwen", "local_llama": "basalt_qwen"}

_ADAPTERS = {
    "basalt_qwen": BasaltQwenAdapter(),
    "openai_generic": OpenAIGenericAdapter(),
}


def _pick_adapter(provider: dict) -> tuple[object, str]:
    rconf = provider.get("reasoning") if isinstance(provider.get("reasoning"), dict) else {}
    declared = str(rconf.get("adapter") or "").strip()
    if declared:
        if declared in _ADAPTERS:
            return _ADAPTERS[declared], declared
        return None, declared                       # 显式声明了未知 adapter
    preset = str(provider.get("preset") or "").strip()
    if preset in _PRESET_ADAPTERS:
        return _ADAPTERS[_PRESET_ADAPTERS[preset]], _PRESET_ADAPTERS[preset]
    if str(provider.get("format") or "") == "anthropic":
        return None, "anthropic"                    # 第三批实现，当前保守
    return _ADAPTERS["openai_generic"], "openai_generic"


def build_request(provider: dict, policy, *, input_tokens: int = 0) -> ReasoningRequest:
    """统一请求参数构建器入口：所有调用路径发送前必须经过这里。

    未知方言：不发送猜测参数，diagnostics 记 REASONING_ADAPTER_UNKNOWN，
    off 语义退化为"不主动开启"（服务端默认行为），不冒称已关闭推理。
    """
    adapter, adapter_id = _pick_adapter(provider)
    if adapter is None:
        return ReasoningRequest(
            extra_params={}, effective_level=policy.effective_level,
            adapter_id=adapter_id,
            diagnostics={"code": "REASONING_ADAPTER_UNKNOWN",
                         "detail": f"未识别方言 {adapter_id}——保守模式，不发送推理参数"},
            policy=policy)
    return adapter.build_request(policy, provider=provider, input_tokens=input_tokens)
