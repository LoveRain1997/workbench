# -*- coding: utf-8 -*-
"""分镜段 → H3 镜头计划（storyboard.json 派生层）。

H3 生成端点原先只认 legacy shots-plan.json（旧分镜规划格式，现行管线不产出）；
本模块从现行 storyboard.json 派生段级 shot dict（对齐 h3video.generate_shot 契约）：

  shotId    = segment id（E01-01，与 h3_prompt 提交单元 / h3-prompt.json 键一致）
  frameFile = 段内第一个有 frameFile 的 cut（链式模式可缺省——上段锚点占 frame-0 槽）
  seconds   = 段内 cuts seconds 求和（超 maxShotSeconds 生成前拦截，不等到合成）
  参考图    = 段 characters（outline 角色 id）→ cast.json 该角色 image.file；
              sceneId → art.json 场景 image.file——只收现存文件（h3video 内部再跳过缺失项）

legacy 兼容：项目里存在 shots-plan.json 时优先用它（旧项目行为不变）。
"""

import json
import logging
import re
from pathlib import Path

log = logging.getLogger("workbench.h3plan")


def _read(p: Path):
    return json.loads(p.read_text(encoding="utf-8"))


def _board(root: Path) -> dict:
    p = root / "storyboard.json"
    if not p.is_file():
        raise FileNotFoundError("storyboard.json")
    return _read(p)


def _name_by_id(root: Path) -> dict[str, str]:
    """outline 角色 id → 姓名（cast.json 按姓名存图）。"""
    op = root / "outline.json"
    if not op.is_file():
        return {}
    try:
        return {c.get("id"): c.get("name") for c in _read(op).get("characters", [])
                if c.get("id")}
    except Exception:  # noqa: BLE001
        return {}


def _img_files(root: Path, kind: str, keys: list[str], *, by_name: bool) -> dict[str, str]:
    """契约 JSON（cast/art）里 keys 对应资产 → 现存 image.file 相对路径映射。"""
    fp = root / ("cast.json" if kind == "character" else "art.json")
    if not fp.is_file():
        return {}
    try:
        doc = _read(fp)
    except Exception:  # noqa: BLE001
        return {}
    arr = doc.get("characters" if kind == "character" else "scenes", [])
    want = set(keys)
    out = {}
    for a in arr:
        key = (a.get("name") if by_name else a.get("id"))
        f = ((a.get("image") or {}).get("file") or "")
        if key in want and f and (root / f).is_file():
            out[key] = f
    return out


def _seg_scene_id(root: Path, seg: dict) -> str | None:
    """段 → 美术场景 id（art.json scenes[].id 命名空间）。

    宫格化契约（2026-11-30）：storyboard 段只写 sceneIndex（场次序），不写 sceneId——
    sceneId 由读取侧按剧本场序回填：script.episodes[ep].scenes[sceneIndex-1].sceneId
    是唯一权威映射（script sceneId 合法重复，但场次序唯一）。ep 从段 id（E01-xx）解析。

    **sceneIndex 是 1 起的场次序**（2026-11-30 实证：skill 官方示例渡口 seg0 内容=栈桥
    雾景=S02=ep1.scenes[0]，其 sceneIndex=1；替罪羊导入包 ep1 只有 1 场而段 sceneIndex=1
    ——0 基映射越界返回 None、1 基恰好命中）。此前按 0 基实现属错位 bug（饭点全部
    场景参考错一位），本修复同时纠正本地流水线与导入包两条来源。"""
    sid = seg.get("sceneId")
    if sid:
        return str(sid)
    idx = seg.get("sceneIndex")
    if idx is None:
        return None
    try:
        idx = int(idx)
    except (TypeError, ValueError):
        return None
    m = re.match(r"E(\d+)-", str(seg.get("id") or ""))
    ep = int(m.group(1)) if m else 1
    sp = root / "script.json"
    if not sp.is_file():
        return None
    try:
        eps = _read(sp).get("episodes") or []
        scenes = (eps[ep - 1].get("scenes") if 0 < ep <= len(eps) else []) or []
        pos = idx - 1                                   # 1 起场次序 → 0 基列表位
        sid = (scenes[pos] or {}).get("sceneId") if 0 <= pos < len(scenes) else None
        return str(sid) if sid else None
    except Exception:  # noqa: BLE001 —— 剧本缺失/损坏不阻断，只是无场景参考
        return None


def seg_refs(root: Path, seg: dict) -> tuple[list[str], list[str]]:
    """段 → (人物参考图相对路径[], 场景参考图相对路径[])——只收现存文件（兼容旧调用）。"""
    chars, scenes = seg_ref_plan(root, seg)
    return chars, scenes


