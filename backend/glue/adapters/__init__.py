# -*- coding: utf-8 -*-
"""Adapter 注册表（§6.3）：新引擎接入 = 写一个实现类 + 在此注册，业务层零改动。"""

from glue.adapters.llm_adapter import LLMAdapter

# adapter_id → 工厂（profile dict → 实例）；实例惰性按请求创建（配置热生效）
ADAPTER_FACTORIES = {
    "llm": LLMAdapter,
}


def create_adapter(adapter_id: str, profile: dict | None = None):
    cls = ADAPTER_FACTORIES.get(adapter_id)
    if cls is None:
        raise KeyError(f"未注册的 adapter：{adapter_id}（已注册：{sorted(ADAPTER_FACTORIES)}）")
    return cls(profile or {})
