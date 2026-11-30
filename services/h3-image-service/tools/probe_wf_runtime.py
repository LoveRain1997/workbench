# -*- coding: utf-8 -*-
"""vendor node 层自举探针（无 GPU、不加载模型——只验证 import 与绑定定位）。

用法：
    "MOSS runtime python" tools/probe_wf_runtime.py <models_root>
"""

import sys
from pathlib import Path

SERVICE_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SERVICE_ROOT))

from engine.wf_runtime import Executor, WorkflowRuntime  # noqa: E402

models_root = Path(sys.argv[1]) if len(sys.argv) > 1 else None
rt = WorkflowRuntime(models_root=models_root,
                     artifacts_dir=SERVICE_ROOT / "data" / "artifacts")
ex = Executor(rt)
by_class: dict[str, str] = {}
for nid, node in ex.nodes.items():
    by_class.setdefault(node["class_type"], nid)
need = ("PrimitiveStringMultiline", "MiniMaxH3ImageConditioning", "RandomNoise",
        "UNETLoader", "CLIPLoader", "VAELoader", "SaveImage", "ManualSigmas",
        "KSamplerSelect")
missing = [c for c in need if c not in by_class]
print("python:", sys.version.split()[0])
print("classes_registered:", len(rt.classes))
print("bootstrap_s:", rt.bootstrap_s)
print("plan_nodes:", len(ex.nodes))
print("bindings_missing:", missing)
print("bindings:", {c: by_class[c] for c in need if c in by_class})
sys.exit(1 if missing else 0)
