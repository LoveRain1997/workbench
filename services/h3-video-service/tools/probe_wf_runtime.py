# -*- coding: utf-8 -*-
"""video vendor 自举探针（无 GPU、不加载模型——插件加载 + 绑定校验）。

用法：
    "MOSS runtime python" -I tools/probe_wf_runtime.py <models_root> [input_root]
"""

import sys
from pathlib import Path

SERVICE_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SERVICE_ROOT))

from engine.wf_runtime import Executor, WorkflowRuntime  # noqa: E402

models_root = Path(sys.argv[1]) if len(sys.argv) > 1 else None
input_root = Path(sys.argv[2]) if len(sys.argv) > 2 else None
rt = WorkflowRuntime(models_root=models_root,
                     artifacts_dir=SERVICE_ROOT / "data" / "artifacts",
                     input_dir=input_root)
ex = Executor(rt, SERVICE_ROOT / "engine" / "graph_plan.json")
bindings = ex.plan.get("bindings") or {}
bad = []
for name, b in bindings.items():
    node = ex.nodes.get(b["node"])
    if node is None or node["class_type"] != b["class"]:
        bad.append(name)
missing_classes = sorted({n["class_type"] for nid, n in ex.nodes.items()
                          if n["state"] != "bypass"
                          and n["class_type"] not in rt.classes})
print("classes_registered:", len(rt.classes))
print("bootstrap_s:", rt.bootstrap_s)
print("plan_nodes:", len(ex.nodes))
print("bindings_bad:", bad)
print("output_nodes:", [nid for nid, n in ex.nodes.items() if n.get("output_node")])
print("missing_classes:", missing_classes)
sys.exit(1 if (bad or missing_classes) else 0)
