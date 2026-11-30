# -*- coding: utf-8 -*-
"""极速工作流展平 + 首尾帧改接全能参考（Ref2VA）。

输入：E:/comfycache/ComfyUI/ComfyUI/user/default/workflows/pi-H3-DWD-3060-2 (1).json
      （3 层子图嵌套：New Subgraph ⊃ pi-H3 Adapter / Frame Count）
输出：扁平 ComfyUI UI 格式工作流（make_graph_plan.py 可直接转换）：
- 递归展开子图：-10（子图输入）/ -20（子图输出）伪节点还原为真实源/消费方；
- 首尾帧链（LoadImage 21/22 → ImageScale 23/24 → MiniMaxH3ImageToVideo）
  替换为 MiniMaxH3ReferenceToVideo + 9 个 LoadImage 参考槽（ref_images.ref_image_0..8，
  对齐公司版公司配方）+ Text 提示词节点 + Float 时长节点（引擎绑定面）；
- 输出改 VHS_VideoCombine（DWD Decode 出图 + VAEDecodeAudio 音轨 → mp4，
  引擎产物扫描 {prefix}_*.mp4 的既定口径）；
- widgets 对齐规则：链路输入不吃 widget 槽位——被链住的 widget 值从
  widgets_values 中剔除（PiFlowScheduler steps/max_raw_t 已链接 → 只留
  min_raw_t/final_step_size_scale）。
"""
from __future__ import annotations

import json
from pathlib import Path

SRC = Path("E:/comfycache/ComfyUI/ComfyUI/user/default/workflows/pi-H3-DWD-3060-2 (1).json")
OUT = Path("D:/ComfyExe/workbench/tools/_turbo_flat_workflow.json")

wf = json.loads(SRC.read_text(encoding="utf-8"))
subs = {s["id"]: s for s in wf["definitions"]["subgraphs"]}
NEW_SUB = subs["60a64bd3-61b7-4f30-b79a-5b07fc659d4e"]
AD_SUB = subs["356a2ff0-98d5-4fa9-9bbd-452cccf6966f"]
FC_SUB = subs["a74d60af-3935-41b1-a4bc-a21f1fa87ceb"]

new_sub_nodes = {n["id"]: n for n in NEW_SUB["nodes"]}
ad_nodes = {n["id"]: n for n in AD_SUB["nodes"]}
fc_nodes = {n["id"]: n for n in FC_SUB["nodes"]}
inst69 = new_sub_nodes[69]
inst71 = [n for n in wf["nodes"] if n["id"] == 71][0]

# 实例 widget 值（按 widget 输入槽序）：steps, aspect_ratio, megapixels, seconds, prompt
ext_steps = 2
ext_seconds = 10.0
ext_prompt = inst71["widgets_values"][4]

links_out: list[list] = []          # [id, from, slot, to, slot, type]
_lid = 1000


def L(src, sslot, dst, dslot, ty):
    global _lid
    _lid += 1
    links_out.append([_lid, src, sslot, dst, dslot, ty])
    return _lid


nodes_out: list[dict] = []


def add_node(nid, ntype, widgets=None, inputs=None, mode=0, title=None):
    """inputs: [{name,type,link}]（link=新链 id 或 None）。"""
    n = {"id": nid, "type": ntype, "pos": [0, 0], "size": [0, 0],
         "flags": {}, "order": 0, "mode": mode,
         "inputs": inputs or [], "outputs": [], "properties": {}}
    if widgets is not None:
        n["widgets_values"] = widgets
    if title:
        n["title"] = title
    nodes_out.append(n)
    return n


def wlink(name, ty, link):
    return {"name": name, "type": ty, "link": link}


# ---- 模型栈（原 64/68/65/66/67 原样保留 widgets）----
lk_64_68 = L(64, 0, 68, 0, "MODEL")          # 68（bypass LoRA）→ 执行器透传沿 inputs 上溯到 64
for nid, ty, w, mode in (
    (64, "UNETLoader", new_sub_nodes[64]["widgets_values"], 0),
    (68, "LoraLoaderModelOnly", new_sub_nodes[68]["widgets_values"], 4),
    (65, "CLIPLoader", new_sub_nodes[65]["widgets_values"], 0),
    (66, "VAELoader", new_sub_nodes[66]["widgets_values"], 0),
    (67, "VAELoader", new_sub_nodes[67]["widgets_values"], 0),
):
    inp = [wlink("model", "MODEL", lk_64_68)] if nid == 68 else []
    add_node(nid, ty, widgets=w, mode=mode, inputs=inp)

