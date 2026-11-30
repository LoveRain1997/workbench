# -*- coding: utf-8 -*-
"""工作流导出（2026-11-30「CF API 交互模式」）：冻结图 → ComfyUI API 格式 JSON。

用途一（手动）：设置页下载 <kind>.workflow.api.json → 拖进用户自己的 ComfyUI
（0.46.x 前端支持直接加载 API 格式）即可看到/微调/运行整条工作流；
用途二（自动）：生成引擎选 comfyapi 模式时，引擎把同一张编译图经
h3_shared.comfy_submit 提交到该 CF 的 /prompt（本模块仅服务导出与自检）。

诚实边界：导出图 = plan 当前值（模型/LoRA 设置已回写进 plan JSON）+ 空参考图槽
（ref 槽位运行时才接驳——plan 里本就无链接，剪枝后自动不含）；视频 plan 的
烘焙名 LoadImage/VHS 槽位保留原名，导入后需在 CF 里手动指定文件。
"""
from __future__ import annotations

import json
from pathlib import Path

WORKBENCH_ROOT = Path(__file__).resolve().parents[2]
SERVICE_ENGINE = {
    "image": WORKBENCH_ROOT / "services" / "h3-image-service" / "engine",
    "video": WORKBENCH_ROOT / "services" / "h3-video-service" / "engine",
}

# 需要的目标节点类（自检用）：image 全 CF 内置；video 的 VHS 需装 VideoHelperSuite
EXTERNAL_OPTIONAL = {"VHS_VideoCombine", "LoadAudio", "VHS_LoadVideo"}


def _plan_path(kind: str) -> Path:
    d = SERVICE_ENGINE[kind]
    if kind == "image":
        try:
            from config import model_settings as ms
            name = (ms.load().get("image") or {}).get("plan") or "graph_plan.json"
            p = d / name
            if p.is_file():
                return p
        except Exception:                                  # noqa: BLE001
            pass
    return d / "graph_plan.json"


def load_plan(kind: str) -> tuple[dict, Path]:
    p = _plan_path(kind)
    return json.loads(p.read_text(encoding="utf-8")), p


def export_workflow_api(kind: str) -> dict:
    """冻结 plan → ComfyUI API 格式图（含元信息）。"""
    import sys
    if str(WORKBENCH_ROOT / "services") not in sys.path:
        sys.path.insert(0, str(WORKBENCH_ROOT / "services"))
    from h3_shared.comfy_submit import nodes_to_api

    plan, path = load_plan(kind)
    nodes = plan.get("nodes") or {}
    # 输出节点：save_prefix 绑定优先（image=SaveImage 132 / video=VHS 89），回退 output_node
    b = plan.get("bindings") or {}
    out_nid = str((b.get("save_prefix") or {}).get("node") or "")
    if not out_nid:
        out_nid = next(nid for nid, n in nodes.items() if n.get("output_node")
                       and n.get("class_type") not in ("PreviewAny",))
    graph = nodes_to_api(nodes, out_nid)
    classes = sorted({v["class_type"] for v in graph.values()})
    return {
        "kind": kind,
        "workflow": plan.get("workflow") or path.name,
        "output_node": out_nid,
        "nodes": graph,
        "required_classes": classes,
        "optional_classes": sorted(c for c in classes if c in EXTERNAL_OPTIONAL),
        "model_files": plan.get("model_files") or {},
        "source_plan": str(path),
    }


def selfcheck_external(base_url: str, timeout: float = 30.0) -> dict:
    """对用户 ComfyUI 做 /object_info 逐类核对（两类工作流的节点 + 模型文件在位提示）。"""
    import urllib.error
    import urllib.request
    url = str(base_url or "").rstrip("/")
    if not url.startswith(("http://", "https://")):
        raise ValueError(f"ComfyUI 地址非法：{base_url!r}")
    try:
        with urllib.request.urlopen(url + "/object_info", timeout=timeout) as r:
            oi = json.loads(r.read().decode("utf-8", "replace"))
    except (urllib.error.URLError, TimeoutError) as e:
        raise ValueError(f"ComfyUI 不可达（{url}）：{e}") from e

    report = {"url": url, "reachable": True, "comfy_version":
              str((oi.get("system") or {}).get("comfyui_version") or "")}
    for kind in ("image", "video"):
        try:
            exp = export_workflow_api(kind)
        except Exception as e:                             # noqa: BLE001
            report[kind] = {"ok": False, "error": str(e)}
            continue
        missing = [c for c in exp["required_classes"] if c not in oi]
        # 模型文件在位核对（binding 的 loader 类选项里应出现 plan 当前值）
        model_notes = []
        oi_unet = (((oi.get("UNETLoader") or {}).get("input") or {})
                   .get("required") or {}).get("unet_name", [[]])[0]
        diff = exp["model_files"].get("diffusion")
        if diff and oi_unet and diff not in oi_unet:
            model_notes.append(f"diffusion 模型不在目标 CF：{diff}")
        report[kind] = {"ok": not missing, "missing_classes": missing,
                        "model_notes": model_notes,
                        "workflow": exp["workflow"], "nodes": len(exp["nodes"])}
    report["ok"] = all(report[k]["ok"] for k in ("image", "video")
                       if isinstance(report.get(k), dict))
    return report
