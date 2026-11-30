# -*- coding: utf-8 -*-
"""真实推理冒烟（P2b 验收）：vendor 模式引擎执行冻结精准Sigma图。

最小分辨率 512×768（用户定稿测试口径）；显存被外部应用（basalt）挤兑时
依赖 wf_runtime 的 lowvram 自动降档 + ComfyUI 流式装载，不硬卡 VRAM 下限。
产物落 data/artifacts/，timing 打到 stdout（模型常驻 / 缓存命中证据）。

用法：
    "MOSS runtime python" tools/smoke_real_inference.py <models_root> [prompt]
"""

import json
import socket
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

SERVICE_ROOT = Path(__file__).resolve().parents[1]
MODELS_ROOT = sys.argv[1] if len(sys.argv) > 1 else \
    "E:/Users/Administrator/Documents/ComfyUI/models"
PLAN = sys.argv[2] if len(sys.argv) > 2 else "graph_plan.json"
PROMPT = sys.argv[3] if len(sys.argv) > 3 else \
    "a foggy city street at dawn, wet asphalt, cinematic photo"
W, H, SEED = 512, 768, 42


def main() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    log = open(SERVICE_ROOT / "data" / "engine_real.log", "wb")  # noqa: SIM115
    proc = subprocess.Popen(
        [sys.executable, "-B", str(SERVICE_ROOT / "engine" / "main.py"),
         "--port", str(port), "--mode", "vendor", "--service", "image",
         "--vendor-root", str(SERVICE_ROOT), "--models-root", MODELS_ROOT,
         "--plan", PLAN],
        stdout=log, stderr=subprocess.STDOUT)
    base = f"http://127.0.0.1:{port}"
    try:
        for _ in range(600):
            try:
                urllib.request.urlopen(base + "/health", timeout=2)
                break
            except Exception:
                if proc.poll() is not None:
                    print("engine 提前退出：")
                    print(log.read().decode("utf-8", "replace")[-2000:])
                    return 1
                time.sleep(0.3)
        else:
            print("engine 3min 未就绪")
            return 1

        print(f"POST /v1/execute {W}x{H} seed={SEED}（流式装载，可能数分钟）…",
              flush=True)
        t0 = time.time()
        req = urllib.request.Request(
            base + "/v1/execute",
            data=json.dumps({"prompt": PROMPT, "width": W, "height": H,
                             "seed": SEED}).encode("utf-8"),
            headers={"Content-Type": "application/json"}, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=3300) as r:
                resp = json.loads(r.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            print("HTTP", e.code, json.loads(e.read().decode("utf-8")))
            return 1
        wall = time.time() - t0
        if resp.get("status") != "completed":
            print("失败：", json.dumps(resp, ensure_ascii=False)[:1500])
            return 1
        art = resp["artifact"]
        print(f"完成 wall={wall:.0f}s timing={json.dumps(art['timing'])}")
        print(f"artifact: {art['file']} ({art['size']}B) canvas={art['canvas']} "
              f"steps={art['steps']} sampler={art['sampler']}")
        # 循环调用第二发：同参数 → 执行器指纹缓存应全命中（模型不重载）
        req = urllib.request.Request(
            base + "/v1/execute",
            data=json.dumps({"prompt": PROMPT, "width": W, "height": H,
                             "seed": SEED + 1}).encode("utf-8"),
            headers={"Content-Type": "application/json"}, method="POST")
        with urllib.request.urlopen(req, timeout=3300) as r:
            resp2 = json.loads(r.read().decode("utf-8"))
        art2 = resp2["artifact"]
        print(f"第二发 timing={json.dumps(art2['timing'])}")
        return 0
    finally:
        proc.terminate()
        log.close()


if __name__ == "__main__":
    sys.exit(main())
