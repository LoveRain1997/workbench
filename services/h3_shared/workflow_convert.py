# -*- coding: utf-8 -*-
"""ComfyUI 界面格式工作流 → API 格式（通用转换器，2026-12-01）。

设置页导入通道原本只收 Save (API Format) 导出的 JSON；用户手里常是**界面格式**
（含嵌套子图 + bypass 节点，如 pi-H3-DWD 系列）。本模块把界面格式自动展开成
API 图，导入后走既有 auto_wire/validate 流水线——用户拖进来就能用，不再需要
手动转换或手动标占位符。

语义（与 ComfyUI 前端导出行为对齐）：
- 子图实例递归展开：definitions.subgraphs 经 SubgraphInputNode(-10)/
  SubgraphOutputNode(-20) 伪节点桥接；实例 widget 槽位按 sg 输入类型
  （INT/FLOAT/STRING/COMBO/BOOLEAN）计数——已转连线的 widget 槽位仍占位；
- bypass(mode=4) 节点穿透：同类型已连线输入透传；无同类型连线 = 边死亡（下游
  可选输入省略）；bypass 节点本身不产出 API 节点；
- MarkdownNote/Note 剪除；输出节点反推可达集，孤儿节点剪除；
- widget 值按 widget 标记输入顺序消费（多出的 control_after_generate 等忽略）。
"""

from __future__ import annotations

import json
from typing import Any

SKIP_TYPES = ("MarkdownNote", "Note")
WIDGET_TYPES = ("INT", "FLOAT", "STRING", "COMBO", "BOOLEAN", "NUMBER")
OUTPUT_CLASSES = ("SaveVideo", "SaveImage", "VHS_VideoCombine", "SaveAUDIO",
                  "SaveWEBM", "SaveAnimatedWEBP", "SaveAnimatedPNG")


def is_ui_format(doc: Any) -> bool:
    """ComfyUI 界面格式侦测：{nodes:[…], links:[…]}（API 格式是 {nid:{…}} 字典）。"""
    return (isinstance(doc, dict) and isinstance(doc.get("nodes"), list)
            and "links" in doc)


class _Scope:
    __slots__ = ("prefix", "nodes", "links", "io_in", "io_out", "children")

    def __init__(self, prefix, nodes, links, io_in, io_out):
        self.prefix = prefix          # 顶层 ''，子图 '71_' 等
        self.nodes = nodes            # id -> raw node
        self.links = links            # lid -> (o, osl, t, tsl, typ)
        self.io_in = io_in            # None 或 [('const',v)|('edge',pscope,o,osl,typ)|(None,)]
        self.io_out = io_out          # None 或 {slot:(origin_id, origin_slot)}
        self.children = {}            # inst_nid -> _Scope


def _norm_links(raw):
    out = {}
    for l in raw:
        if isinstance(l, list):
            lid, o, osl, t, tsl, typ = l[:6]
        else:
            lid = l["id"]; o = l["origin_id"]; osl = l["origin_slot"]
            t = l["target_id"]; tsl = l["target_slot"]; typ = l.get("type")
        out[lid] = (o, osl, t, tsl, typ)
    return out


def _build_scope(parent: _Scope, inst_node: dict, prefix: str,
                 subgraphs: dict, warns: list) -> _Scope:
    sg = subgraphs[inst_node["type"]]
    links = _norm_links(sg.get("links", []))
    nodes = {n["id"]: n for n in sg.get("nodes", [])}
    sg_inputs = sg.get("inputs", [])
    inst_inputs = inst_node.get("inputs", [])
    inst_by_name = {i["name"]: i for i in inst_inputs}
    wv = inst_node.get("widgets_values") or []
    io_in, wi = [], 0
    for sg_in in sg_inputs:
        ii = inst_by_name.get(sg_in["name"])
        if ii is None:
            io_in.append((None,)); continue
        if ii.get("link") is not None:
            if str(sg_in.get("type")) in WIDGET_TYPES:
                wi += 1  # 已连线 widget 仍占槽位（值被连线覆盖）
            o, osl, _, _, typ = parent.links[ii["link"]]
            io_in.append(("edge", parent, o, osl, typ))
        elif str(sg_in.get("type")) in WIDGET_TYPES:
            io_in.append(("const", wv[wi] if wi < len(wv) else None))
            wi += 1
        else:
            io_in.append((None,))
    if wi != len(wv):
        warns.append(f"子图实例 {inst_node.get('id')} widget 值 {len(wv)} / 消费 {wi}（已按结构对齐）")
    io_out = {}
    for lid, (o, osl, t, tsl, typ) in links.items():
        if t == -20:
            io_out[tsl] = (o, osl)
    return _Scope(prefix, nodes, links, io_in, io_out)