def _seg_normalized(seg: dict) -> dict:
    """读取侧兜底回填（与批次①组装侧同逻辑）：旧项目分镜段缺段级 sceneId/characters 时，
    从 cut 级字段派生（sceneId 由调用方按剧本场序回填此处不处理；characters = cuts 并集保序）。
    不改写原 seg——返回浅拷贝供参考计划消费。"""
    if seg.get("characters") and seg.get("sceneId") is not None:
        return seg
    seg2 = dict(seg)
    if not seg2.get("characters"):
        merged = []
        for c in (seg.get("cuts") or []):
            for ch in (c.get("characters") or []):
                ch = str(ch)
                if ch not in merged:
                    merged.append(ch)
        if merged:
            seg2["characters"] = merged
    return seg2


def seg_ref_plan(root: Path, seg: dict) -> tuple[list[str], list[str], list[str], list[str]]:
    """段 → (场景名[], 人物名[], 场景图路径[], 人物图路径[])——**声明与注入同源**。

    Rev.3.0 Full-reference 定稿（官方口径）：**Picture 1 = 场景锚点，Picture 2 = 人物锚点**，
    多人物续排主角在前。注入张量顺序与此函数输出顺序严格一致：
    Picture 1..k = 场景设定图，Picture k+1.. = 人物设定图（主角在前）。
    generate_shot / 参考声明行 / subject_definitions 三处全部消费本函数输出。
    读取侧兜底：段级 characters 缺失时从 cuts 并集回填（旧项目 demo 分镜友好）。
    """
    seg = _seg_normalized(seg)
    chars = [c for c in (seg.get("characters") or []) if isinstance(c, str)]
    name_map = _name_by_id(root)
    char_display = [name_map.get(c, c) for c in chars]
    char_files_map = _img_files(root, "character", char_display, by_name=True)
    char_names = [n for n in char_display if n in char_files_map]
    char_files = [char_files_map[n] for n in char_names]
    sid = _seg_scene_id(root, seg)          # 宫格化契约：段只有 sceneIndex，读取侧按剧本场序回填 sceneId
    scene_files_map = _img_files(root, "scene", [sid] if sid else [], by_name=False)
    scene_names = [f"scene {sid}" for sid in ([sid] if sid else []) if sid in scene_files_map]
    scene_files = [scene_files_map[sid] for sid in ([sid] if sid else []) if sid in scene_files_map]
    return scene_names, char_names, scene_files, char_files


def seg_subject_slots(root: Path, seg: dict, *, speakers: list[str] | None = None,
                      name_by_id: dict | None = None) -> dict:
    """Rev.3.1 统一映射表（Subject / Picture 双序列的单一权威源）。

    roster = 分镜声明人物 ∪ 实际出场说话人（都解析到显示名）；每个槽位记录
    subject（人物序列，恒连续）/ picture（现存文件注入位次，无图 = None）/ file /
    has_image / speaks / resolved（cast 卡可查）。
    消费方：参考声明行 / subject_definitions / retention_analysis / detailed_description
    的说话人映射 / 张量注入 / program_gate 重建——五处全部由本表驱动，不再各自编号。
    """
    seg = _seg_normalized(seg)              # roster 与 seg_ref_plan 同源（cuts 并集回填，段级 characters 缺失不再丢人物）
    sn, cn, sf, cf = seg_ref_plan(root, seg)
    nm = name_by_id if name_by_id is not None else _name_by_id(root)
    roster: list[dict] = []
    seen_keys: set[str] = set()
    for cid in [c for c in (seg.get("characters") or []) if isinstance(c, str)]:
        display = nm.get(cid, cid)
        if display in seen_keys or cid in seen_keys:
            continue
        roster.append({"key": cid, "name": display, "speaks": display in (speakers or []) or cid in (speakers or [])})
        seen_keys.update({cid, display})
    for sp in (speakers or []):
        display = nm.get(sp, sp)
        if sp in seen_keys or display in seen_keys:
            continue
        roster.append({"key": sp, "name": display, "speaks": True, "undeclared": True})  # 分镜漏声明的出场说话人
        seen_keys.update({sp, display})
    base = 1 if sf else 0                       # 有场景图 → 人物从 Picture 2 起；无 → 人物从 Picture 1 起
    slots = [{"subject": 1, "kind": "scene", "name": sn[0] if sn else (seg.get("sceneId") or "the scene"),
              "picture": 1 if sf else None, "file": sf[0] if sf else None}]
    pic_i = 0
    for i, r in enumerate(roster):
        has_img = r["name"] in cn
        slots.append({"subject": i + 2, "kind": "char", "key": r["key"], "name": r["name"],
                      "picture": (base + pic_i + 1) if has_img else None,
                      "file": cf[pic_i] if has_img else None,
                      "has_image": has_img, "speaks": r["speaks"],
                      "undeclared": r.get("undeclared", False)})
        pic_i += 1 if has_img else 0
    return {"slots": slots, "ref2v": bool(sf or cf), "roster": roster}




