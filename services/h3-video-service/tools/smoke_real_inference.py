# -*- coding: utf-8 -*-
"""H3 视频真实推理冒烟（P3 验收）：vendor 模式执行官方长视频冻结图。

最小口径（用户定稿）：最短时长 0.5s（帧数公式 17n+5 → 29 帧）+ 最小分辨率。
参考图/音频用 plan 原值（E: input 目录素材——--input-root 接线）。

用法：
    "MOSS runtime python" -I tools/smoke_real_inference.py [models_root] [input_root]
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
INPUT_ROOT = sys.argv[2] if len(sys.argv) > 2 else \
    "E:/Users/Administrator/Documents/ComfyUI/input"
DURATION_S, SEED = 0.5, 42


def main() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    log = open(SERVICE_ROOT / "data" / "engine_real.log", "wb")  # noqa: SIM115
    proc = subprocess.Popen(
        [sys.executable, "-X", "faulthandler", "-B",
         str(SERVICE_ROOT / "engine" / "main.py"),
         "--port", str(port), "--mode", "vendor", "--service", "video",
         "--vendor-root", str(SERVICE_ROOT), "--models-root", MODELS_ROOT,
         "--input-root", INPUT_ROOT],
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

        body = {"prompt": "the two chibi characters wave and dance gently, "
                          "camera fixed", "duration_s": DURATION_S, "seed": SEED,
                "width": 512, "height": 512}
        print(f"POST /v1/execute {body}（流式装载，可能十余分钟）…", flush=True)
        req = urllib.request.Request(
            base + "/v1/execute", data=json.dumps(body).encode("utf-8"),
            headers={"Content-Type": "application/json"}, method="POST")
        t0 = time.time()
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
        print(f"artifact: {art.get('file')} ({art.get('size')}B)")
        return 0
    finally:
        proc.terminate()
        log.close()


if __name__ == "__main__":
    sys.exit(main())