lk_68_2 = L(68, 0, 2, 0, "MODEL")
lk_68_34 = L(68, 0, 34, 0, "MODEL")

# ---- pi-H3 Adapter 子图展开（36/37/38/2/34/35）----
# 外部 widget 输入：steps=2 → 36 保持自身 widget；adapter 名 → 2/34 保持自身 widget
add_node(36, "PrimitiveInt", widgets=[ext_steps, "fixed"],
         inputs=[wlink("value", "INT", None)])
a_36_37 = L(36, 0, 37, 0, "INT")
a_36_38 = L(36, 0, 38, 0, "INT")
a_36_8 = L(36, 0, 8, 1, "INT")          # adapter 输出0 INT steps → PiFlowScheduler.steps
add_node(37, "ComfyMathExpression", widgets=["a > 2"], inputs=[
    wlink("values.a", "INT", a_36_37), wlink("values.b", None, None),
    wlink("expression", "STRING", None)])
add_node(38, "ComfyMathExpression", widgets=["0.96 if a > 2 else 0.93"], inputs=[
    wlink("values.a", "INT", a_36_38), wlink("values.b", None, None),
    wlink("expression", "STRING", None)])
a_2_35 = L(2, 0, 35, 0, "MODEL")
a_34_35 = L(34, 0, 35, 1, "MODEL")
a_37_35 = L(37, 2, 35, 2, "BOOLEAN")
add_node(2, "Load LakonLab Adapter",
         widgets=ad_nodes[2]["widgets_values"], inputs=[
             wlink("model", "MODEL", lk_68_2),
             wlink("adapter_name", "COMBO", None),
             wlink("adapter_strength", "FLOAT", None)])
add_node(34, "Load LakonLab Adapter",
         widgets=ad_nodes[34]["widgets_values"], inputs=[
             wlink("model", "MODEL", lk_68_34),
             wlink("adapter_name", "COMBO", None),
             wlink("adapter_strength", "FLOAT", None)])
add_node(35, "ComfySwitchNode", widgets=[False], inputs=[
    wlink("on_false", "MODEL", a_2_35), wlink("on_true", "MODEL", a_34_35),
    wlink("switch", "BOOLEAN", a_37_35)])
a_35_19 = L(35, 0, 19, 0, "MODEL")       # adapter 输出2 MODEL → SigmaShift

# ---- SigmaShift / BlockSparse / PiFlowScheduler / 采样器 ----
add_node(19, "MiniMaxH3SigmaShift",
         widgets=new_sub_nodes[19]["widgets_values"],
         inputs=[wlink("model", "MODEL", a_35_19)])
b_19_20 = L(19, 0, 20, 0, "MODEL")
add_node(20, "BlockSparseAttention",
         widgets=new_sub_nodes[20]["widgets_values"],
         inputs=[wlink("model", "MODEL", b_19_20)])
# PiFlowScheduler：steps/max_raw_t 已链接 → widgets 只留未链的
# [min_raw_t, final_step_size_scale]（原值 0 / 0.6）
add_node(8, "pi-Flow Scheduler", widgets=[0, 0.6], inputs=[
    wlink("model", "MODEL", L(20, 0, 8, 0, "MODEL")),
    wlink("steps", "INT", a_36_8),
    wlink("min_raw_t", "FLOAT", None),
    wlink("max_raw_t", "FLOAT", L(38, 0, 8, 3, "FLOAT")),
    wlink("final_step_size_scale", "FLOAT", None)])

# ---- Ref2VA 主节点（替换首尾帧 ImageToVideo）----
add_node(65 + 0, "CLIPLoader") if False else None  # 65 已加
lk_clip = L(65, 0, 6, 0, "CLIP")
lk_vae = L(66, 0, 6, 1, "VAE")
lk_avae = L(67, 0, 6, 2, "VAE")

# 时长链：Float(绑定 duration_s) → PrimitiveFloat → 帧数公式 → length
add_node(85, "Float", widgets=[ext_seconds],
         inputs=[wlink("value", "FLOAT", None)])
f_85_31 = L(85, 0, 31, 0, "FLOAT")
add_node(31, "PrimitiveFloat", widgets=[5],
         inputs=[wlink("value", "FLOAT", f_85_31)])
f_31_32 = L(31, 0, 32, 0, "FLOAT")
add_node(32, "ComfyMathExpression",
         widgets=fc_nodes[32]["widgets_values"], inputs=[
             wlink("values.a", "FLOAT", f_31_32),
             wlink("values.b", None, None),
             wlink("expression", "STRING", None)])
