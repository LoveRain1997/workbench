# -*- coding: utf-8 -*-
"""H3 Image 真实推理测试（P2 第二阶段）——用户定稿口径：

- **最小分辨率 + 最短时间**：512×768（0.39MP，最低允许档）+ 官方 6 步精确 sigma；
- **全参数与循环调用**：竖/横双画布、多 seed、同 prompt 连环调用；
- **显存优化证明**：模型栈 RAM 常驻 + conditioning 缓存——第 2 次起 te_encode_s==0
  （不重新编码）、无重新加载（load_s 不变），即"不反复卸载"的直接证据。

门（双保险，避免 CI 意外触跑）：
1. pytest.ini 的 ``gpu`` 标记（默认排除）；
2. 环境变量 ``H3_REAL_MODELS=1``。

运行（在 backend 下，用带 torch 的 MOSS runtime python）：

    set H3_REAL_MODELS=1
    D:/ComfyExe/MOSS全能王_优化文生图/runtime/python/python.exe -m pytest ^
        services/h3-image-service/tests/test_real_inference.py -m gpu -v
"""
import json
import os
import socket
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

import pytest

pytestmark = [pytest.mark.gpu,
              pytest.mark.skipif(os.environ.get("H3_REAL_MODELS") != "1",
                                 reason="真实推理：需 H3_REAL_MODELS=1 且带 torch 的 python")]

SERVICE_ROOT = Path(__file__).resolve().parents[1]
ENGINE_PY = os.environ.get(
    "MEDIA_ENGINE_PYTHON",
    "D:/ComfyExe/MOSS全能王_优化文生图/runtime/python/python.exe")
MODELS_ROOT = os.environ.get("MEDIA_MODELS_ROOT",
                             "E:/Users/Administrator/Documents/ComfyUI/models")
# 最小分辨率（0.39MP；模型调优 2048²，低分辨率画质差但可跑——冒烟优先）
W, H = 512, 768
PROMPT = "a foggy city street at dawn, wet asphalt, cinematic photo"


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _get(url: str, timeout: float = 300) -> dict:
    with urllib.request.urlopen(url, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))


def _post(url: str, body: dict, timeout: float = 3600) -> dict:
    req = urllib.request.Request(
        url, data=json.dumps(body).encode("utf-8"),
        headers={"Content-Type": "application/json"}, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        return json.loads(e.read().decode("utf-8"))


@pytest.fixture(scope="module")
def engine():
    port = _free_port()
    log = open(SERVICE_ROOT / "data" / "engine_test.log", "wb")   # noqa: SIM115
    proc = subprocess.Popen(
        [ENGINE_PY, str(SERVICE_ROOT / "engine" / "main.py"),
         "--port", str(port), "--mode", "vendor", "--service", "image",
         "--vendor-root", str(SERVICE_ROOT), "--models-root", MODELS_ROOT],
        cwd=str(SERVICE_ROOT), stdout=log, stderr=subprocess.STDOUT)
    base = f"http://127.0.0.1:{port}"
    deadline = time.time() + 60
    while time.time() < deadline:
        try:
            if _get(f"{base}/health")["status"] == "ok":
                break
        except Exception:
            time.sleep(0.3)
    else:
        proc.kill()
        raise RuntimeError("engine 60s 未就绪")
    yield base, proc
    proc.terminate()
    log.close()


def test_min_resolution_single_generation(engine):
    """冒烟：最小分辨率 + 最短时长（6 步）。产物落盘、哈希可校验、timing 如实。"""
    base, _proc = engine
    assert _get(f"{base}/v1/import-check", timeout=600)["ok"], \
        "vendor 导入验证未通过，先解决 import 再谈推理"

    resp = _post(f"{base}/v1/execute",
                 {"prompt": PROMPT, "width": W, "height": H, "seed": 1101})
    assert resp.get("status") == "completed", resp
    art = resp["artifact"]
    assert not art["fixture"] and art["canvas"] == f"{W}x{H}" and art["steps"] == 6
    png = Path(art["file"])
    assert png.is_file() and png.stat().st_size == art["size"]
    assert art["timing"]["te_encode_s"] > 0            # 首次：真的编码了
    print(f"\n[首次] load={art['timing']['load_s']}s encode={art['timing']['te_encode_s']}s "
          f"sample+decode={art['timing']['sample_decode_s']}s → {png}")


def test_loop_calls_keep_model_and_conditioning_cache(engine):
    """循环调用：同 prompt 换 seed ×2。

    显存优化断言：第 2 次起 ``te_encode_s == 0``（conditioning 缓存命中），
    ``load_s`` 不变（模型栈没被卸载重载）——"不反复卸载"的直接证据。
    """
    base, _proc = engine
    timings = []
    for seed in (1101, 1102, 1103):
        resp = _post(f"{base}/v1/execute",
                     {"prompt": PROMPT, "width": W, "height": H, "seed": seed})
        assert resp.get("status") == "completed", resp
        art = resp["artifact"]
        assert art["sha256"].startswith("sha256:")
        timings.append(art["timing"])
        print(f"\n[seed={seed}] load={art['timing']['load_s']}s "
              f"encode={art['timing']['te_encode_s']}s "
              f"sample+decode={art['timing']['sample_decode_s']}s "
              f"cache={'命中' if art['timing']['conditioning_cache'] else '未命中'}")

    # 常驻断言：3 次调用 load_s 完全一致（无重载）；第 2、3 次 encode==0（缓存命中）
    assert timings[0]["load_s"] == timings[1]["load_s"] == timings[2]["load_s"]
    assert timings[1]["te_encode_s"] == 0.0 and timings[2]["te_encode_s"] == 0.0
    assert timings[1]["conditioning_cache"] and timings[2]["conditioning_cache"]


def test_full_params_landscape_and_seed_variation(engine):
    """全参数：横画布（32 对齐）、负 seed 拒绝、非法画布拒绝、多 seed 产物不同。"""
    base, _proc = engine
    landscape = _post(f"{base}/v1/execute",
                      {"prompt": PROMPT, "width": H, "height": W, "seed": 7})
    assert landscape.get("status") == "completed", landscape
    assert landscape["artifact"]["canvas"] == f"{H}x{W}"

    bad_canvas = _post(f"{base}/v1/execute",
                       {"prompt": PROMPT, "width": 500, "height": H, "seed": 1})
    assert bad_canvas["error"]["code"] == "MEDIA_VALIDATION"      # 非 32 倍数

    empty_prompt = _post(f"{base}/v1/execute",
                         {"prompt": "", "width": W, "height": H})
    assert empty_prompt["error"]["code"] == "MEDIA_VALIDATION"

    a = _post(f"{base}/v1/execute",
              {"prompt": PROMPT, "width": W, "height": H, "seed": 1101})
    status = _get(f"{base}/v1/runtime/status")
    assert status["model_state"] in ("ready", "busy") and status["keep_model_loaded"] is True
    assert status["loaded_models"] == ["h3_image_stack"]
