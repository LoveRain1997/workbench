# -*- coding: utf-8 -*-
"""H3 真实链诊断（用户点名 minimax_h3_image_pruned_bf16）：进程内执行 + 死因现场记录。

上次 H3 链经 HTTP 跑是静默死（无 traceback）。本脚本：
- 进程内直接构造 WorkflowImageEngine（不经子进程，崩溃前日志全保留）；
- 后台线程每 2s 采样 RAM/VRAM → 崩溃前最后一行就是现场；
- stdout 行缓冲 flush，logging INFO 让 comfy 内部加载日志可见。

用法：
    "MOSS runtime python" -I tools/diag_h3_real.py [models_root]
"""

import json
import logging
import sys
import threading
import time
from pathlib import Path

SERVICE_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SERVICE_ROOT))

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(name)s %(levelname)s %(message)s",
    stream=sys.stdout,
)

MODELS_ROOT = sys.argv[1] if len(sys.argv) > 1 else \
    "E:/Users/Administrator/Documents/ComfyUI/models"
W, H, SEED = 512, 768, 42


def sample_mem() -> str:
    parts = []
    try:
        import psutil

        vm = psutil.virtual_memory()
        parts.append(f"RAM_used={vm.used / 2**30:.1f}G avail={vm.available / 2**30:.1f}G")
    except Exception:
        import ctypes

        class MEMORYSTATUSEX(ctypes.Structure):
            _fields_ = [("dwLength", ctypes.c_ulong), ("dwMemoryLoad", ctypes.c_ulong),
                        ("ullTotalPhys", ctypes.c_ulonglong), ("ullAvailPhys", ctypes.c_ulonglong),
                        ("ullTotalPageFile", ctypes.c_ulonglong), ("ullAvailPageFile", ctypes.c_ulonglong),
                        ("ullTotalVirtual", ctypes.c_ulonglong), ("ullAvailVirtual", ctypes.c_ulonglong),
                        ("ullAvailExtendedVirtual", ctypes.c_ulonglong)]

        st = MEMORYSTATUSEX(); st.dwLength = ctypes.sizeof(MEMORYSTATUSEX)
        ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(st))
        total, avail = st.ullTotalPhys / 2**30, st.ullAvailPhys / 2**30
        parts.append(f"RAM_used={total - avail:.1f}G avail={avail:.1f}G")
    try:
        import torch

        if torch.cuda.is_available():
            free, total = torch.cuda.mem_get_info()
            parts.append(f"VRAM_free={free / 2**30:.1f}G/{total / 2**30:.1f}G")
    except Exception:
        pass
    return " ".join(parts)


def watcher(stop: threading.Event) -> None:
    while not stop.wait(2.0):
        print(f"[mem] {time.strftime('%H:%M:%S')} {sample_mem()}", flush=True)


def main() -> int:
    stop = threading.Event()
    threading.Thread(target=watcher, args=(stop,), daemon=True).start()
    print(f"[diag] H3 图像链 {W}x{H} seed={SEED} models={MODELS_ROOT}", flush=True)
    print(f"[diag] start {sample_mem()}", flush=True)

    from engine.inference import WorkflowImageEngine

    eng = WorkflowImageEngine(
        models_root=Path(MODELS_ROOT),
        artifacts_dir=SERVICE_ROOT / "data" / "artifacts",
        files={
            "diffusion": "minimax_h3_image_pruned_bf16.safetensors",
            "text_encoder": "qwen3vl_32b_minimax_h3_int8_convrot.safetensors",
            "vae": "minimax_h3_image_vae_fp16.safetensors",
        },
        keep_loaded=True,
        plan_path=SERVICE_ROOT / "engine" / "graph_plan.json",
    )
    print("[diag] engine 构造完成，开始 generate（TE 编码 → DiT 采样）…", flush=True)
    try:
        result = eng.generate(
            prompt="a foggy city street at dawn, wet asphalt, cinematic photo",
            width=W, height=H, seed=SEED)
    except Exception as exc:                                # noqa: BLE001
        import traceback

        print(f"[diag] Python 异常：{exc}\n{traceback.format_exc()}", flush=True)
        return 1
    png = result.pop("png")
    out = SERVICE_ROOT / "data" / "artifacts" / "diag_h3_512x768.png"
    out.write_bytes(png)
    print(f"[diag] 完成 {json.dumps(result, ensure_ascii=False)}", flush=True)
    print(f"[diag] 产物 {out} ({len(png)}B)", flush=True)
    print(f"[diag] end {sample_mem()}", flush=True)
    stop.set()
    return 0


if __name__ == "__main__":
    sys.exit(main())
