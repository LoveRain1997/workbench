# -*- coding: utf-8 -*-
"""GPU ResourceManager（改造方案 §6.7）：GPU 管理门面，单 GPU 串行（不引入多 GPU 并发）。

- CUDA/Runtime 检查（CPU Torch → DEVICE 明确报错）+ 执行前安全阀
- P4 后执行归 h3 双服务（服务进程自管 GPU 串行与模型生命周期）；本模块只留环境体检
"""

from __future__ import annotations

import logging
import threading

log = logging.getLogger("workbench.glue.resources")

_lock = threading.Lock()


class ResourceManager:
    """进程级 GPU 环境体检门面（P4：执行归 h3 双服务，这里只做环境探测）。"""


    # ---- 环境检查 ----
    def runtime_report(self) -> dict:
        """CUDA/Torch 环境体检（Model Hub capability-probe 用）。"""
        try:
            import torch
            ok = bool(torch.cuda.is_available())
            free = total = 0.0
            if ok:
                free_b, total_b = torch.cuda.mem_get_info()
                free, total = free_b / 2**30, total_b / 2**30
            return {"cuda": ok, "torch": torch.__version__, "vram_free_gb": round(free, 1),
                    "vram_total_gb": round(total, 1),
                    "note": "" if ok else "CPU Torch：本地生图/H3 无法执行 GPU 推理（安装 CUDA 版 torch）"}
        except Exception as e:  # noqa: BLE001
            return {"cuda": False, "note": f"{type(e).__name__}: {e}"}

    def ensure_gpu(self, *, min_free_gb: float = 4.0) -> dict:
        """执行前 GPU 安全阀：CUDA 可用性 + 空闲余量（不足触发 comfy lowvram 降档，direct 内已有）。"""
        rep = self.runtime_report()
        if not rep.get("cuda"):
            from robust import errors as wb_errors
            raise wb_errors.WorkbenchError(
                "DEVICE", rep.get("note") or "GPU 环境不可用")
        if rep.get("vram_free_gb", 0) < min_free_gb:
            log.warning("空闲 VRAM %.1fGB < %.1fGB 安全阀——交给引擎 ensure_vram 常驻优先/卸载重载",
                        rep["vram_free_gb"], min_free_gb)
        return rep

    # ---- 互斥执行（对齐 direct.execute 的锁语义；Adapter 内部仍走 direct.execute 双保险） ----
    def acquire(self, owner: str) -> bool:
        with _lock:
            if self._busy_by and self._busy_by != owner:
                return False            # 占用中：调用方进 Job 排队，不抢
            self._busy_by = owner
            return True

    def release(self, owner: str) -> None:
        with _lock:
            if self._busy_by == owner:
                self._busy_by = None

    @property
    def busy_by(self) -> str | None:
        with _lock:
            return self._busy_by

    # ---- 模型生命周期 ----
    def engine_status(self) -> dict:
        from engine import direct
        st = direct._state
        return {"ready": st["ready"], "classes": len(st.get("classes") or {}),
                "busy_by": self.busy_by}

    def unload_models(self) -> dict:
        """任务完成/失败后的模型释放（显存归还）。"""
        from engine import direct
        freed = direct.unload()
        log.info("ResourceManager 卸载模型：%s", {k: freed.get(k) for k in ("vram_free_gb", "freed_gb")})
        return freed

    def reserve_vram(self, gb: float):
        """8G 卡标准模拟：进程内占住显存收缩 comfy 预算；返回句柄供调用后归还。"""
        if gb <= 0:
            return None
        import torch
        return torch.empty(int(gb * 2**30), dtype=torch.uint8, device="cuda")

    @staticmethod
    def release_reserve(handle) -> None:
        if handle is not None:
            del handle
            try:
                import torch
                torch.cuda.empty_cache()
            except Exception:  # noqa: BLE001
                pass


manager = ResourceManager()