def seg_to_shot(root: Path, seg: dict, ep_no: int, max_seconds: float) -> dict:
    """段 → generate_shot 的 shot dict（含 seconds 求和与上限检查标记）。

    Rev.3.0 最终定稿（用户拍板）：**只有两个模式——直接生成 / 续接上段**。
    MOSS 首帧不再作为 H3 锚定（frameFile 锚定链退役）：
    - shot.frameFile = None（generate_shot 走纯 T2V + 人物/场景参考）
    - keyframeFile = 已生成首图回显（仅展示，历史文件保留不删）
    链式续接由 chain 参数 + prev_video_path 处理（上段尾 22 帧）。
    """
    cuts = [c for c in (seg.get("cuts") or []) if isinstance(c, dict)]
    seconds = sum(float(c.get("seconds") or 0) for c in cuts)
    # 切级边界透传（2026-11-29 切级生成规划）：per-cut 路由依据——
    # hard_cut 切可独立生成；continuous_take 切需尾帧链（复用 fl2v）
    cut_bounds = [str(c.get("boundary") or "hard_cut") for c in cuts]
    # 2026-11-29 修复：解包曾错位（seg_ref_plan 返回 scene_names, char_names,
    # scene_files, char_files——charRefs 装了场景图、sceneRefs 装了人物图），
    # 导致视频参考注入顺序与提示词 Picture 声明（图1=场景，图2+=人物）不符
    scene_names, char_names, scene_files, char_files = seg_ref_plan(root, seg)
    # 风格参考（ref_roles.attribute_transfer）：注入在人物之后（Picture 末尾，与声明行同源）
    try:
        from pipeline import ref_roles as _rr
        style_refs = [r["file"] for r in _rr.extra_refs(root).get("style", [])]
        extract_refs = [r["name"] for r in _rr.extra_refs(root).get("extract", [])]
    except Exception:  # noqa: BLE001 —— 声明缺失/损坏不阻断生成
        style_refs, extract_refs = [], []
    return {
        "shotId": str(seg.get("id") or f"E{ep_no:02d}-?"),
        "ep": ep_no,
        "sceneId": seg.get("sceneId"),
        "seconds": round(seconds, 2),         # 2026-11-30 关键帧退役：frameFile/keyframeFile 已删
        "overLimit": bool(max_seconds and seconds > max_seconds + 0.5),
        "cuts": len(cuts),
        "cutBoundaries": cut_bounds,          # 切级边界序列（per-cut 生成路由，2026-11-29）
        "cutSeconds": [round(float(c.get("seconds") or 0), 2) for c in cuts],  # 段内刻度用
        "charRefs": char_files,               # Picture k+1..（人物锚点图，与声明行同源）
        "sceneRefs": scene_files,             # Picture 1..k（场景锚点图在前）
        "styleRefs": style_refs,              # attribute_transfer（只转风格不转内容）
        "extractRefs": extract_refs,          # extraction_only 文件名（仅文字约束，不注入）
        # 2026-12-01 宫格参考开关：分镜宫格图按段 gridUse 决定是否入视频参考
        # （Rev.3.2 分镜图=构图锚点，注入殿后——场景→人物→风格→宫格；声明行同源）
        "gridUse": bool(seg.get("gridUse")),
        "gridRef": (str(seg.get("gridImage"))
                    if bool(seg.get("gridUse")) and seg.get("gridImage")
                    and (root / str(seg.get("gridImage"))).is_file() else None),
        "sceneNames": scene_names,            # Picture 1..k（场景锚点在前）
        "charNames": char_names,              # Picture k+1..（人物锚点，主角在前）
        "visualGuidance": {"mode": "direct"},
        "continuity": seg.get("continuity") or {},   # 续接决策透传（Continuity-Aware 2026-11-29）
        "video": f"videos/{seg.get('id')}.mp4" if seg.get("id") else None,
        "videoExists": bool(seg.get("id") and (root / "videos" / f"{seg.get('id')}.mp4").is_file()),
    }


def _legacy_shots(root: Path) -> list[dict] | None:
    """legacy shots-plan.json（存在则优先——旧项目行为不变）。"""
    p = root / "shots-plan.json"
    if p.is_file():
        try:
            return _read(p).get("shots", [])
        except Exception:  # noqa: BLE001
            log.warning("shots-plan.json 解析失败，回落 storyboard.json")
    return None


