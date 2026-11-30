# -*- coding: utf-8 -*-
"""Model Gateway（改造方案 §6.1）：业务只描述「要完成什么任务」，Gateway 负责
选择用户指定的模型档案、检查能力、编译请求、调用 Adapter、归一化结果、落调用快照。

- 角色绑定解析（hub.resolve_binding：任务覆盖 > 项目级 > 系统默认）
- 能力校验（不兼容在生成前阻止，不静默替代——D7/§9.3）
- 编译（compilers.*；最终 Prompt 编译在后端，前端只收预览 §10.4）
- 执行（Adapter.execute；GPU 任务经 ResourceManager 门面）
- 归一化 + 不可变 Generation Snapshot（§7.2）+ Job 状态由调用方接 /api/jobs
"""

from __future__ import annotations

import json
import logging
import time
import uuid
from pathlib import Path

from glue import hub
from glue.contracts import TaskRequest, TaskResult, ValidationReport

# 思维链接线 + 停止探针（一次性，幂等）：llm.client 流式 reasoning 增量 → robust.jobs
# 滚动缓冲；流式 delta 间隙 → 取消检查（用户停止生成秒级生效）。llm 层不 import jobs。
try:
    from llm import client as _llm_client
    from robust import jobs as _wb_jobs
    _llm_client.set_thinking_sink(_wb_jobs.push_thinking)
    _llm_client.set_cancel_probe(_wb_jobs.raise_if_cancelled)
except Exception:  # noqa: BLE001 —— 接线失败只是少了日志增强/停止响应
    pass

log = logging.getLogger("workbench.glue.gateway")


def build_request(*, project_id: str, task_role: str, target: str,
                  root: Path | None = None, override: dict | None = None,
                  **kw) -> TaskRequest:
    """构造标准请求并解析角色绑定（业务层不再自己挑模型）。"""
    binding = hub.resolve_binding(task_role, root=root, override=override)
    task_type = "llm.generate"      # P4：网关只剩 LLM 路线（生图/视频走 media 双服务，不过网关）
    req = TaskRequest(project_id=project_id, task_type=task_type,
                      task_role=task_role, target=target,
                      model_binding=binding, **kw)
    return req


def validate(request: TaskRequest, root: Path | None = None) -> ValidationReport:
    """生成前校验（§2.3 F）：能力兼容 + 输入存在 + 出生设定 + 资源——失败定位到字段。"""
    issues: list[str] = []
    warnings: list[str] = []
    binding = request.model_binding or {}
    adapter_id = binding.get("adapter_id") or hub.ROLE_DEFAULT_ADAPTER.get(request.task_role, "")
    prof_raw = hub.resolve_profile(binding.get("profile_id"), adapter_id)
    from glue.adapters import create_adapter
    ad = create_adapter(adapter_id, prof_raw if isinstance(prof_raw, dict) else None)
    rep = _run(ad.validate(request))
    issues += rep.issues
    warnings += rep.warnings
    # 参考文件存在性
    missing = [r for r in request.asset_refs if not Path(r).is_file()]
    if missing:
        issues.append(f"参考资产文件缺失：{missing}（生成台应只列现存文件）")
    # GPU 资源预检：环境不满足给 warning（引擎层 _assert_cuda 执行时硬把关 + DEVICE 分类）
    cap = ad.describe_capabilities()
    if cap.gpu_required:
        from glue import resources
        r = resources.manager.runtime_report()
        if not r.get("cuda"):
            warnings.append(f"GPU 环境不可用：{r.get('note')}（执行将被引擎拦截——装 CUDA 版 torch 后重试）")
    # 出生设定对齐（maxShotSeconds 由调用方塞进 params.shot.overLimit 检查，Adapter 层已拦）
    return ValidationReport(ok=not issues, issues=issues, warnings=warnings)


def _asset_pins(request: TaskRequest, root: Path) -> list[dict]:
    """P2 素材版本固定：提交时刻的参考资产清单（路径+SHA1+大小）。

    收集范围 = asset_refs + H3 shot 的 charRefs/sceneRefs/keyframeFile + context_refs 下的
    项目级文件。哈希使历史快照能判定"当时用的资产版本"——素材更新后可精确检测引用过期。
    哈希失败（文件消失/权限）记 sha1=None，不阻断快照。
    """
    import hashlib

    paths: list[str] = []
    paths.extend(request.asset_refs or [])
    shot = (request.params or {}).get("shot") or {}
    for key in ("charRefs", "sceneRefs", "keyframeFile", "frameFile", "gridFile"):
        v = shot.get(key)
        if isinstance(v, list):
            paths.extend(str(x) for x in v)
        elif v:
            paths.append(str(v))
    # context_refs 里的 grid 宫格图（seg.grid.file 相对路径 → root 解析）
    for cref in request.context_refs or []:
        croot = Path(cref)
        if croot.is_dir():
            seg_file = (request.params or {}).get("seg_grid_file")
            if seg_file:
                paths.append(str(croot / seg_file))

    pins, seen = [], set()
    for p in paths:
        fp = Path(p)
        if not fp.is_absolute() and root is not None:
            fp = root / p
        rp = str(fp.resolve())
        if rp in seen or not fp.is_file():
            continue
        seen.add(rp)
        try:
            h = hashlib.sha1()
            with fp.open("rb") as f:
                for chunk in iter(lambda: f.read(1 << 20), b""):
                    h.update(chunk)
            pins.append({"path": str(fp), "sha1": h.hexdigest(),
                         "bytes": fp.stat().st_size})
        except OSError:
            pins.append({"path": str(fp), "sha1": None, "bytes": None})
    return pins


