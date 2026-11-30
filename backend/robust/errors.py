# -*- coding: utf-8 -*-
"""统一错误协议：分类码 + 人话 hint + 技术明细 → HTTP detail={code, hint, detail}。

- code 机器可判（前端按码着色/聚合）；hint 是人话修复指引；detail 是技术明细（脱敏）
- 全部出口（HTTP handler / job worker）都走 classify()，未分类异常兜底 INTERNAL
- 脱敏复用 settings.sanitize_error：provider key 永不出现在 detail/hint
"""

import logging

from config import settings

log = logging.getLogger("workbench.errors")

# 分类码 → 人话修复指引（设置页/流水线页动作可执行，不说黑话）
HINTS = {
    "NETWORK": "LLM 端点连接失败或超时：稍后重试；多次失败请到设置页测试连接，"
               "或切换到其他档案（如本地 Qwen）。",
    "RATE_LIMIT": "LLM 额度用完（429）：任务已立即停止（不重试不降级）。等到额度重置，"
                  "或到设置页切换到其他平台档案后再重跑。",
    "TRUNCATED": "输出预算（max_tokens）耗尽——推理与正文共享此预算：到设置页调大该档案"
                 "「最大输出」（思维模型建议 ≥16384），并核对「上下文」是否等于服务端实际窗口"
                 "（明细里有对照）；或缩小该单元任务规模。",
    "INPUT_LIMIT": "输入超出服务端上下文窗口：到设置页把该档案「上下文」调成服务端实际窗口"
                   "（llama-server 的 --ctx-size，明细里有档案与服务端对照），"
                   "并给「最大输出」留足余量；或缩小输入粒度。",
    "LLM_FORMAT": "LLM 未返回合法 JSON（已自动重试 2 次）：重跑该阶段通常可恢复；"
                  "频繁出现请换模型或调大该档案的 max_tokens（设置页）。",
    "GATE_FAIL": "质量门未过：以下为前 3 条违规，按提示修内容后到流水线页重跑该阶段"
                 "（断点续跑，已过部分不重算）。",
    "MODEL_MISSING": "模型文件缺失：到设置页检查该档案的模型路径，或到引擎页确认模型仓"
                     "挂载（模型文件只路径引用，不复制）。",
    "VRAM": "显存不足/显卡报错：降低分辨率或时长，勾选 lowvram 降档重试，"
            "或先卸载其他占用显存的模型。",
    "DEVICE": "GPU 环境不可用：当前 Torch 是 CPU 版或驱动异常，本地生图/H3 无法执行 GPU 推理。"
              "安装 CUDA 版 torch（引擎页环境检测可确认）后再重试。",
    "OOM": "内存不足：缩小任务规模（ fewer 分卷/更小批次）后重试。",
    "FILE": "文件缺失或损坏：检查项目目录（book.txt / 上游阶段产物是否已生成）。",
    "CONFIG": "配置不完整或鉴权失败：到设置页检查 LLM 档案（API Key / base_url / model）。",
    "BUSY": "目标单元正在被其他任务执行：等它结束后再操作；若确认已卡死，重启后端即可解除残留锁。",
    "INSUFFICIENT_CONTEXT": "上下文不足：相关原文装不进预算（Context Builder 拒绝硬塞）——"
                            "缩小单元粒度、调大档案上下文，或改用全本直塞策略（context_policy.mode=full）。",
    "INTERNAL": "未分类内部错误：可重试一次；持续出现请把这条 task_id 和日志"
                "（logs/wb.log）一起反馈。",
}

# 分类码 → 默认 HTTP 状态码
STATUS = {
    "NETWORK": 504,
    "RATE_LIMIT": 429,
    "TRUNCATED": 502,
    "INPUT_LIMIT": 400,
    "LLM_FORMAT": 502,
    "GATE_FAIL": 422,
    "MODEL_MISSING": 400,
    "VRAM": 500,
    "DEVICE": 500,
    "OOM": 500,
    "FILE": 400,
    "CONFIG": 400,
    "BUSY": 409,
    "INSUFFICIENT_CONTEXT": 422,
    "INTERNAL": 500,
}


class WorkbenchError(Exception):
    """带分类码的业务错误；HTTP/job 出口统一转 {code, hint, detail}。"""

    def __init__(self, code: str, detail: str = "", *, hint: str | None = None,
                 status: int | None = None):
        self.code = code if code in HINTS else "INTERNAL"
        self.detail = scrub(str(detail))
        self.hint = hint or HINTS[self.code]
        self.status = status or STATUS[self.code]
        super().__init__(f"[{self.code}] {self.detail}")


def _scrub_line(ln: str) -> str:
    return settings.sanitize_error(ln) if ln.strip() else ln


def scrub(msg: str, *, per_line: bool = False) -> str:
    """脱敏出口：复用 settings.sanitize_error（含 provider key 替换 + Bearer 抹除）。

    per_line=True 用于多行内容（如质量门违规列表）：逐行脱敏，不丢行数与结构。
    """
    msg = str(msg)
    if not per_line:
        return settings.sanitize_error(msg)
    return "\n".join(_scrub_line(ln) for ln in msg.splitlines())


def _gate_fail(e) -> WorkbenchError:
    """质量门失败：附带违规前 3 条（人话指引 + 明细都可读）。"""
    lines = [ln.strip() for ln in str(getattr(e, "output", "")).splitlines() if ln.strip()]
    skill = getattr(e, "skill", "?")
    top = lines[:3]
    more = f"（共 {len(lines)} 条，完整清单见日志）" if len(lines) > 3 else ""
    detail = "\n".join(top) + (f"\n…{more}" if more else "") or "（校验器未给出明细）"
    return WorkbenchError("GATE_FAIL", f"[{skill}] {detail}")


