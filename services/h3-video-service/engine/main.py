# -*- coding: utf-8 -*-
"""H3 Video Engine 子进程（实施文档 §6.2 / §8.2）· video 服务特化层。

共享骨架（EngineState 骨架 / execute 模板 / HTTP 四端点）在 ``h3_shared.kernel``——
单一代码源，本文件只保留 video 服务特化分支：
- vendor：冻结工作流图执行（WorkflowVideoEngine，H3 官方长视频图
  17n+5 帧公式 / 双段采样 / FL2VA+Ref2VA 分支；模型文件名由 plan JSON
  顶层 ``model_files`` 声明——唯一权威源，声明式）
- simulate：未实现（机制测试用 fixture 模式；真实链 vendor，P3）

协议：启动后向 stdout 打一行 ``ENGINE_READY http://127.0.0.1:<port>``，
Controller 读到即视为进程就绪（§8.2）。
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
import time
import uuid
from http.server import ThreadingHTTPServer
from pathlib import Path

SERVICE_ROOT = Path(__file__).resolve().parents[1]   # main.py 在 engine/ 下：parents[1] = 服务根
SERVICES_ROOT = SERVICE_ROOT.parent                  # h3_shared/ 所在（workbench/services/）
_started = time.time()


def setup_vendor_path(vendor_root: Path) -> None:
    """vendor/ 插到 sys.path 最前（comfy 解析到 vendor 副本），服务根与 services 根随后——
    ``import engine.*`` 与 ``import h3_shared.*`` 都需要（P2 实测：裸跑
    ``python engine/main.py`` 时 sys.path[0] 是 engine/ 自己，根不在上面）。"""
    vendor_dir = vendor_root / "vendor"
    if not vendor_dir.is_dir():
        raise SystemExit(f"vendor 目录不存在：{vendor_dir}（先跑 tools/vendor_copy.py）")
    sys.path.insert(0, str(vendor_dir))
    if str(SERVICES_ROOT) not in sys.path:
        sys.path.insert(1, str(SERVICES_ROOT))
    if str(SERVICE_ROOT) not in sys.path:
        sys.path.insert(2, str(SERVICE_ROOT))


setup_vendor_path(SERVICE_ROOT)                      # 引擎自举（vendor 路径 + 共享内核可达）
from h3_shared.kernel import EngineKernel, build_handler  # noqa: E402


class EngineState(EngineKernel):
    """video 服务状态：共享内核 + video 特化分支。"""

    def _provider(self, request: dict | None = None):
        """惰性构造推理提供者。torch/comfy 只在 vendor 模式被 import。

        多工作流切换（2026-11-29）：request["plan"] 可选，指 engine/ 下的
        plan 文件名（如 graph_plan_turbo.json）——与 --plan 默认值不同的
        plan 请求会卸载当前引擎（两套配方模型栈不同，显存互斥）并构造新
        引擎；同 plan 请求复用缓存实例（模型常驻）。"""
        plan_name = str((request or {}).get("plan") or self.plan or "graph_plan.json")
        # 安全：只允许 engine/ 下的裸 .json 文件名（禁路径穿越）
        if "/" in plan_name or "\\" in plan_name or ".." in plan_name \
                or not plan_name.endswith(".json"):
            raise self._err("MEDIA_VALIDATION", f"plan 名非法：{plan_name!r}")
        if plan_name != getattr(self, "_active_plan", None):
            # plan 切换：旧引擎整栈卸载（显存互斥），provider 引用同步更新
            old = self.provider
            if old is not None:
                unload = getattr(old, "unload", None)
                if callable(unload):
                    try:
                        old.unload()
                    except Exception:                    # noqa: BLE001
                        pass
                self.provider = None
        if self.provider is not None:
            return self.provider
        if self.mode == "simulate":
            raise self._err("MEDIA_NOT_IMPLEMENTED",
                            "视频模拟链未实现——服务机制测试用 fixture 模式；"
                            "真实链见 vendor 模式（P3）")
        if self.models_root is None:
            raise self._err("MEDIA_MODEL_NOT_FOUND",
                            "未配置 MEDIA_MODELS_ROOT / --models-root（模型资产根目录）")
        # vendor 模式走**冻结工作流图执行**（pyrunner 方法）：模型文件名由
        # graph_plan.json 顶层 model_files 段声明（唯一权威源，声明式）。
        plan_path = SERVICE_ROOT / "engine" / plan_name
        if not plan_path.is_file():
            known = sorted(p.name for p in (SERVICE_ROOT / "engine").glob("*.json"))
            raise self._err("MEDIA_VALIDATION",
                            f"未知 plan：{plan_name}（可用：{', '.join(known)}）")
        files = (json.loads(plan_path.read_text(encoding="utf-8"))
                 .get("model_files") or {})
        if not files.get("diffusion"):
            raise self._err("MEDIA_VALIDATION",
                            f"{plan_name} 缺 model_files 声明（diffusion/text_encoder/vae/audio_vae）")
        self.model_state = "loading"
        from engine.inference import WorkflowVideoEngine

        _extra = [Path(x) for x in os.environ.get("MEDIA_MODELS_EXTRA_ROOTS", "").split(os.pathsep)
                  if x.strip()]
        self.provider = WorkflowVideoEngine(
            models_root=self.models_root, files=files,
            extra_roots=_extra or None,
            artifacts_dir=SERVICE_ROOT / "data" / "artifacts",
            keep_loaded=self.keep_loaded,
            plan_path=plan_path,
            input_dir=Path(self.input_root) if self.input_root else None)
        self._active_plan = plan_name
        return self.provider

    def _parse_request(self, request: dict) -> dict:
        kw = super()._parse_request(request)
        kw["duration_s"] = float(request.get("duration_s") or 2.0)
        if request.get("aspect_ratio"):
            kw["aspect_ratio"] = str(request["aspect_ratio"])
        if request.get("megapixels") is not None:
            kw["megapixels"] = float(request["megapixels"])
        if request.get("refs"):
            kw["refs"] = [str(x) for x in request["refs"]]
        if request.get("first_frame"):
            kw["first_frame"] = str(request["first_frame"])   # 续接（fl2v 分支路由）
        if request.get("workflow"):
            kw["workflow"] = str(request["workflow"])   # 工作流档案（custom/builtin）
        return kw

    def _finalize(self, result: dict, request: dict) -> dict:
        data = result.pop("data")
        suffix = result.pop("suffix", ".mp4")
        artifact_dir = SERVICE_ROOT / "data" / "artifacts"
        artifact_dir.mkdir(parents=True, exist_ok=True)
        artifact_id = f"art-{uuid.uuid4().hex[:12]}"
        path = artifact_dir / f"{artifact_id}{suffix}"
        path.write_bytes(data)
        return {"id": artifact_id, "file": str(path), "size": len(data),
                "sha256": "sha256:" + hashlib.sha256(data).hexdigest(),
                "canvas": f"{request.get('width') or 512}x{request.get('height') or 512}",
                "duration_s": result["duration_s"],
                "timing": result["timing"],
                "fixture": False,
                "simulated": result.get("simulated", False)}


def main() -> None:
    parser = argparse.ArgumentParser(description="H3 Video Engine 子进程")
    parser.add_argument("--port", type=int, required=True)
    parser.add_argument("--mode", default="simulate", choices=("vendor", "simulate", "fixture"))
    parser.add_argument("--service", default="video", choices=("video",))
    parser.add_argument("--vendor-root", default=str(SERVICE_ROOT))
    parser.add_argument("--models-root",
                        default=None, help="模型资产根（默认读 MEDIA_MODELS_ROOT）")
    parser.add_argument("--plan", default="graph_plan.json", help="冻结图计划（engine/ 下）")
    parser.add_argument("--input-root", default=None,
                        help="ComfyUI input 目录（参考图/音频/视频源；默认读 MEDIA_INPUT_ROOT）")
    args = parser.parse_args()

    setup_vendor_path(Path(args.vendor_root))
    models_root = args.models_root or os.environ.get("MEDIA_MODELS_ROOT")
    input_root = args.input_root or os.environ.get("MEDIA_INPUT_ROOT")
    state = EngineState(mode=args.mode, vendor_root=Path(args.vendor_root),
                        service=args.service,
                        models_root=Path(models_root) if models_root else None,
                        service_root=SERVICE_ROOT,
                        keep_loaded=os.environ.get("MEDIA_KEEP_MODEL_LOADED", "1") != "0",
                        plan=args.plan, input_root=input_root)

    server = ThreadingHTTPServer(("127.0.0.1", args.port), build_handler(state))
    # Controller 就靠这一行发现 Engine（§8.2：捕获 stdout）
    print(f"ENGINE_READY http://127.0.0.1:{args.port}", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
