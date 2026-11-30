# -*- coding: utf-8 -*-
"""h3 双服务共享 Engine 内核（单一代码源，2026-11-28 用户定稿）。

收敛两服务 engine/main.py 的**结构同源部分**（P4 审查阻断 4 的根治）：
- EngineState 骨架：字段 / manifest / import 校验 / MEDIA_* 错误包装 / 串行锁
- execute 模板方法：模式校验 → vendor import 诚实门 → 串行 → provider 钩子 →
  请求解析钩子 → 产物落盘钩子 → 异常全量入 last_error
- HTTP handler 工厂：/health（degraded 如实暴露）/ /v1/import-check /
  /v1/runtime/status / /v1/execute——四端点两服务完全一致，只写一份

服务特化（各自 engine/main.py 的子类实现，不进本文件）：
- _provider()：simulate 分支语义 + vendor 冻结图引擎构造（WorkflowImage/VideoEngine）
- _parse_request()：image 512 默认画幅 / video 额外 duration_s
- _finalize()：png 落盘 / mp4 落盘 + 各自 artifact 字段
- _extra_import_modules()：image 多校验 nodes 层（folder_paths/nodes）
- main() argparse：--input-root 等各自参数

消费方式：服务 engine/main.py 顶部把 ``services/`` 目录插进 sys.path 后
``from h3_shared.kernel import EngineKernel, build_handler``。
"""

from __future__ import annotations

import hashlib
import json
import os
import sys
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from h3_shared.errors import MediaError  # noqa: F401 —— 服务层旧 import 兼容再导出

_started = time.time()                                   # uptime 起点（模块加载时）

# tqdm 进度补丁（2026-11-29）：服务进程内越早装越好——节点/comfy import 之后
# 创建的所有进度条都会经类级补丁上报；/health 的 progress 字段消费
try:
    from h3_shared.progress import install as _progress_install
    _progress_install()
except Exception:                                        # noqa: BLE001 —— 追踪 fail-open
    pass


def module_name_of(entrypoint: str) -> str:
    """``comfy/ldm/minimax/model.py`` → ``comfy.ldm.minimax.model``。"""
    return entrypoint.removesuffix(".py").replace("/", ".")


