# -*- coding: utf-8 -*-
"""H3 双服务剥离 · P2b：MOSS 图像家族 plan 清洗器。

MOSS 全能王成品（comfy-workflow-exe 程序，graph_plan.json）的图像链已被
真实使用验证，但含**插件节点**（easy textIndexSwitch / easy cleanGpuUsed /
ImpactInt / GoohaiRatioAndResolution / LoRA / 本地 LLM 分支）——H3 引擎的
vendor 只有官方节点层，装不下。

本工具把成品 plan 清洗为**纯官方节点图**（服务化的 MOSS 图像 t2i）：
- 保留：CLIPLoader(type=moss_image) → CLIPTextEncode×2（正/负）；
  UNETLoader → SkipLayerGuidanceDiTSimple → KSampler ← EmptyFlux2LatentImage；
  VAELoader(flux2-vae) → VAEDecode → SaveImage；
- 剔除：LoRA×2（干净底模起步，服务端后续按需加）、懒开关 LLM 分支、
  尺寸计算（服务直接注入 width/height）、GPU 清理节点（引擎统一显存纪律）；
- 产出 ``bindings`` 声明式绑定表（node/field/class 三元组）——引擎按表
  注入参数并逐项校验 class_type，plan 与引擎解耦。

用法：
    python tools/make_moss_image_plan.py \
        --from-plan "D:/ComfyExe/MOSS全能王_优化文生图/graph_plan.json" \
        --out services/h3-image-service/engine/graph_plan_moss.json
"""

from __future__ import annotations

import argparse
import json
import sys

# 保留的节点 id（MOSS 成品编号，稳定）；class_type 全部官方
KEEP = {
    "30": "CLIPLoader", "29": "CLIPTextEncode", "36": "CLIPTextEncode",
    "86": "UNETLoader", "38": "SkipLayerGuidanceDiTSimple",
    "35": "EmptyFlux2LatentImage", "31": "KSampler", "32": "VAELoader",
    "37": "VAEDecode", "9": "SaveImage",
}
# 服务绑定面（bindings 表：引擎注入参数的唯一入口）
BINDINGS = {
    "prompt": {"node": "29", "field": "text", "class": "CLIPTextEncode"},
    "negative": {"node": "36", "field": "text", "class": "CLIPTextEncode"},
    "width": {"node": "35", "field": "width", "class": "EmptyFlux2LatentImage"},
    "height": {"node": "35", "field": "height", "class": "EmptyFlux2LatentImage"},
    "seed": {"node": "31", "field": "seed", "class": "KSampler"},
    "steps": {"node": "31", "field": "steps", "class": "KSampler"},
    "cfg": {"node": "31", "field": "cfg", "class": "KSampler"},
    "sampler_name": {"node": "31", "field": "sampler_name", "class": "KSampler"},
    "unet_name": {"node": "86", "field": "unet_name", "class": "UNETLoader"},
    "clip_name": {"node": "30", "field": "clip_name", "class": "CLIPLoader"},
    "vae_name": {"node": "32", "field": "vae_name", "class": "VAELoader"},
    "save_prefix": {"node": "9", "field": "filename_prefix", "class": "SaveImage"},
}


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--from-plan", required=True, help="MOSS 成品 graph_plan.json")
    ap.add_argument("--out", required=True)
    args = ap.parse_args()

    src = json.loads(open(args.from_plan, encoding="utf-8").read())
    nodes = src["nodes"]
    missing = [nid for nid, cls in KEEP.items()
               if nid not in nodes or nodes[nid]["class_type"] != cls]
    if missing:
        print(f"✗ 成品 plan 与预期不符（缺/类型错：{missing}）——成品版本漂移？")
        return 1

    plan_nodes = {nid: nodes[nid] for nid in KEEP}
    # 断链清洗：源节点被剔除的链接改为服务注入值（引擎 bindings 接管）
    dropped = {str(i) for i in (41, 57, 58, 65, 76, 79, 80, 94, 66)}
    for nid, node in plan_nodes.items():
        for field, spec in list(node["inputs"].items()):
            if "l" in spec and str(spec["l"][0]) in dropped:
                node["inputs"][field] = {"v": ""}      # 引擎启动时 bindings 注入真值
    # SkipLayerGuidanceDiTSimple 的 model 直连 UNETLoader（原经 LoRA 90/41）
    plan_nodes["38"]["inputs"]["model"] = {"l": [86, 0]}
    # KSampler 的三输入保持链接（model←38 positive←29 negative←36 latent←35）
    plan_nodes["31"]["inputs"]["model"] = {"l": [38, 0]}
    plan_nodes["31"]["inputs"]["positive"] = {"l": [29, 0]}
    plan_nodes["31"]["inputs"]["negative"] = {"l": [36, 0]}
    plan_nodes["31"]["inputs"]["latent_image"] = {"l": [35, 0]}
    plan_nodes["37"]["inputs"] = {"samples": {"l": [31, 0]}, "vae": {"l": [32, 0]}}
    plan_nodes["9"]["inputs"] = {"images": {"l": [37, 0]},
                                 "filename_prefix": {"v": "moss_image_t2i"}}
    # 正/负提示初始值（负提示沿用成品默认）
    plan_nodes["29"]["inputs"]["text"] = {"v": ""}
    plan_nodes["36"]["inputs"]["text"] = {
        "v": "worst quality, bad anatomy, watermark, jpeg artifact"}

    out = {"version": 2, "workflow": "moss_image_t2i (cleaned from MOSS exe)",
           "nodes": plan_nodes, "lazy_switches": {}, "bindings": BINDINGS}
    with open(args.out, "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=1)
    print(f"清洗完成：{len(plan_nodes)} 节点（剔除 "
          f"{len(src['nodes']) - len(plan_nodes)} 插件/辅助），"
          f"bindings {len(BINDINGS)} 项 → {args.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