def save_snapshot(root: Path | None, request: TaskRequest, *, compiled: dict | None,
                  result: TaskResult | None, error: str | None = None) -> str:
    """不可变 Generation Snapshot（§7.2）：完整请求+编译 Prompt+档案/版本+生效参数+Seed 规则
    + P2 素材版本固定（asset_pins：参考资产 SHA1，历史可复现/可判过期）。"""
    if root is None:
        return ""
    sid = f"snap-{time.strftime('%Y%m%d-%H%M%S')}-{uuid.uuid4().hex[:6]}"
    out = root / "work" / "generation" / "snapshots"
    out.mkdir(parents=True, exist_ok=True)
    snap = {
        "snapshot_id": sid, "ts": time.strftime("%Y-%m-%d %H:%M:%S"),
        "request": request.model_dump(mode="json"),
        "compiled_prompt": compiled or {},
        "profile": {"adapter_id": (request.model_binding or {}).get("adapter_id"),
                    "profile_id": (request.model_binding or {}).get("profile_id"),
                    "compiler_id": request.prompt.compiler_id},
        "effective_parameters": (result.effective_parameters if result else None),
        "usage": (result.usage if result else None),
        "error": error,
        "result_artifacts": ([a.model_dump(mode="json") for a in result.artifacts] if result else None),
        "asset_pins": _asset_pins(request, root),
    }
    (out / f"{sid}.json").write_text(json.dumps(snap, ensure_ascii=False, indent=1), encoding="utf-8")
    return sid


def execute(request: TaskRequest, root: Path | None = None, *,
            compiled: dict | None = None) -> TaskResult:
    """单任务执行：校验（不通过直接抛 ValueError，调用方转 400/FILE）→ Adapter → 快照。"""
    rep = validate(request, root)
    if not rep.ok:
        raise ValueError("生成前校验未通过：\n" + "\n".join(rep.issues))
    binding = request.model_binding or {}
    adapter_id = binding["adapter_id"]
    prof_raw = hub.resolve_profile(binding.get("profile_id"), adapter_id)
    from glue.adapters import create_adapter
    ad = create_adapter(adapter_id, prof_raw if isinstance(prof_raw, dict) else None)
    try:
        result = _run(ad.execute(request))
        result.snapshot_id = save_snapshot(root, request, compiled=compiled, result=result)
        log.info("Gateway 完成 %s[%s] → %s（%.1fs）", request.task_role, request.target,
                 (result.artifacts[0].file if result.artifacts else "text"),
                 float((result.usage or {}).get("elapsed_s") or 0))
        return result
    except Exception as e:  # noqa: BLE001 —— 失败也留快照（追溯为什么没有产物）
        err = f"{type(e).__name__}: {e}"
        save_snapshot(root, request, compiled=compiled, result=None, error=err)
        raise


def execute_chain(requests: list[TaskRequest], root: Path | None = None) -> list[TaskResult]:
    """Chain Job（§10.3）：多个标准子任务按序执行；单段失败即停（后段依赖前段锚点），
    已产出段保留——由调用方（h3video.generate_shots_chained）语义保证，Gateway 只编排。"""
    results: list[TaskResult] = []
    for i, req in enumerate(requests):
        try:
            results.append(execute(req, root))
        except Exception as e:  # noqa: BLE001
            raise RuntimeError(f"链式第 {i + 1}/{len(requests)} 段失败（{req.target}）：{e}") from e
    return results


# ---------------- 同步桥与兼容入口（§10.3：现有调用方逐步改走 Gateway） ----------------

def _run(coro):
    """同步 worker 线程里执行 Adapter 协议（协议为 async——远端轮询式 Adapter 未来直接可用）。

    ComfyUI 引擎自举后会留有活动 event loop（init_extra_nodes）——嵌套 asyncio.run 会炸，
    此时把协程丢到独立线程跑；无 loop 的普通 worker 直接 asyncio.run。
    """
    import asyncio
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(coro)
    import concurrent.futures
    with concurrent.futures.ThreadPoolExecutor(max_workers=1) as ex:
        return ex.submit(asyncio.run, coro).result()


def llm_complete(provider: dict, system: str, user: str, *, max_tokens: int | None = None,
                 temperature: float | None = None, root: Path | None = None,
                 target: str = "", role: str = "repair_writer",
                 operation: str | None = None) -> dict:
    """LLM 兼容入口：语义与 llm_client.complete_json 完全一致（JSON 全保障/429/截断不变），
    额外落不可变调用快照（§7.2 追溯：为什么这一稿是这样的输出）。"""
    from glue.adapters import LLMAdapter
    from glue.contracts import PromptSpec, TaskRequest
    ad = LLMAdapter(provider)
    req = TaskRequest(task_type="llm.generate", task_role=role, target=target,
                      prompt=PromptSpec(semantic_instruction=user, system_override=system,
                                        compiler_id="llm_compiler"))
    if max_tokens is not None:
        req.params["max_tokens"] = max_tokens
    if temperature is not None:
        req.params["temperature"] = temperature
    if operation:
        req.params["operation"] = operation     # 统一推理策略（Rev.1.0）的操作类型
    rep = _run(ad.validate(req))
    if not rep.ok:
        raise ValueError("LLM 请求校验未通过：\n" + "\n".join(rep.issues))
    try:
        result = _run(ad.execute(req))
        result.snapshot_id = save_snapshot(root, req, compiled={"system_chars": len(system), "user_chars": len(user)},
                                           result=result)
        return json.loads(result.artifacts[0].content) if result.artifacts else {}
    except Exception as e:
        if isinstance(e, ValueError):
            raise
        save_snapshot(root, req, compiled=None, result=None,
                      error=f"{type(e).__name__}: {e}")
        raise