class EngineKernel:
    """Engine 进程内状态基类：模型栈 + §8.3 状态机 + 生成串行锁。"""

    def __init__(self, *, mode: str, vendor_root: Path, service: str,
                 models_root: Path | None, service_root: Path,
                 keep_loaded: bool = True, plan: str = "graph_plan.json",
                 input_root: str | None = None,
                 idle_unload_s: int | None = None):
        self.mode = mode
        self.vendor_root = vendor_root
        self.service = service
        self.service_root = Path(service_root)
        self.models_root = models_root
        self.keep_loaded = keep_loaded
        self.plan = plan
        self.input_root = input_root            # video 消费（参考图/音频/视频源根）
        self.manifest = self._load_manifest()
        self.import_report: dict | None = None
        self.python = sys.version.split()[0]
        self.model_state = "unloaded"           # unloaded/loading/ready/busy/unloading/error
        self.provider = None                    # 惰性构造（torch 只在 vendor 模式加载）
        self._gen_lock = threading.Lock()
        self.last_error: dict | None = None
        # P4 审查阻断 3：vendor 模式启动即跑 import 校验（纯 import，不加载模型）——
        # /health 从第一次响应起就如实暴露 degraded，execute 对坏闭包快速诚实失败
        # 空闲自动卸载（2026-11-28 用户定案：模型跑完没任务不要占显存）：
        # keep_loaded 常驻只在有任务流时成立——空闲超过 idle_unload_s 自动 unload，
        # 下次生成 _ensure/provider 惰性重建（首张慢，但显存归还给系统/其他应用）。
        # 0 = 关闭；默认 300s（5 分钟）。env MEDIA_IDLE_UNLOAD_S 可覆盖。
        self.idle_unload_s = int(idle_unload_s
                                 if idle_unload_s is not None
                                 else os.environ.get("MEDIA_IDLE_UNLOAD_S") or 300)
        # 空闲自动关闭（2026-11-29 用户定案：视频服务 50GB+ 内存常驻不可接受）：
        # 空闲监视触发卸载后，整个服务进程退出——显存 + 内存一并归还系统；
        # 下个请求 supervisor ensure_service 检测端口已死自动拉起（冷启动）。
        # 0 = 关闭（默认开启）。env MEDIA_IDLE_EXIT_S 可覆盖。
        self.idle_exit = os.environ.get("MEDIA_IDLE_EXIT_S", "1") != "0"
        # 排队上限（2026-11-28「排队不重试」）：env MEDIA_QUEUE_TIMEOUT_S 覆盖
        self.queue_timeout_s = float(os.environ.get("MEDIA_QUEUE_TIMEOUT_S") or 1800)
        self.current = None                     # 引擎正在执行的任务（UI 引擎卡数据源）
        self._waiters = 0                       # 排队等待 gen_lock 的请求数（卸载决策依据）
        # 双向恢复·孤儿看门狗：只在 supervisor spawn 的真实服务里启用（env 置位）。
        # 优雅重启有 handoff 宽限标记 → 服务存活（模型不重载，新后端收养）；
        # 后端真死心跳丢失 → 自杀释放显存（孤儿物理根除，替代 Job Object）。
        if os.environ.get("WB_ORPHAN_WATCHDOG") == "1":
            threading.Thread(target=self._orphan_watchdog_loop, daemon=True,
                             name="orphan-watchdog").start()
        self._last_done = time.monotonic()      # 最近一次 execute 结束时刻（监视起点）
        if mode == "vendor":
            self.run_import_check()
            if self.idle_unload_s > 0:
                threading.Thread(target=self._idle_monitor_loop, daemon=True,
                                 name=f"idle-unload-{service}").start()

    # ---- manifest / 错误 ----
    def _load_manifest(self) -> dict:
        path = self.service_root / "vendor-manifest.json"
        return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}

    @staticmethod
    def _err(code: str, message: str) -> Exception:
        """轻量 MEDIA_* 错误（不 import app.*——见 execute docstring）。"""
        err = RuntimeError(f"{code}: {message}")
        err.code = code                                  # type: ignore[attr-defined]
        return err

    # ---- import 闭包校验（诚实失败纪律）----
    def _extra_import_modules(self) -> list[str]:
        """服务特化补充校验的模块（image 校验 nodes 层；video 默认无）。"""
        return []

    def run_import_check(self, *, fresh: bool = False) -> dict:
        """逐个 import 闭包入口 + 管理层，报告成功/失败。**不加载模型**。"""
        if self.import_report is not None and not fresh:
            return self.import_report
        entrypoints = self.manifest.get("entrypoints") or []
        modules = sorted({module_name_of(e) for e in entrypoints})
        for extra in ("comfy.model_management", "comfy.ops", "comfy.samplers",
                      "comfy.sample", "comfy.sd"):
            if extra not in modules:
                modules.append(extra)
        modules.extend(m for m in self._extra_import_modules() if m not in modules)
        results = []
        for mod in modules:
            record: dict = {"module": mod, "ok": False}
            t0 = time.time()
            try:
                __import__(mod)
                record["ok"] = True
            except BaseException as exc:                    # noqa: BLE001 —— 逐模块隔离，如实上报
                record["error"] = f"{type(exc).__name__}: {exc}"
            record["elapsed_s"] = round(time.time() - t0, 2)
            results.append(record)
        self.import_report = {
            "ok": all(r["ok"] for r in results),
            "python": self.python,
            "vendor_revision": self.manifest.get("source_revision"),
            "modules": results,
        }
        return self.import_report

    # ---- 服务特化钩子 ----
    def _provider(self, request: dict | None = None):
        """推理提供者（惰性构造）。image/_SimulateProvider；video/WorkflowVideoEngine。

        request 级 plan 切换（2026-11-29 多工作流）：video 子类按 request["plan"]
        路由到对应 plan 的引擎实例；image/simulate 忽略该参数。"""
        raise NotImplementedError("服务子类必须实现 _provider()")

    def _parse_request(self, request: dict) -> dict:
        """请求 → provider.generate(**kwargs)。公共段：prompt/width/height/seed。"""
        width = int(request.get("width") or 512)
        height = int(request.get("height") or 512)
        seed = request.get("seed")
        seed = int(seed) if seed is not None else int(time.time())
        prompt = str(request.get("prompt") or "").strip()
        if not prompt:
            raise self._err("MEDIA_VALIDATION", "prompt 不能为空")
        return {"prompt": prompt, "width": width, "height": height, "seed": seed}

    def _finalize(self, result: dict, request: dict) -> dict:
        """provider 产物 → 落盘 artifacts/ + artifact 响应字典（服务特化）。"""
        raise NotImplementedError("服务子类必须实现 _finalize()")

    # ---- execute 模板 ----
    def execute(self, request: dict) -> dict:
        """真实/模拟生成（串行）。返回 artifact 字典（含 timing 证明常驻优化）。

        注意：本方法与其异常路径**不 import 任何 app.* 模块**——
        execute 失败时再回头 import 会把真因吞掉（P2 实测教训）。
        MEDIA_* 错误用 duck-typing 识别（有 .code 属性即原样映射）。
        """
        if self.mode not in ("vendor", "simulate"):
            raise self._err("MEDIA_NOT_IMPLEMENTED",
                            f"模式 {self.mode!r} 没有真实推理；用 vendor / simulate")
        if self.mode == "vendor":
            rep = self.run_import_check()
            if not rep.get("ok"):
                bad = [f"{r['module']}: {r.get('error')}"
                       for r in rep.get("modules", []) if not r["ok"]]
                raise self._err("MEDIA_ENGINE_START_FAILED",
                                "vendor 闭包 import 校验失败（依赖坏了必须诚实失败）："
                                + "; ".join(bad[:6]))
        # 2026-11-28 用户定案「重试就是垃圾设计」：锁被占=排队等待（模型装载/上一次
        # 生成结束后自动接手），不再 MEDIA_GPU_BUSY 秒失败。排队上限 MEDIA_QUEUE_TIMEOUT_S
        # （默认 1800s，覆盖 16GB 模型冷装载 15-20 分钟）；超时才诚实报 MEDIA_ENGINE_BUSY。
        self._waiters += 1
        try:
            acquired = self._gen_lock.acquire(timeout=self.queue_timeout_s)
        finally:
            self._waiters -= 1
        if not acquired:
            raise self._err("MEDIA_ENGINE_BUSY",
                            f"引擎排队超时（{int(self.queue_timeout_s)}s）——前序任务仍未结束")
        try:
            self.current = {"tag": str((request or {}).get("_tag") or ""),
                            "started": time.strftime("%H:%M:%S")}
            self.model_state = "busy"
            try:
                provider = self._provider(request)
                result = provider.generate(**self._parse_request(request))
                artifact = self._finalize(result, request)
                self.model_state = "ready" if self.keep_loaded else "unloaded"
                return artifact
            except Exception as exc:                     # noqa: BLE001 —— traceback 全量入 last_error
                self._last_done = time.monotonic()
                import traceback

                detail = traceback.format_exc()
                code = getattr(exc, "code", "MEDIA_ENGINE_CRASHED")
                http_status = getattr(exc, "http_status", None)
                self.last_error = {"code": code, "message": str(exc),
                                   "traceback": detail}
                self.model_state = "ready" if self.provider is not None else "error"
                wrapped = RuntimeError(f"{code}: {exc}\n{detail}")
                wrapped.code = code                      # type: ignore[attr-defined]
                wrapped.http_status = http_status        # type: ignore[attr-defined]
                raise wrapped from exc
            finally:
                self._last_done = time.monotonic()       # 成功/失败都起算空闲倒计时
        finally:
            self.current = None
            self._gen_lock.release()
            # 2026-11-28 用户定案「生成完没任务立即退出模型」：短宽限窗口后无新请求
            # → 立即卸载显存（不等 idle_unload_s 的 300s）。窗口 10s 的原因：批量包批
            # 逐张串行请求之间存在毫秒级间隙（落盘回填），必须容忍——否则批量 13 张
            # = 13 次重装载。窗口内有新请求（_waiters>0）→ 保持常驻。
            if self.provider is not None:
                import threading as _th
                def _maybe_unload() -> None:
                    for _ in range(10):
                        time.sleep(1)
                        if self._waiters > 0:
                            return                   # 有新请求排队：保持装载
                    if self._waiters > 0 or self.provider is None or self._gen_lock.locked():
                        return
                    unload = getattr(self.provider, "unload", None)
                    if not callable(unload):
                        return
                    try:
                        self.model_state = "unloading"
                        unload()
                        self.model_state = "unloaded"
                        print("[unload] 任务完成且 10s 无新请求——模型已卸载，显存已归还", flush=True)
                    except Exception as e:           # noqa: BLE001 —— 卸载失败不吞产物
                        self.model_state = "error"
                        self.last_error = {"code": "MEDIA_UNLOAD_FAILED", "message": str(e)}
                _th.Thread(target=_maybe_unload, daemon=True, name="post-task-unload").start()


    # ---- 孤儿看门狗（双向恢复）----
    def _orphan_watchdog_loop(self) -> None:
        """监视后端心跳文件（后端常驻线程每 5s touch）。

        心跳新鲜 → 正常；restart.handoff 宽限标记（<120s）→ 优雅重启中，不自杀；
        心跳丢失 >35s 且无宽限 → 后端已真死，本服务是孤儿 → os._exit 释放显存。
        服务刚拉起的 180s 内心跳文件可能尚未建立（后端先于一切 spawn）→ 宽限。"""
        hb = os.environ.get("WB_BACKEND_HB") or ""
        while True:
            time.sleep(10)
            try:
                if time.time() - _started < 180.0:
                    continue                     # 冷启动宽限：等后端心跳建立
                handoff = os.path.join(os.path.dirname(hb), "restart.handoff") if hb else ""
                if handoff and os.path.isfile(handoff) and \
                        time.time() - os.path.getmtime(handoff) < 120.0:
                    continue                     # 优雅重启宽限期：新后端即将接管
                if not hb or not os.path.isfile(hb) or \
                        time.time() - os.path.getmtime(hb) > 35.0:
                    print("[orphan-watchdog] 后端心跳丢失>35s 且无重启宽限——判定孤儿，"
                          "自杀释放显存", flush=True)
                    os._exit(0)
            except Exception:
                pass                             # 看门狗自身故障不杀服务

    # ---- 空闲自动卸载 ----
    def _idle_monitor_loop(self) -> None:
        """后台监视：空闲超 idle_unload_s 且模型常驻 → 调 provider.unload() 释放显存。

        只在 ready（非 busy/error）且 gen_lock 未持有时触发；unload 由服务子类实现
        （executor.unload_all + 自举状态复位），完成后 model_state=unloaded，
        下一次 execute 走惰性重建。"""
        while True:
            time.sleep(20)
            try:
                if self.idle_unload_s <= 0 or not self.keep_loaded:
                    continue
                if self.provider is None or self.model_state != "ready":
                    continue
                if self._gen_lock.locked():
                    continue
                if time.monotonic() - self._last_done < self.idle_unload_s:
                    continue
                unload = getattr(self.provider, "unload", None)
                if not callable(unload):
                    continue
                self.model_state = "unloading"
                unload()
                self.model_state = "unloaded"
                print(f"[idle] 空闲 {self.idle_unload_s}s——模型已卸载，显存已释放"
                      f"（下次生成自动重载）", flush=True)
                if self.idle_exit:
                    # 用户定案（2026-11-29）：没任务了就自动关闭——进程退出归还
                    # 全部内存；下个请求 supervisor 按需拉起（排队上限 1800s 覆盖冷启动）。
                    print("[idle] 无任务——服务进程自动退出（下个请求自动拉起）", flush=True)
                    time.sleep(1.0)
                    os._exit(0)
            except Exception as e:                       # noqa: BLE001 —— 卸载失败不杀监视线程
                self.model_state = "error"
                self.last_error = {"code": "MEDIA_UNLOAD_FAILED", "message": str(e)}


