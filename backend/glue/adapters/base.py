# -*- coding: utf-8 -*-
"""Adapter 公共协议（改造方案 §6.3）。

不做要求所有模型实现所有方法的巨大基类：五个核心方法 + 按需可选协议
（poll/cancel/resource_requirements/prepare/cleanup）。同步本地节点执行、远端异步任务、
轮询式 API 都映射到统一 Job 状态（由 Gateway/Job 层负责）；不要求所有模型支持取消/轮询/卸载。
"""

from __future__ import annotations

from typing import Protocol, runtime_checkable

from glue.contracts import AdapterCapabilities, TaskRequest, TaskResult, ValidationReport


@runtime_checkable
class BaseAdapter(Protocol):
    """核心五方法协议。adapter_id 必须与 glue/adapters/__init__.ADAPTERS 注册键一致。"""

    adapter_id: str

    def describe_capabilities(self) -> AdapterCapabilities: ...
    async def validate(self, request: TaskRequest) -> ValidationReport: ...
    async def execute(self, request: TaskRequest) -> TaskResult: ...
    async def normalize_result(self, raw: object) -> TaskResult: ...
    async def health_check(self) -> dict: ...


class OptionalCapabilities:
    """可选能力 mixin：Adapter 按需实现；Gateway 用 hasattr 探测，不硬性要求。

    - poll(job_ref)：远端异步任务轮询
    - cancel(job_ref)：取消（不支持的任务标记 unsupported，不假装能停）
    - resource_requirements(request)：资源需求声明（供 ResourceManager 预检）
    - prepare(request)/cleanup(request)：任务前后置（暂存文件/显存预留等）
    """

    def poll(self, job_ref: str) -> dict:  # pragma: no cover - 可选协议
        raise NotImplementedError("该 Adapter 不支持轮询")

    def cancel(self, job_ref: str) -> dict:  # pragma: no cover - 可选协议
        raise NotImplementedError("该 Adapter 不支持取消")

    def resource_requirements(self, request: TaskRequest) -> dict:
        return {}

    def prepare(self, request: TaskRequest) -> dict:
        return {}

    def cleanup(self, request: TaskRequest, result: TaskResult) -> None:
        return None
