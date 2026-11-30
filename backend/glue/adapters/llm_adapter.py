# -*- coding: utf-8 -*-
"""LLM Adapter：把现有 llm/client.py 包装为胶水层实现（§10.3——不改调用语义）。

- provider dict（llm.yaml 档案）= Model Profile 的迁移期形态；Adapter 只认 profile dict
- 流式 / JSON 保障 / 截断 / 429 语义全部由 client.py 保持（TRUNCATED/RATE_LIMIT 分类不变）
- 数量 N：协议原生 n 不用（OpenAI compatible 的 n 与 JSON 输出配合不稳定）——
  Gateway 层展开为 N 个子请求（§3.3：明确显示调用次数）
"""

from __future__ import annotations

import json
import logging
import time
from pathlib import Path

from glue.adapters.base import OptionalCapabilities
from glue.contracts import (AdapterCapabilities, Artifact, TaskRequest, TaskResult,
                            ValidationReport)

log = logging.getLogger("workbench.glue.llm")

WHITELIST_PARAMS = {"temperature", "max_tokens", "json_mode",
                    "operation"}               # operation=统一推理策略操作类型（Rev.1.0）
WHITELIST_EXT = {"llm"}                                                 # extensions 键前缀


class LLMAdapter(OptionalCapabilities):
    adapter_id = "llm"

    def __init__(self, profile: dict):
        """profile = llm.yaml 的 provider dict（迁移期形态；Model Hub 统一后再收敛）。"""
        self.profile = dict(profile)

    # ---- §6.3 核心 ----
    def describe_capabilities(self) -> AdapterCapabilities:
        fmt = self.profile.get("format", "openai_compatible")
        return AdapterCapabilities(
            adapter_id=self.adapter_id,
            task_types=["llm.generate"],
            supports_json=True,
            supports_seed=False,
            supports_batch_candidates=False,       # 无原生 n → Gateway 展开 N 个子任务
            supports_streaming=True,
            gpu_required=False,
            notes=[] if fmt != "llama_cpp" else ["本地 gguf：首次调用懒加载，慢机首 token 延迟高"],
        )

    async def validate(self, request: TaskRequest) -> ValidationReport:
        issues, warnings = [], []
        if not self.profile.get("base_url") and self.profile.get("format") != "llama_cpp":
            issues.append("档案缺 base_url（设置页补全后重试）")
        if request.prompt.positive or request.prompt.negative:
            warnings.append("LLM 任务不使用 positive/negative 字段（已忽略，不静默丢弃——显式提示）")
        unknown = [k for k in request.params if k not in WHITELIST_PARAMS]
        unknown += [k for k in request.extensions if k.split(".", 1)[0] not in WHITELIST_EXT]
        if unknown:
            issues.append(f"UNSUPPORTED_PARAMETER：LLM 不支持参数 {unknown}（适配器白名单：{sorted(WHITELIST_PARAMS)}）")
        return ValidationReport(ok=not issues, issues=issues, warnings=warnings)

    async def execute(self, request: TaskRequest) -> TaskResult:
        """协议壳：长阻塞 LLM 调用丢 to_thread（loop 保持空闲，供流式/取消扩展）。"""
        import asyncio
        return await asyncio.to_thread(self._execute_sync, request)

    def _execute_sync(self, request: TaskRequest) -> TaskResult:
        from llm import client as llm_client
        system = request.prompt.system_override or "你是这条固化流水线的内容引擎。严格遵守规则文档。只输出 JSON。"
        user = request.prompt.semantic_instruction
        t0 = time.time()
        try:
            kw = {}
            if request.params.get("max_tokens") is not None:
                kw["max_tokens"] = request.params["max_tokens"]
            if request.params.get("temperature") is not None:
                kw["temperature"] = request.params["temperature"]
            if request.params.get("operation"):
                kw["operation"] = request.params["operation"]
            raw = llm_client.complete_json(self.profile, system, user, **kw)
        except Exception:
            raise
        content = raw if isinstance(raw, str) else json.dumps(raw, ensure_ascii=False)
        return TaskResult(
            request_id=request.request_id,
            status="succeeded",
            artifacts=[Artifact(kind="json", content=content)],
            effective_parameters={"model": self.profile.get("model"), "format": self.profile.get("format"),
                                  "max_tokens": request.params.get("max_tokens") or self.profile.get("max_tokens")},
            usage={"elapsed_s": round(time.time() - t0, 1)},
            adapter_id=self.adapter_id,
            profile_id=str(self.profile.get("id")),
            compiler_id=request.prompt.compiler_id,
        )

    async def normalize_result(self, raw: object) -> TaskResult:
        if isinstance(raw, TaskResult):
            return raw
        return TaskResult(request_id="external", artifacts=[Artifact(kind="text", content=str(raw))],
                          adapter_id=self.adapter_id)

    async def health_check(self) -> dict:
        """连通性 ping（复用 settings 既有 test_connection 语义；空 content 也算通）。"""
        from llm.client import test_connection
        try:
            r = test_connection(self.profile)
            return {"ok": bool(r.get("ok")), "detail": r}
        except Exception as e:  # noqa: BLE001
            return {"ok": False, "detail": {"error": f"{type(e).__name__}: {e}"}}