def build_handler(state: EngineKernel):
    """HTTP handler 工厂（四端点两服务一致，只写一份）。"""

    class Handler(BaseHTTPRequestHandler):
        def _send(self, status: int, body: dict) -> None:
            payload = json.dumps(body, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def _media_error_body(self, exc):
            return {"error": {"code": getattr(exc, "code", "MEDIA_ENGINE_CRASHED"),
                              "message": str(exc),
                              "http_status": getattr(exc, "http_status", 500)}}

        def do_GET(self):                                # noqa: N802 —— http.server 命名
            path = self.path.split("?")[0]
            if path == "/health":
                degraded = (state.mode == "vendor"
                            and state.import_report is not None
                            and not state.import_report.get("ok"))
                try:
                    from h3_shared.progress import snapshot as _snap
                    progress = _snap()
                except Exception:                       # noqa: BLE001 —— 进度追踪 fail-open
                    progress = None
                self._send(200, {"status": "degraded" if degraded else "ok",
                                 "engine": True, "mode": state.mode,
                                 "model_state": state.model_state,
                                 "current": state.current,
                                 "progress": progress,
                                 "degraded_reason": ("vendor 闭包 import 失败——execute 将拒绝任务"
                                                     if degraded else ""),
                                 "uptime_s": round(time.time() - _started, 1)})
            elif path == "/v1/import-check":
                fresh = "fresh=1" in self.path
                try:
                    self._send(200, state.run_import_check(fresh=fresh))
                except Exception as exc:                 # noqa: BLE001
                    self._send(500, {"ok": False, "error": f"{type(exc).__name__}: {exc}"})
            elif path == "/v1/interrupt":
                # 真中断（2026-11-29「发送停止请求后视频模型没有停止」）：
                # ComfyUI 标准机制——采样循环每步检查 interrupt 标志，抛
                # InterruptProcessingException → 节点报错 → execute 退出 → 显存释放。
                # 当前步（~9s lowvram）跑完后生效；不可中断的 CPU 装载阶段只能等其完成。
                try:
                    import comfy.model_management as _mm
                    _mm.interrupt_current_processing()
                    self._send(200, {"ok": True,
                                     "msg": "interrupt 已置位——当前采样步后中止（execute 将以错误退出，产物丢弃）"})
                except Exception as exc:                # noqa: BLE001 —— fail-open
                    self._send(200, {"ok": False, "error": f"{type(exc).__name__}: {exc}"})
            elif path == "/v1/runtime/status":
                import_ok = bool((state.import_report or {}).get("ok")) if state.mode == "vendor" else True
                self._send(200, {
                    "engine": import_ok, "degraded": not import_ok,
                    "mode": state.mode, "python": state.python,
                    "service": state.service,
                    "vendor_revision": state.manifest.get("source_revision"),
                    "vendor_files": len(state.manifest.get("file_hash_manifest") or {}),
                    "vendor": {"mode": state.mode,
                               "imported": state.provider is not None
                               and state.mode == "vendor",
                               "source_revision": state.manifest.get("source_revision")},
                    "model_state": state.model_state,
                    "loaded_models": ([f"h3_{state.service}_stack"]
                                      if state.provider else []),
                    "keep_model_loaded": state.keep_loaded,
                    "last_error": state.last_error,
                    "import_check_ok": (state.import_report or {}).get("ok"),
                })
            else:
                self._send(404, {"error": {"code": "MEDIA_OUTPUT_MISSING",
                                           "message": f"未知路径 {path}"}})

        def do_POST(self):                               # noqa: N802
            path = self.path.split("?")[0]
            if path == "/v1/interrupt":
                # 真中断（2026-11-29）：ComfyUI 标准机制——采样循环每步检查标志，
                # 抛 InterruptProcessingException → execute 错误退出 → 显存释放。
                # 当前步（~9s lowvram）跑完生效；CPU 装载阶段不可中断（诚实边界）。
                try:
                    import comfy.model_management as _mm
                    _mm.interrupt_current_processing()
                    self._send(200, {"ok": True,
                                     "msg": "interrupt 已置位——当前采样步后中止（execute 以错误退出，产物丢弃）"})
                except Exception as exc:                 # noqa: BLE001 —— fail-open
                    self._send(200, {"ok": False, "error": f"{type(exc).__name__}: {exc}"})
                return
            if path != "/v1/execute":
                self._send(404, {"error": {"code": "MEDIA_OUTPUT_MISSING",
                                           "message": f"未知路径 {path}"}})
                return
            length = int(self.headers.get("Content-Length") or 0)
            try:
                request = json.loads(self.rfile.read(length) or b"{}")
            except json.JSONDecodeError as exc:
                self._send(422, {"error": {"code": "MEDIA_VALIDATION",
                                           "message": f"请求体不是合法 JSON：{exc}"}})
                return
            try:
                artifact = state.execute(request)
                self._send(200, {"status": "completed", "artifact": artifact})
            except Exception as exc:                     # noqa: BLE001 —— MEDIA_* 原样映射
                self._send(getattr(exc, "http_status", None) or 500,
                           self._media_error_body(exc))

        def log_message(self, fmt, *args):               # noqa: N802 —— 静默（日志由 Controller 管）
            pass

    return Handler
