# -*- coding: utf-8 -*-
"""H3 Image Engine 子进程（实施文档 §6.2 / §8.2）· image 服务特化层。

共享骨架（EngineState 骨架 / execute 模板 / HTTP 四端点）在 ``h3_shared.kernel``——
单一代码源，本文件只保留 image 服务特化分支：
- simulate：``_SimulateProvider``（固定样张 png，零模型）
- vendor：冻结工作流图执行（WorkflowImageEngine，模型文件名由 plan JSON
  顶层 ``model_files`` 声明——唯一权威源，声明式）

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

# simulate 提供者复用推理模块的最小实现（零模型，诚实标注 simulated: true）
from engine.inference import _SimulateProvider  # noqa: E402


class EngineState(EngineKernel):
    """image 服务状态：共享内核 + image 特化分支。"""

    def __init__(self, **kw):
        super().__init__(**kw)
        self._profile_obj = None                # 目标模型档案（plan JSON profile 键声明）
        self._megapixels = None                 # ratio→尺寸目标面积（env MEDIA_IMAGE_MEGAPIXELS）
        self._last_compiled: dict | None = None  # 最近一次档案编译遥测（进 artifact）

    def _extra_import_modules(self) -> list[str]:
        # node 层（P2b 工作流执行依赖）
        return ["folder_paths", "nodes"]

    def _profile(self):
        """plan JSON 顶层 ``profile`` 键 → 档案实例（惰性，一次）。"""
        if self._profile_obj is None:
            from h3_shared.profile import default_megapixels, get_profile
            plan_data: dict = {}
            plan_path = SERVICE_ROOT / "engine" / self.plan
            if plan_path.is_file():
                plan_data = json.loads(plan_path.read_text(encoding="utf-8"))
            self._profile_obj = get_profile(plan_data.get("profile"))
            self._megapixels = default_megapixels()
        return self._profile_obj

    def _provider(self, request: dict | None = None):
        """惰性构造推理提供者。torch/comfy 只在 vendor 模式被 import。
        request 级 plan 切换仅视频服务支持——image 忽略该参数。"""
        if self.provider is not None:
            return self.provider
        if self.mode == "simulate":
            self.model_state = "loading"
            self.provider = _SimulateProvider()
            return self.provider
        if self.models_root is None:
            raise self._err("MEDIA_MODEL_NOT_FOUND",
                            "未配置 MEDIA_MODELS_ROOT / --models-root（模型资产根目录）")
        # vendor 模式走**冻结工作流图执行**：官方节点语义 + 指纹输出缓存 = 模型常驻。
        # plan = 模型家族（声明式）：模型文件名由各 graph_plan.json 顶层 model_files
        # 段声明（唯一权威源，改模型文件只改 JSON；新增 plan = 加一个 JSON）。
        plan_path = SERVICE_ROOT / "engine" / self.plan
        if not plan_path.is_file():
            raise self._err("MEDIA_VALIDATION", f"未知 plan：{self.plan}（文件不存在）")
        files = (json.loads(plan_path.read_text(encoding="utf-8"))
                 .get("model_files") or {})
        if not files.get("diffusion"):
            raise self._err("MEDIA_VALIDATION",
                            f"{self.plan} 缺 model_files 声明（diffusion/text_encoder/vae）")
        self.model_state = "loading"
        from engine.inference import WorkflowImageEngine

        _extra = [Path(x) for x in os.environ.get("MEDIA_MODELS_EXTRA_ROOTS", "").split(os.pathsep)
                  if x.strip()]
        self.provider = WorkflowImageEngine(
            models_root=self.models_root, files=files,
            extra_roots=_extra or None,
            artifacts_dir=SERVICE_ROOT / "data" / "artifacts",
            keep_loaded=self.keep_loaded, plan_path=plan_path,
            input_dir=Path(self.input_root) if self.input_root else None)
        return self.provider

    def _parse_request(self, request: dict) -> dict:
        """中性请求 → 档案编译（适配层唯一编译点，契约层永不含模型语法）。

        - refs=[{kind, name, file}] 有序：file 必须本机绝对路径且存在，缺失项
          **跳过并如实记录**（不静默回退文字描述）；>16 张截断（官方上限）。
        - ratio → 档案尺寸（H3：官方比例表 × megapixels）；遗留 width/height
          仅在无 ratio 时作 size_hint。
        - prompt 已含 ``<Picture`` → 原样（上游 h3_prompt 已编译）；否则档案按
          注入顺序追加参考声明块。
        """
        raw_w = request.get("width") or 0
        raw_h = request.get("height") or 0
        kw = super()._parse_request(request)        # prompt/seed（w/h 用档案解析覆盖）
        profile = self._profile()
        refs_files, refs_decl, skipped = [], [], 0
        for r in (request.get("refs") or [])[:16]:
            f = str((r or {}).get("file") or "").strip()
            p = Path(f) if f else None
            if p is not None and p.is_absolute() and p.is_file():
                refs_files.append(str(p))
                refs_decl.append({"kind": (r or {}).get("kind"),
                                  "name": (r or {}).get("name")})
            else:
                skipped += 1
        compiled = profile.compile(
            prompt=kw["prompt"], refs=refs_decl,
            ratio=request.get("ratio"),
            width=int(raw_w) if raw_w else 0, height=int(raw_h) if raw_h else 0,
            megapixels=(request.get("megapixels") or self._megapixels))
        kw["prompt"] = compiled["prompt"]
        kw["width"] = int(compiled["width"])
        kw["height"] = int(compiled["height"])
        kw["refs"] = refs_files
        # LoRA 请求级覆盖（可选）：缺省走 graph_plan model_files.lora 默认启用
        if "lora" in request:
            kw["lora"] = str(request.get("lora") or "").strip()
        if "lora_strength" in request:
            kw["lora_strength"] = float(request.get("lora_strength"))
        self._last_compiled = {**compiled,
                               "profile": profile.name,
                               "skipped_refs": skipped}
        return kw

    def _finalize(self, result: dict, request: dict) -> dict:
        png = result.pop("png")
        artifact_dir = SERVICE_ROOT / "data" / "artifacts"
        artifact_dir.mkdir(parents=True, exist_ok=True)
        artifact_id = f"art-{uuid.uuid4().hex[:12]}"
        path = artifact_dir / f"{artifact_id}.png"
        path.write_bytes(png)
        return {"id": artifact_id, "file": str(path), "size": len(png),
                "sha256": "sha256:" + hashlib.sha256(png).hexdigest(),
                "canvas": result["canvas"], "steps": result["steps"],
                "sampler": result["sampler"], "timing": result["timing"],
                "refs": result.get("refs", 0),
                "compiled": self._last_compiled,
                "fixture": False,
                "simulated": result.get("simulated", False)}


def main() -> None:
    parser = argparse.ArgumentParser(description="H3 Image Engine 子进程")
    parser.add_argument("--port", type=int, required=True)
    parser.add_argument("--mode", default="simulate", choices=("vendor", "simulate", "fixture"))
    parser.add_argument("--service", default="image", choices=("image",))
    parser.add_argument("--vendor-root", default=str(SERVICE_ROOT))
    parser.add_argument("--models-root",
                        default=None, help="模型资产根（默认读 MEDIA_MODELS_ROOT）")
    parser.add_argument("--input-root", default=None,
                        help="参考图落盘根（LoadImage 枚举区；默认 data/input）")
    parser.add_argument("--plan", default="graph_plan.json",
                        help="冻结图计划（engine/ 下）；不同 plan = 不同模型家族")
    args = parser.parse_args()

    setup_vendor_path(Path(args.vendor_root))
    models_root = args.models_root or os.environ.get("MEDIA_MODELS_ROOT")
    state = EngineState(mode=args.mode, vendor_root=Path(args.vendor_root),
                        service=args.service,
                        models_root=Path(models_root) if models_root else None,
                        service_root=SERVICE_ROOT,
                        keep_loaded=os.environ.get("MEDIA_KEEP_MODEL_LOADED", "1") != "0",
                        plan=args.plan,
                        input_root=args.input_root)

    server = ThreadingHTTPServer(("127.0.0.1", args.port), build_handler(state))
    # Controller 就靠这一行发现 Engine（§8.2：捕获 stdout）
    print(f"ENGINE_READY http://127.0.0.1:{args.port}", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
