# -*- coding: utf-8 -*-
"""导出 ComfyUI API Workflow JSON（Generation Runtime Rev.2 接线工具）。

用法（runtime python，需 GPU 环境依赖已装）::

    python scripts/export_generation_workflows.py --video-out backend/generation/workflows/api/video.reference_segment.v1.json

做两件事：
1. 调 ``pipeline.h3video.h3_workflow_api`` 导出 **t2v 基线形态**（无参考图，全可序列化）
   作为核对资产：``<out>.baseline.json``（不直接入 Profile，仅作结构对照）。
2. 构造 **r2v Server 原生形态**模板：参考图不再用进程内张量内联（direct hack），
   改为 ``LoadImage`` 节点 + ``ref_images: {ref_image_0: ["L1",0], ...}``——
   Runtime 执行时先 ``POST /upload/image`` 上传素材再提交工作流（清爽 Server 对接）。

通用性：路径全部参数传入，不写死项目名。
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

BACKEND = Path(__file__).resolve().parent.parent / "backend"
sys.path.insert(0, str(BACKEND))

# r2v Server 模板的参考图槽位骨架（LoadImage 引用，图片经 /upload/image 上传后按名引用）
R2V_REF_NODES = {
    "L1": {"class_type": "LoadImage", "inputs": {"image": "<upload:scene.png>", "upload": "image"}},
    "L2": {"class_type": "LoadImage", "inputs": {"image": "<upload:grid.png>", "upload": "image"}},
    "L3": {"class_type": "LoadImage", "inputs": {"image": "<upload:character_1.png>", "upload": "image"}},
    "L4": {"class_type": "LoadImage", "inputs": {"image": "<upload:character_2.png>", "upload": "image"}},
}


def export_video(out: Path) -> dict:
    from pipeline import h3video  # 需要 torch/cv2（runtime python）

    prompt = "export baseline: cinematic shot, consistent characters"
    wf = h3video.h3_workflow_api(prompt=prompt, ref_image_path=None, seconds=4)
    baseline = out.with_suffix(".baseline.json")
    baseline.parent.mkdir(parents=True, exist_ok=True)
    baseline.write_text(json.dumps(wf, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"[ok] t2v 基线（ref2v=false，可序列化）: {baseline}  nodes={sorted(wf, key=str)}")

    # --- 构造 r2v Server 原生形态：基线 + MiniMaxH3ReferenceToVideo + LoadImage 参考链 ---
    length = h3video.align_frame_count(max(5, int(round(4 * h3video.FPS))))

    r2v = json.loads(json.dumps(wf))  # 深拷贝基线
    # 移除 t2v 专属条件链（r2v 的 prompt/latent 走 2r 节点）
    for nid in ("3", "9", "10"):
        r2v.pop(nid, None)
    r2v.update(R2V_REF_NODES)
    r2v["2r"] = {
        "class_type": "MiniMaxH3ReferenceToVideo",
        "inputs": {
            "clip": ["2", 0], "vae": ["13v", 0], "audio_vae": ["14v", 0],
            "prompt": prompt, "width": 256, "height": 448,
            "length": length, "ref_image_size": "match",
            "ref_images": {"ref_image_0": ["L1", 0], "ref_image_1": ["L2", 0],
                           "ref_image_2": ["L3", 0], "ref_image_3": ["L4", 0]},
        },
    }
    # 采样链入口改到 2r（对照 h3video.py L269-275：latent 取 2r 槽位 1）
    if "15" in r2v:
        r2v["15"]["inputs"]["latent_image"] = ["2r", 1]
    if "14" in r2v:
        r2v["14"]["inputs"]["conditioning"] = ["2r", 0]
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(r2v, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"[ok] r2v Server 模板: {out}  nodes={sorted(r2v, key=str)}")
    print("[note] ref_images 为 LoadImage 引用占位；真实执行由 Runtime /upload/image 上传后映射。")
    print("[note] 该模板未经真机执行验证 → Profile 保持 pending_bindings，不标 ready。")
    return r2v


def main() -> None:
    ap = argparse.ArgumentParser(description="导出 ComfyUI API Workflow JSON")
    ap.add_argument("--video-out", default=str(BACKEND / "generation/workflows/api/"
                                                "video.reference_segment.v1.json"))
    args = ap.parse_args()
    export_video(Path(args.video_out))


if __name__ == "__main__":
    main()