def _resolve(scope: _Scope, nid, slot, typ=None, seen=(), subgraphs: dict | None = None):
    """输出 (nid,slot) 的值 → ('const',v) | ('ref', flat_id, flat_slot) | None。"""
    subgraphs = subgraphs or {}
    key = (id(scope), nid, slot)
    if key in seen:
        return None
    if nid == -10:
        if scope.io_in is None or slot >= len(scope.io_in):
            return None
        spec = scope.io_in[slot]
        if spec[0] == "const":
            return ("const", spec[1])
        if spec[0] == "edge":
            _, ps, o, osl, t = spec
            return _resolve(ps, o, osl, t, seen + (key,), subgraphs)
        return None
    node = scope.nodes.get(nid)
    if node is None:
        return None
    t = node.get("type")
    if t in subgraphs:  # 嵌套实例：取其子 scope 的 io_out
        child = scope.children.get(nid)
        if child is None:
            child = _build_scope(scope, node, scope.prefix + str(nid) + "_",
                                 subgraphs, _scope_warns)
            scope.children[nid] = child
        src = child.io_out.get(slot)
        if not src:
            return None
        return _resolve(child, src[0], src[1], typ, seen + (key,), subgraphs)
    if node.get("mode") == 4:  # bypass 穿透
        for inp in node.get("inputs", []):
            if (typ is None or inp.get("type") == typ) and inp.get("link") is not None:
                o, osl, _, _, _ = scope.links[inp["link"]]
                return _resolve(scope, o, osl, typ, seen + (key,), subgraphs)
        return None
    return ("ref", scope.prefix + str(nid), slot)


_scope_warns: list = []


def ui_to_api(doc: dict) -> tuple[dict, list[str]]:
    """界面格式 → API 图。返回 (api_graph, warnings)。"""
    global _scope_warns
    _scope_warns = warns = []
    subgraphs = {sg["id"]: sg for sg in
                 (doc.get("definitions") or {}).get("subgraphs", [])}

    top_nodes = {}
    for n in doc.get("nodes", []):
        n = dict(n)
        top_nodes[n["id"]] = n
    top = _Scope("", top_nodes, _norm_links(doc.get("links", [])), None, None)

    # 收集全部 scope（含嵌套）
    all_scopes = [top]
    stack = [top]
    while stack:
        s = stack.pop()
        for inid, inode in s.nodes.items():
            if inode.get("type") in subgraphs:
                if inid not in s.children:
                    s.children[inid] = _build_scope(s, inode, s.prefix + str(inid) + "_",
                                                    subgraphs, warns)
                stack.append(s.children[inid])
                if s.children[inid] not in all_scopes:
                    all_scopes.append(s.children[inid])

    api: dict = {}
    for s in all_scopes:
        for nid, node in s.nodes.items():
            if nid in (-10, -20) or node.get("type") in subgraphs \
                    or node.get("type") in SKIP_TYPES or node.get("mode") == 4:
                continue
            fid = s.prefix + str(nid)
            entry = {"class_type": node.get("type"), "inputs": {}}
            wv = node.get("widgets_values") or []
            wi = 0
            for i, inp in enumerate(node.get("inputs", [])):
                fname = inp.get("name")
                if inp.get("link") is not None:
                    o, osl, _, _, typ = s.links[inp["link"]]
                    r = _resolve(s, o, osl, typ, subgraphs=subgraphs)
                    if r is None:
                        warns.append(f"{fid}.{fname} 源头为空（bypass 死边），已省略")
                    elif r[0] == "ref":
                        entry["inputs"][fname] = [r[1], r[2]]
                    else:
                        entry["inputs"][fname] = r[1]
                elif inp.get("widget") is not None:
                    v = wv[wi] if wi < len(wv) else None
                    wi += 1
                    if v is not None:
                        entry["inputs"][fname] = v
            api[fid] = entry

    # 孤儿剪除：从输出节点反推可达集
    out_nodes = {k for k, v in api.items() if v["class_type"] in OUTPUT_CLASSES}
    reach, stack2 = set(), list(out_nodes)
    while stack2:
        k = stack2.pop()
        if k in reach:
            continue
        reach.add(k)
        for v in (api[k].get("inputs") or {}).values():
            if isinstance(v, list) and len(v) == 2 and isinstance(v[0], str):
                stack2.append(v[0])
    for k in sorted(set(api) - reach):
        api.pop(k)
    warns.extend(_scope_warns)
    # 去重（保序）：嵌套展开/bypass 诊断在同形节点上可能重复
    seen_w, uniq = set(), []
    for w in warns:
        if w not in seen_w:
            seen_w.add(w)
            uniq.append(w)
    return api, uniq
