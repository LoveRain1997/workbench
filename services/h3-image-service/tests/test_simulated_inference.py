# -*- coding: utf-8 -*-
"""H3 Image 推理服务机制测试（simulate 后端——用户定稿"不拉 basalt 自己模拟"）。

真实 vendor 推理链（comfy 后端）已实现但需要 GPU——basalt 常驻期间不跑；
那部分在 ``tests/test_real_inference.py``（gpu 标记门控）。

本文件用 **simulate 后端**（确定性 PNG，不 import torch/comfy）端到端验证服务机制，
正是用户要求的口径：

- **最小分辨率 + 最短时长**：512×768 + 官方 6 步精确 sigma；
- **全参数**：竖/横画布、多 seed、非法画布/空 prompt 拒绝；
- **循环调用 + 显存优化证明**：同 prompt 连环调用，第 2 次起
  ``te_encode_s == 0``（conditioning 缓存命中）、``load_s`` 恒定（模型栈不重载）。
"""
import json
import socket
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

import pytest

SERVICE_ROOT = Path(__file__).resolve().parents[1]
ENGINE_PY = sys.executable                      # 模拟模式零第三方依赖，任意 python 均可
W, H = 512, 768
PROMPT = "a foggy city street at dawn, wet asphalt, cinematic photo"


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _get(url: str, timeout: float = 60) -> dict:
    with urllib.request.urlopen(url, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))


def _post(url: str, body: dict, timeout: float = 300) -> dict:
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
    log = open(SERVICE_ROOT / "data" / "engine_sim.log", "wb")   # noqa: SIM115
    proc = subprocess.Popen(
        [ENGINE_PY, "-B", str(SERVICE_ROOT / "engine" / "main.py"),
         "--port", str(port), "--mode", "simulate", "--service", "image",
         "--vendor-root", str(SERVICE_ROOT)],
        cwd=str(SERVICE_ROOT), stdout=log, stderr=subprocess.STDOUT)
    base = f"http://127.0.0.1:{port}"
    deadline = time.time() + 30
    while time.time() < deadline:
        try:
            if _get(f"{base}/health")["status"] == "ok":
                break
        except Exception:
            if proc.poll() is not None:
                raise RuntimeError("engine 进程提前退出，日志 data/engine_sim.log")
            time.sleep(0.2)
    else:
        proc.kill()
        raise RuntimeError("engine 30s 未就绪")
    yield base, proc
    proc.terminate()
    log.close()


def test_simulated_generation_min_resolution(engine):
    """冒烟：最小分辨率 + 6 步。PNG 落盘、simulated 如实标注、首编成本记录。"""
    base, _proc = engine
    resp = _post(f"{base}/v1/execute",
                 {"prompt": PROMPT, "width": W, "height": H, "seed": 1101})
    assert resp.get("status") == "completed", resp
    art = resp["artifact"]
    assert art["simulated"] is True and not art["fixture"]
    assert art["canvas"] == f"{W}x{H}" and art["steps"] == 6 and art["sampler"] == "euler"
    png = Path(art["file"])
    assert png.is_file() and png.stat().st_size == art["size"]
    assert png.read_bytes()[:8] == b"\x89PNG\r\n\x1a\n"
    assert art["timing"]["te_encode_s"] > 0            # 首次：真的（模拟）编码了
    assert art["timing"]["conditioning_cache"] is False


def test_loop_calls_prove_cache_and_no_reload(engine):
    """循环调用 ×3（同 prompt 换 seed）——不反复卸载的直接证据：

    - ``load_s`` 三次完全一致：模型栈没有重载；
    - 第 2、3 次 ``te_encode_s == 0``：conditioning 缓存命中；
    - 不同 seed 产物不同（sha256 互异）。
    """
    base, _proc = engine
    timings, hashes = [], []
    for seed in (1101, 1102, 1103):
        resp = _post(f"{base}/v1/execute",
                     {"prompt": PROMPT, "width": W, "height": H, "seed": seed})
        assert resp.get("status") == "completed", resp
        art = resp["artifact"]
        timings.append(art["timing"])
        hashes.append(art["sha256"])
        print(f"[seed={seed}] load={art['timing']['load_s']} "
              f"encode={art['timing']['te_encode_s']} "
              f"sample={art['timing']['sample_decode_s']} "
              f"cache={'命中' if art['timing']['conditioning_cache'] else '未命中'}")

    assert timings[0]["load_s"] == timings[1]["load_s"] == timings[2]["load_s"]
    assert timings[1]["te_encode_s"] == 0.0 and timings[2]["te_encode_s"] == 0.0
    assert timings[1]["conditioning_cache"] and timings[2]["conditioning_cache"]
    assert len(set(hashes)) == 3                        # 换 seed 换产物


def test_full_params_and_validation(engine):
    """全参数：横画布可跑；非法画布（非 32 倍数）、空 prompt → MEDIA_VALIDATION。"""
    base, _proc = engine
    landscape = _post(f"{base}/v1/execute",
                      {"prompt": PROMPT, "width": H, "height": W, "seed": 7})
    assert landscape.get("status") == "completed", landscape
    assert landscape["artifact"]["canvas"] == f"{H}x{W}"

    bad_canvas = _post(f"{base}/v1/execute",
                       {"prompt": PROMPT, "width": 500, "height": H})
    assert bad_canvas["error"]["code"] == "MEDIA_VALIDATION"
    too_small = _post(f"{base}/v1/execute",
                      {"prompt": PROMPT, "width": 128, "height": 128})
    assert too_small["error"]["code"] == "MEDIA_VALIDATION"
    no_prompt = _post(f"{base}/v1/execute", {"width": W, "height": H})
    assert no_prompt["error"]["code"] == "MEDIA_VALIDATION"


def test_runtime_status_reflects_keep_loaded(engine):
    base, _proc = engine
    status = _get(f"{base}/v1/runtime/status")
    assert status["mode"] == "simulate" and status["service"] == "image"
    assert status["keep_model_loaded"] is True
    assert status["model_state"] in ("ready", "busy")
    assert status["loaded_models"] == ["h3_image_stack"]
    assert status["vendor"]["imported"] is False        # simulate 不 import vendor/torch
    # 同 prompt 再跑一次：conditioning 缓存继续命中（跨请求常驻）
    # 独立 prompt：module 级 engine 跨测试存活，前面的测试已焐热 PROMPT 的缓存
    uniq = PROMPT + " [status-check]"
    r1 = _post(f"{base}/v1/execute", {"prompt": uniq, "width": W, "height": H})
    r2 = _post(f"{base}/v1/execute", {"prompt": uniq, "width": W, "height": H})
    assert r1["artifact"]["timing"]["conditioning_cache"] is False
    assert r2["artifact"]["timing"]["conditioning_cache"] is True