def build_plan(root: Path) -> dict:
    """全量镜头计划（生成台列表用）：每段 shotId/seconds/首帧/参考图/视频产物状态。"""
    try:
        cfg = _read(root / "project.json")
    except Exception:  # noqa: BLE001
        cfg = {}
    max_s = float(cfg.get("maxShotSeconds") or 15)
    try:
        from pipeline import h3prompt
        have_prompt = {str(r.get("shotId")) for r in h3prompt.load_prompt_doc(root).get("shots", [])
                       if isinstance(r, dict) and str(r.get("prompt") or "").strip()}
    except Exception:  # noqa: BLE001
        have_prompt = set()

    legacy = _legacy_shots(root)
    if legacy is not None:
        shots = [{"shotId": s.get("shotId"), "ep": s.get("ep"), "frameFile": s.get("frameFile"),
                  "seconds": float(s.get("seconds") or 0),
                  "overLimit": bool(s.get("seconds") and s["seconds"] > max_s + 0.5),
                  "cuts": 1, "charRefs": [], "sceneRefs": [],
                  "video": f"videos/{s.get('shotId')}.mp4",
                  "videoExists": (root / "videos" / f"{s.get('shotId')}.mp4").is_file()}
                 for s in legacy if s.get("shotId")]
        return {"source": "shots-plan.json", "maxShotSeconds": max_s, "shots": shots}

    shots = []
    for ep in _board(root).get("episodes", []):
        try:
            ep_no = int(ep.get("ep"))
        except (TypeError, ValueError):
            continue
        for seg in ep.get("segments", []):
            if not isinstance(seg, dict) or not seg.get("cuts"):
                continue
            s = seg_to_shot(root, seg, ep_no, max_s)
            s["promptReady"] = s["shotId"] in have_prompt
            shots.append(s)
    return {"source": "storyboard.json", "maxShotSeconds": max_s, "shots": shots}


# ---- 切级产物清单（cuts.json sidecar，2026-11-29 切级生成）----

def cuts_manifest_path(root: Path, shot_id: str) -> Path:
    return root / "videos" / f"{shot_id}.cuts.json"


def load_cuts_manifest(root: Path, shot_id: str) -> dict | None:
    p = cuts_manifest_path(root, shot_id)
    if not p.is_file():
        return None
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except Exception:                                       # noqa: BLE001
        return None


def save_cuts_manifest(root: Path, shot_id: str, manifest: dict) -> None:
    (root / "videos").mkdir(parents=True, exist_ok=True)
    cuts_manifest_path(root, shot_id).write_text(
        json.dumps(manifest, ensure_ascii=False, indent=1), encoding="utf-8")


def cut_product(root: Path, shot_id: str, cut_idx: int) -> Path:
    """切产物路径（1-based）：videos/E01-01-c01.mp4。"""
    return root / "videos" / f"{shot_id}-c{int(cut_idx):02d}.mp4"


def find_shot(root: Path, shot_id: str) -> dict:
    """按 shotId 取单个 shot dict（段级；legacy 项目走 shots-plan）。"""
    legacy = _legacy_shots(root)
    if legacy is not None:
        s = next((x for x in legacy if x.get("shotId") == shot_id), None)
        if s is None:
            raise KeyError(shot_id)
        return s
    try:
        cfg = _read(root / "project.json")
    except Exception:  # noqa: BLE001
        cfg = {}
    max_s = float(cfg.get("maxShotSeconds") or 15)
    for ep in _board(root).get("episodes", []):
        try:
            ep_no = int(ep.get("ep"))
        except (TypeError, ValueError):
            continue
        for seg in ep.get("segments", []):
            if isinstance(seg, dict) and str(seg.get("id")) == shot_id:
                return seg_to_shot(root, seg, ep_no, max_s)
    raise KeyError(shot_id)


def prev_shot_id(root: Path, shot_id: str) -> str | None:
    """同集内前一段 id（链式锚点）；首段返回 None。"""
    legacy = _legacy_shots(root)
    if legacy is not None:
        ids = [x.get("shotId") for x in legacy]
        i = ids.index(shot_id) if shot_id in ids else -1
        return ids[i - 1] if i > 0 else None
    for ep in _board(root).get("episodes", []):
        ids = [str(s.get("id")) for s in ep.get("segments", [])
               if isinstance(s, dict) and s.get("id")]
        if shot_id in ids:
            return ids[ids.index(shot_id) - 1] if ids.index(shot_id) > 0 else None
    return None