def _is_network(msg: str) -> bool:
    keys = ("网络调用失败", "timed out", "timeout", "temporary failure",
            "getaddrinfo", "connection reset", "connection refused",
            "connection aborted", "remote disconnected", "broken pipe",
            "name or service not known", "http 5")
    low = msg.lower()
    return any(k in low for k in keys)


def _is_rate_limit(msg: str) -> bool:
    low = msg.lower()
    return ("429" in low or "rate limit" in low or "rate_limit" in low
            or "使用上限" in low or "额度" in low or "RATE_LIMIT" in low)


def _is_model_missing(msg: str) -> bool:
    low = msg.lower()
    return ("模型不存在" in msg or "模型路径" in msg
            or ".gguf" in low or ".safetensors" in low
            or ("model" in low and "not found" in low)
            or ("no module named" in low and "llama" in low))


def classify(e: Exception) -> WorkbenchError:
    """任意异常 → WorkbenchError（未命中规则兜底 INTERNAL）。"""
    if isinstance(e, WorkbenchError):
        return e
    # 存量 HTTPException（job fn 里仍可能抛）：detail 文案归类，状态码保留
    try:
        from starlette.exceptions import HTTPException as _StarletteHTTP
        if isinstance(e, _StarletteHTTP):
            return from_message(str(getattr(e, "detail", "")), int(e.status_code))
    except Exception:  # noqa: BLE001
        pass
    msg = f"{type(e).__name__}: {e}"

    # 质量门（延迟 import 防止循环依赖）
    try:
        from pipeline.shuohao import GateError
        if isinstance(e, GateError):
            return _gate_fail(e)
    except Exception:  # noqa: BLE001
        pass

    text = str(e)
    low = text.lower()
    name = type(e).__name__

    if "未返回合法 JSON" in text or "期望数组" in text or name in ("JSONDecodeError",):
        if name == "JSONDecodeError":
            return WorkbenchError("FILE", msg)          # 产物文件半截 → 文件损坏
        return WorkbenchError("LLM_FORMAT", msg)
    # 截断（finish_reason=length / max_tokens 打满）：半截 JSON 不该伪装成 INTERNAL
    if ("max_tokens 截断" in text or "finish_reason=length" in low
            or "finish_reason='length'" in low or "OUTPUT_LIMIT" in text):
        return WorkbenchError("TRUNCATED", msg)
    if "INPUT_LIMIT" in text:
        return WorkbenchError("INPUT_LIMIT", msg)
    if name in ("TimeoutError",) or isinstance(e, __import__("socket").timeout):
        return WorkbenchError("NETWORK", msg)
    for cls_name in ("URLError", "ConnectionError", "ConnectionResetError",
                     "ConnectionRefusedError", "RemoteDisconnected"):
        if name == cls_name:
            return WorkbenchError("NETWORK", msg)
    if _is_rate_limit(msg):
        return WorkbenchError("RATE_LIMIT", msg[:300])
    if _is_network(msg):
        return WorkbenchError("NETWORK", msg)
    if "http 401" in low or "http 403" in low or "invalid api key" in low or "unauthorized" in low:
        return WorkbenchError("CONFIG", msg)
    if ("未配置 LLM 档案" in text or "provider 不存在" in text
            or "档案不存在" in text or "未实现" in text or "未知" in text):
        return WorkbenchError("CONFIG", msg)
    # GPU 环境/显存三兄弟：DEVICE（CPU torch）→ VRAM（显存不足/显卡错）→ OOM（系统内存）
    if ("torch not compiled with cuda" in low or "no cuda gpus are available" in low
            or "cpu 版本" in low or "cpu torch" in low or "cpu-only torch" in low):
        return WorkbenchError("DEVICE", msg)
    if ("cuda" in low and ("out of memory" in low or "error" in low or "assertion" in low)) \
            or "显存" in text or "vram" in low or "no backend can handle" in low:
        return WorkbenchError("VRAM", msg)
    if name in ("OutOfMemoryError",) or "out of memory" in low:
        return WorkbenchError("OOM", msg)
    if name == "FileNotFoundError" or "file not found" in low or "没有找到" in text:
        return WorkbenchError("MODEL_MISSING" if _is_model_missing(text) else "FILE", msg)
    if _is_model_missing(text):
        return WorkbenchError("MODEL_MISSING", msg)
    if ("尚未执行" in text or "尚未生成" in text or "先跑" in text
            or "book.txt" in text or "shots-plan.json" in text or "产物" in text):
        return WorkbenchError("FILE", msg)
    return WorkbenchError("INTERNAL", msg)


def payload(e: Exception) -> dict:
    """HTTP/job 对外错误协议：{code, hint, detail}（detail 已脱敏）。"""
    we = classify(e)
    return {"code": we.code, "hint": we.hint, "detail": we.detail}


def from_message(text: str, status: int) -> WorkbenchError:
    """存量 HTTPException 文案 → 分类（兼容旧代码里 raise HTTPException(x, 'msg')）。"""
    we = classify(ValueError(text))
    we.status = status if we.code == "INTERNAL" else we.status
    if status == 404:
        # 404 = 资源不存在（job/项目/镜头/档案）——不是内部错误，重试无意义
        we.code, we.hint = "FILE", "资源不存在：可能已被清理或还没创建（先完成上游步骤再操作）。"
    return we
