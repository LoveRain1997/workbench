# -*- coding: utf-8 -*-
"""H3 双服务剥离 · P2b：冻结工作流图 → graph_plan.json（S1 机械对位）。

从 ComfyUI UI 格式工作流 JSON 产出执行计划：
- **widgets_values × INPUT_TYPES 机械对位**（反射官方节点类拿 widget 顺序，
  手写映射必然错位——这是 comfy-workflow-exe skill 的 S1 核心方法）；
- 链接输入 ``{field: {l: [src, slot]}}``（Reroute 塌缩到真实源）；
- widget 值 ``{field: {v: value}}``；节点状态 active/bypass；
- 节点类信息（class_type/function/outputs/output_node）供执行器需求驱动。

生成期借用 E: 真安装做反射（--comfyui）；运行期 plan 自足，引擎只认
vendor 快照——**生成器不进引擎运行时**。

用法：
    python tools/make_graph_plan.py \
        --workflow "E:/.../Minimax H3 Image精准Sigma文生图.json" \
        --comfyui "E:/comfycache/ComfyUI/ComfyUI" \
        --out services/h3-image-service/engine/graph_plan.json
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import importlib
import json
import os
import sys
import types
from unittest.mock import MagicMock

WIDGET_TYPES = {"INT", "FLOAT", "STRING", "BOOLEAN", "COMBO"}
SEED_CONTROLS = {"fixed", "increment", "decrement", "randomize"}
# 内置 socket 类型基集（动态集合以全部节点 RETURN_TYPES 并集为准——build_socket_types）
SOCKET_TYPES = {
    "MODEL", "CLIP", "CLIP_VISION", "CLIP_VISION_OUTPUT", "STYLE_MODEL", "VAE",
    "NOISE", "LATENT", "IMAGE", "AUDIO", "VIDEO", "MASK", "GUIDE",
    "CONDITIONING", "CONTROL_NET", "UPSCALE_MODEL", "EMBEDDING", "CAMERA",
    "WEAK_CONTROL", "SIGMAS", "ACC_VAE", "ACC_MODEL",
}


def build_socket_types(classes) -> set:
    """全量节点 RETURN_TYPES 并集 ∪ 基集——判定「裸 1-tuple 类型声明 vs 真 combo」。"""
    s = set(SOCKET_TYPES)
    for c in classes.values():
        for t in (getattr(c, "RETURN_TYPES", ()) or ()):
            if isinstance(t, str):
                s.add(t)
    return s


def class_info(cls, socket_types=None) -> list:
    """INPUT_TYPES() 反射 → [(field, type, cfg, section)]（保持声明顺序）。

    对位关键区分（2026-11-27 LoraLoaderModelOnly 错位修正）：
    - 带 config dict 的 tuple → widget（("FLOAT", {...}) / ("STRING", {...})）；
    - 裸 tuple 且首元素是 socket 类型 → 链路输入（如 ("MODEL",)）——**不消费
      widget 槽位**（否则 model 吃掉 wvals[0]，后续字段整体错位一格）；
    - 其余 list/tuple → 真 combo（含 VHS 空列表 fallback ([],)）；
    - 纯字符串 → socket 类型声明，非 widget。
    """
    socks = socket_types if socket_types is not None else SOCKET_TYPES
    it = cls.INPUT_TYPES()
    fields = []
    for sect in ("required", "optional"):
        for k, v in (it.get(sect) or {}).items():
            if isinstance(v, (list, tuple)):
                if len(v) > 1 and isinstance(v[1], dict):
                    # cfg 可能是 widget 配置（FLOAT/STRING 的 default/tooltip），
                    # 也可能只是 socket 注解（("IMAGE", {"tooltip":...})）——
                    # 类型名是 WIDGET_TYPES 才是 widget，是 socket 类型按链路
                    # （SaveImage.images 曾因此吃掉 filename_prefix 的槽位）
                    t0 = str(v[0])
                    if t0 in WIDGET_TYPES:
                        t = t0                                    # widget + cfg
                    elif t0 in socks:
                        t = t0                                    # socket + 注解 → 链路
                    else:
                        t = "COMBO"                               # 真 combo + cfg
                    cfg = v[1]
                else:
                    first = v[0] if isinstance(v[0], str) else None
                    if first is not None and first in socks and first not in WIDGET_TYPES:
                        t = first                                 # 裸 socket 声明 → 链路
                    else:
                        # 空 combo 也按 COMBO 对位（VHS 等动态 upload 列表在
                        # 无文件环境返回 ([],)——skip 会导致 widgets 整体错位）
                        t = "COMBO"
                    cfg = {}
            else:
                t, cfg = str(v), {}                             # 纯字符串 = socket，非 widget
            fields.append((k, t, cfg, sect))
    return fields


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--workflow", required=True)
    ap.add_argument("--comfyui", required=True,
                    help="ComfyUI 安装根（生成期反射 INPUT_TYPES 用）")
    ap.add_argument("--packs-dir", default=None,
                    help="vendor_plugins 目录（生成期加载 custom_nodes 反射用）")
    ap.add_argument("--packs", default="",
                    help="逗号分隔的插件包名（配合 --packs-dir）")
    ap.add_argument("--out", required=True, help="graph_plan.json 输出路径")
    args = ap.parse_args()

    sys.path.insert(0, args.comfyui)
    # comfy_extras 里部分模块 import server——PromptServer mock（同 pyrunner bootstrap）
    _srv = types.ModuleType("server")
    _P = MagicMock()
    _P.instance = MagicMock()
    _srv.PromptServer = _P
    _srv.web = MagicMock()          # kjnodes 等插件访问 server.web
    sys.modules["server"] = _srv

    import nodes as _core

    async def _init():
        await _core.init_extra_nodes(init_custom_nodes=False, init_api_nodes=False)
        # 0.46 的 init_builtin_extra_nodes 是硬编码清单，不含 V3 primitives
        # （nodes_primitive.py 的 comfy_entrypoint）——手动补注册（键=GET_SCHEMA().node_id）
        from comfy_extras import nodes_primitive

        ext = await nodes_primitive.comfy_entrypoint()
        for node_cls in await ext.get_node_list():
            schema = node_cls.GET_SCHEMA()
            _core.NODE_CLASS_MAPPINGS.setdefault(schema.node_id, node_cls)
        # 旧版 UI 键 → V3 类别名（工作流模板常用旧键 Float/Text）
        for old, new in (("Float", "PrimitiveFloat"), ("Text", "PrimitiveStringMultiline"),
                         ("String", "PrimitiveString"), ("Int", "PrimitiveInt"),
                         ("Boolean", "PrimitiveBoolean")):
            if old not in _core.NODE_CLASS_MAPPINGS and new in _core.NODE_CLASS_MAPPINGS:
                _core.NODE_CLASS_MAPPINGS[old] = _core.NODE_CLASS_MAPPINGS[new]

    devnull = open(os.devnull, "w", encoding="utf-8", errors="replace")  # noqa: SIM115
    with contextlib.redirect_stdout(devnull), contextlib.redirect_stderr(devnull):
        asyncio.run(_init())
    classes = dict(_core.NODE_CLASS_MAPPINGS)

    # 插件包（vendor_plugins 快照）——冻结图引用 custom_nodes 类时必需
    if args.packs_dir and args.packs:
        if args.packs_dir not in sys.path:
            sys.path.insert(0, args.packs_dir)
        for pack in [p.strip() for p in args.packs.split(",") if p.strip()]:
            try:
                with contextlib.redirect_stdout(devnull), \
                        contextlib.redirect_stderr(devnull):
                    m = importlib.import_module(pack)
                for k, v in getattr(m, "NODE_CLASS_MAPPINGS", {}).items():
                    classes.setdefault(k, v)
            except Exception as exc:                    # noqa: BLE001
                print(f"PACK_FAIL {pack}: {type(exc).__name__}: {exc}")

    # socket 类型全集（RETURN_TYPES 并集 ∪ 基集，含插件类）——class_info 区分链路输入与真 combo
    sock_types = build_socket_types(classes)

    wf = json.load(open(args.workflow, encoding="utf-8"))
    nodes = {n["id"]: n for n in wf["nodes"]}
    links = {lk[0]: list(lk[:6]) for lk in wf.get("links", [])}

    # kjnodes SetNode/GetNode 虚拟连线塌缩表：name → Set 输入的真实源。
    # SetNode: properties.previousName=<name>，inputs[0].link=真实源；
    # GetNode: title=Get_<name>，无 inputs（前端导出时才还原成直连）。
    set_map: dict[str, tuple] = {}
    for n in nodes.values():
        if n.get("type") == "SetNode":
            name = (n.get("properties") or {}).get("previousName") \
                or (n.get("title") or "").removeprefix("Set_")
            inp = next((i for i in (n.get("inputs") or [])
                        if i.get("link") is not None), None)
            if inp is not None and inp["link"] in links:
                lk = links[inp["link"]]
                set_map[name] = (lk[1], lk[2])

    def follow_source(node_id, slot):
        """Reroute 塌缩 + Set/Get 虚拟连线还原（链式亦处理）。"""
        n = nodes[node_id]
        while n.get("type") in ("Reroute", "GetNode"):
            if n.get("type") == "Reroute":
                inp = next((i for i in (n.get("inputs") or [])
                            if i.get("link") is not None), None)
                if inp is None:
                    return None, None
                lk = links[inp["link"]]
                node_id, slot = lk[1], lk[2]
            else:                                   # GetNode
                name = (n.get("title") or "").removeprefix("Get_")
                src = set_map.get(name)
                if src is None:
                    return None, None
                node_id, slot = src
            n = nodes[node_id]
        return node_id, slot

    plan_nodes, report = {}, {"dropped": [], "warnings": [], "missing": []}
    for nid in sorted(nodes):
        n = nodes[nid]
        t = n.get("type")
        has_out = any(lk[1] == nid for lk in links.values())
        if t == "Reroute" or (t not in classes and not has_out):
            report["dropped"].append(f"{nid} {t}")
            continue
        if t not in classes:
            report["missing"].append(f"{nid} {t}")
            continue
        cls = classes[t]
        fields = class_info(cls, sock_types)
        linked = {i["name"]: i["link"] for i in (n.get("inputs") or [])
                  if i.get("link") is not None}
        wvals_raw = n.get("widgets_values")
        inputs, control = {}, {}
        if isinstance(wvals_raw, dict):
            # 新前端 dict 形态：字段名 → 值 直接映射（位置对位不适用——
            # list(dict) 迭代出的是键名，值全错位）
            for k, ty, cfg, _sect in fields:
                if cfg.get("hidden"):
                    continue            # V3 hidden 子输入（DynamicCombo 等）框架注入，非 widget 值
                slot_consumer = (ty in WIDGET_TYPES
                                 and not (ty == "STRING" and cfg.get("lazy"))) \
                    or "UPLOAD" in ty
                if not slot_consumer or k not in wvals_raw:
                    continue
                if ty in WIDGET_TYPES and k not in linked:
                    inputs[k] = {"v": wvals_raw[k]}
                if "seed" in k:
                    ctrl = wvals_raw.get(f"{k}_control")
                    if ctrl in SEED_CONTROLS:
                        control[k] = ctrl
        else:
            wvals = list(wvals_raw or [])
            wi = 0
            for k, ty, cfg, _sect in fields:
                slot_consumer = (ty in WIDGET_TYPES
                                 and not (ty == "STRING" and cfg.get("lazy"))) \
                    or "UPLOAD" in ty
                # hidden 输入占用 widgets_values 槽位但不落值（否则 SaveVideo.codec
                # 收到字符串 "auto"，execute 里 codec["codec"] 崩）
                storable = ty in WIDGET_TYPES and k not in linked \
                    and not cfg.get("hidden")
                if not slot_consumer:
                    continue
                if wi >= len(wvals):
                    if storable:
                        report["warnings"].append(
                            f"{nid} {t}: no widget value for {k} (用默认)")
                    continue
                v = wvals[wi]
                wi += 1
                if storable:
                    inputs[k] = {"v": v}
                # seed 类 widget 后面跟着 control_after_generate 档位值
                if "seed" in k and wi < len(wvals) and isinstance(wvals[wi], str) \
                        and wvals[wi] in SEED_CONTROLS:
                    control[k] = wvals[wi]
                    wi += 1
            if wi < len(wvals):
                report["warnings"].append(
                    f"{nid} {t}: {len(wvals) - wi} unconsumed: {wvals[wi:]}")
        for name, lid in linked.items():
            lk = links[lid]
            src, sslot = follow_source(lk[1], lk[2])
            if src is None:
                report["warnings"].append(f"{nid}.{name}: 空链")
                continue
            inputs[name] = {"l": [src, sslot]}
        plan_nodes[str(nid)] = {
            "class_type": t, "pack": "core/extras",
            "state": "bypass" if n.get("mode") == 4 else "active",
            "outputs": len(getattr(cls, "RETURN_TYPES", ()) or ()),
            "output_node": bool(getattr(cls, "OUTPUT_NODE", False)),
            "function": getattr(cls, "FUNCTION", None),
            "inputs": inputs, "control": control,
        }

    # 声明式绑定表：引擎注入参数的唯一入口（node/field/class 三元组）。
    # H3 精准Sigma图每类唯一，按 class_type 定位即可。
    by_class: dict[str, str] = {}
    for nid, node in plan_nodes.items():
        by_class.setdefault(node["class_type"], nid)
    bind_classes = {
        "prompt": ("PrimitiveStringMultiline", "value"),
        "width": ("MiniMaxH3ImageConditioning", "width"),
        "height": ("MiniMaxH3ImageConditioning", "height"),
        "seed": ("RandomNoise", "noise_seed"),
        "unet_name": ("UNETLoader", "unet_name"),
        "clip_name": ("CLIPLoader", "clip_name"),
        "vae_name": ("VAELoader", "vae_name"),
        "save_prefix": ("SaveImage", "filename_prefix"),
    }
    bindings = {}
    for name, (cls, field) in bind_classes.items():
        if cls in by_class:
            bindings[name] = {"node": by_class[cls], "field": field,
                              "class": cls}

    plan = {"version": 2, "workflow": os.path.basename(args.workflow),
            "nodes": plan_nodes, "lazy_switches": {}, "bindings": bindings}
    os.makedirs(os.path.dirname(os.path.abspath(args.out)), exist_ok=True)
    with open(args.out, "w", encoding="utf-8") as f:
        json.dump(plan, f, ensure_ascii=False, indent=1)
    report["n_nodes"] = len(plan_nodes)
    report["out"] = args.out
    print(json.dumps(report, ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