lk_len = L(32, 1, 6, 7, "INT")

# 提示词 Text 节点（prompt 绑定）
add_node(94, "Text", widgets=[ext_prompt],
         inputs=[wlink("value", "STRING", None)])
lk_prompt = L(94, 0, 6, 4, "STRING")

# 分辨率（ResolutionSelector 自带 widget：aspect_ratio/megapixels/multiple）
add_node(62, "ResolutionSelector",
         widgets=new_sub_nodes[62]["widgets_values"], inputs=[])

# 9 个参考图 LoadImage 槽（引擎按 ref_image_N 槽位序对位注入 refs）
ref_ids = []
for i in range(9):
    nid = 201 + i
    add_node(nid, "LoadImage", widgets=[f"refslot-{i}.png"],
             inputs=[wlink("image", "COMBO", None)])
    ref_ids.append(nid)
    L(nid, 0, 6, 0, "IMAGE")            # 占位，稍后统一改 target slot 名

# 重建 node 6（MiniMaxH3ReferenceToVideo）inputs：ref 槽按公司版命名
ref_inputs = []
for i, nid in enumerate(ref_ids):
    links_out[-9 + i][4] = f"ref_images.ref_image_{i}"
    ref_inputs.append(wlink(f"ref_images.ref_image_{i}", "IMAGE",
                            links_out[-9 + i][0]))
add_node(6, "MiniMaxH3ReferenceToVideo",
         widgets={"ref_image_size": "match"}, inputs=[
             wlink("clip", "CLIP", lk_clip),
             wlink("vae", "VAE", lk_vae),
             wlink("audio_vae", "VAE", lk_avae),
             wlink("prompt", "STRING", lk_prompt),
             wlink("width", "INT", L(62, 0, 6, 5, "INT")),
             wlink("height", "INT", L(62, 1, 6, 6, "INT")),
             wlink("length", "INT", lk_len),
             *ref_inputs])

# ---- 采样与解码输出 ----
add_node(10, "RandomNoise", widgets=new_sub_nodes[10]["widgets_values"], inputs=[])
add_node(7, "KSamplerSelect", widgets=new_sub_nodes[7]["widgets_values"], inputs=[])
add_node(9, "BasicGuider", inputs=[
    wlink("model", "MODEL", L(20, 0, 9, 0, "MODEL")),
    # 本 vendor 版 BasicGuider 输入字段名是 conditioning（旧版前端叫 positive）
    wlink("conditioning", "CONDITIONING", L(6, 0, 9, 1, "CONDITIONING"))])
add_node(53, "SamplerCustomAdvanced", inputs=[
    wlink("noise", "NOISE", L(10, 0, 53, 0, "NOISE")),
    wlink("guider", "GUIDER", L(9, 0, 53, 1, "GUIDER")),
    wlink("sampler", "SAMPLER", L(7, 0, 53, 2, "SAMPLER")),
    wlink("sigmas", "SIGMAS", L(8, 0, 53, 3, "SIGMAS")),
    wlink("latent_image", "LATENT", L(6, 1, 53, 4, "LATENT"))])
add_node(54, "DWD Decode", inputs=[
    wlink("samples", "LATENT", L(53, 0, 54, 0, "LATENT"))])
add_node(55, "VAEDecodeAudio", inputs=[
    wlink("samples", "LATENT", L(53, 0, 55, 0, "LATENT")),
    wlink("vae", "VAE", L(67, 0, 55, 1, "VAE"))])
add_node(89, "VHS_VideoCombine", widgets=[24, 0, "极速采样", "video/h264-mp4", False, True],
         inputs=[
             wlink("images", "IMAGE", L(54, 0, 89, 0, "IMAGE")),
             wlink("audio", "AUDIO", L(55, 0, 89, 1, "AUDIO"))])

flat = {
    "id": "pi-h3-turbo-ref2va-flat",
    "revision": 1,
    "last_node_id": max(n["id"] for n in nodes_out),
    "last_link_id": _lid,
    "nodes": nodes_out,
    "links": links_out,
    "groups": [], "config": {}, "extra": {}, "extensions": [], "version": 0.4,
}
OUT.write_text(json.dumps(flat, ensure_ascii=False, indent=1), encoding="utf-8")
print(f"展平完成：{len(nodes_out)} 节点 / {len(links_out)} 链接 → {OUT}")
