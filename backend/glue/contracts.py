# -*- coding: utf-8 -*-
"""胶水层标准契约（改造方案 §6.5）：TaskRequest / TaskResult / Capability / 校验报告。

统一的是业务任务契约、能力描述、结果、错误和生命周期；**不统一底层执行方式**——
LLM 可走 HTTP/SDK，MOSS 继续 ComfyUI 进程内直调，H3 继续专用工作流（§6.1）。

规则（§6.5）：
- 公共字段放标准结构；模态专属字段放对应 typed 子结构；
- Adapter 专属参数放 extensions 并由自身校验；不认识的参数不能静默丢弃
  → UNSUPPORTED_PARAMETER 错误或明确 Warning；
- 前端/业务不得携带 Comfy 节点 ID 直改工作流——专家参数也必须经 Adapter 白名单校验。
"""

from __future__ import annotations

import time
import uuid
from typing import Any, Literal

from pydantic import BaseModel, Field

TaskType = Literal["llm.generate", "vision.check"]   # P4：生图/视频走 media 双服务，不过网关

# 任务角色（§6.2 Task Role）：业务用途 → 角色绑定表（config/model_bindings.yaml）
TASK_ROLES = {
    "outline_writer", "cast_writer", "art_writer", "script_writer",
    "storyboard_writer", "h3_prompt_writer", "repair_writer",
    "image_generator",          # 角色/场景/道具/首帧出图
    "video_generator",          # H3 单镜
    "video_chain_generator",    # H3 链式
}


class PromptSpec(BaseModel):
    """语义输入（Compiler 的原料）。semantic_instruction=导演意图；positive/negative=图/视频直用。"""
    semantic_instruction: str = ""
    system_override: str = ""          # LLM 系统提示词本次覆盖（保存默认走契约端点，不经这里）
    positive: str = ""
    negative: str = ""
    compiler_id: str = "passthrough"
    compiler_version: str = "1"


class GenerationCount(BaseModel):
    """数量语义（§2.3/§4.4/§5.7）：单对象 N 个候选；多对象批量由调用方展开为多 Request。"""
    count: int = Field(default=1, ge=1, le=16)


class TaskRequest(BaseModel):
    request_id: str = Field(default_factory=lambda: uuid.uuid4().hex[:12])
    project_id: str = ""
    task_type: TaskType
    task_role: str = ""
    target: str = ""                   # 目标对象标识（unit_key / 资产 id / 段 id）
    prompt: PromptSpec = Field(default_factory=PromptSpec)
    context_refs: list[str] = []       # 上游契约/文件引用（只读事实源）
    asset_refs: list[str] = []         # 参考资产文件路径
    count: GenerationCount = Field(default_factory=GenerationCount)
    seed: int | None = None
    params: dict[str, Any] = {}        # 公共 typed 参数（temperature/max_tokens/ratio/width/seconds…）
    extensions: dict[str, Any] = {}    # Adapter 专属命名空间（键必须带 adapter 前缀，如 "moss"、"h3"）
    model_binding: dict[str, str | None] = {}  # {profile_id?, adapter_id?}——任务级临时覆盖（用户主动选择）


class UnsupportedParameter(Exception):
    """Adapter 声明不认识的参数（§6.5：不静默丢弃）。"""


class ValidationReport(BaseModel):
    ok: bool
    issues: list[str] = []             # 每条含定位+修复建议；失败不创建 Job
    warnings: list[str] = []


class Artifact(BaseModel):
    kind: Literal["text", "json", "image", "video", "audio"] = "text"
    file: str | None = None            # 项目相对路径或产物位置
    content: str | None = None         # LLM 文本/JSON 结果
    meta: dict[str, Any] = {}


class TaskResult(BaseModel):
    request_id: str
    job_id: str | None = None
    status: Literal["succeeded", "failed"] = "succeeded"
    artifacts: list[Artifact] = []
    effective_parameters: dict[str, Any] = {}
    usage: dict[str, Any] = {}         # tokens/耗时/显存峰值…
    diagnostics: dict[str, Any] = {}   # 能力校验/警告/修复轮
    adapter_id: str = ""
    profile_id: str = ""
    compiler_id: str = ""
    snapshot_id: str | None = None


class AdapterCapabilities(BaseModel):
    """结构化能力声明（§6.4）——Adapter 静态声明；有效能力 = 声明 ∩ Profile 约束 ∩ 运行时探测。"""
    adapter_id: str
    task_types: list[str] = []
    supports_json: bool = False
    supports_seed: bool = False
    supports_batch_candidates: bool = False   # 原生 n；不支持则 Gateway 展开子任务
    max_batch_candidates: int = 1
    ref_asset_types: list[str] = []           # 如 ["image"]（MOSS 当前不支持 i2i → 空，不伪装）
    ref_max_count: int = 0
    supports_streaming: bool = False
    supports_cancel: bool = False
    supports_native_audio: bool = False
    supports_continuation: bool = False       # 视频续接
    size_range: dict[str, int] = {}
    seconds_range: dict[str, float] = {}
    gpu_required: bool = False
    notes: list[str] = []                     # 不支持项的原因（生成台禁用并解释用）
