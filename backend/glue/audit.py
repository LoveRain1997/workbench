# -*- coding: utf-8 -*-
"""聚合审计层（改造方案缺口比对产物）：

- stage_detail（§8.2）：阶段状态不只按文件存在推断——聚合 submissions 提交记录的
  执行状态 / 质量门 / 出生设定权威 / 确定性对账结果
- project_summary（§8.1）：项目真实聚合（阶段进度 / 资产待生成 / 待审 / 失败任务 / 最近产物）
- dependents（G2 下游引用清单）：资产 → 引用它的分镜段清单（变更传播可视化的数据源）
"""

from __future__ import annotations

import json
import logging
import time as _time
from pathlib import Path

log = logging.getLogger("workbench.glue.audit")


SUBMISSION_IDS = ("outline", "cast", "art", "script_scenes", "storyboard", "h3_prompt")
# 提交 id → 前端阶段键（pipeline-status 兼容旧布尔键）
SUB_TO_STAGE = {"outline": "outline", "cast": "characters", "art": "art",
                "script_scenes": "script", "storyboard": "storyboard",
                "h3_prompt": "h3_prompt"}


def _read(p: Path):
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None


def _submission_records(root: Path, sub_id: str) -> list[dict]:
    """该提交的全部单元记录（projects/<pid>/submissions/<sub_id>__*.json / <sub_id>.json）。"""
    d = root / "submissions"
    if not d.is_dir():
        return []
    out = []
    for p in sorted(d.glob("*.json")):
        if p.stem == sub_id or p.stem.startswith(f"{sub_id}__"):
            rec = _read(p)
            if isinstance(rec, dict):
                out.append(rec)
    return out


def stage_detail(root: Path) -> dict:
    """每阶段聚合（布尔 exists 兼容旧前端 + detail 富状态）。

    status 聚合规则：产物缺失=pending；记录里有 error=error；gate_fail=gate_fail；
    确定性对账挂=authority_fail；否则 done（机器门过≠导演满意——导演态另见 review_state）。
    """
    out = {}
    for sub_id in SUBMISSION_IDS:
        stage = SUB_TO_STAGE[sub_id]
        out_file = {"outline": "outline.json", "cast": "cast.json", "art": "art.json",
                    "script_scenes": "script.json", "storyboard": "storyboard.json",
                    "h3_prompt": "h3-prompt.json"}[sub_id]
        exists = (root / out_file).is_file()
        recs = _submission_records(root, sub_id)
        detail = {"submission": sub_id, "units": len(recs),
                  "errors": 0, "gate_fail": 0, "authority": None,
                  "deterministic_passed": None, "last_error": None, "last_ts": None}
        for r in recs:
            st = r.get("status")
            if st == "error":
                detail["errors"] += 1
                detail["last_error"] = str(r.get("last_error") or "")[:200]
            elif st == "gate_fail":
                detail["gate_fail"] += 1
            dc = r.get("deterministic_check")
            if isinstance(dc, dict):
                detail["deterministic_passed"] = bool(dc.get("passed"))
                detail["authority"] = dc.get("authority") or detail["authority"]
            ts = r.get("updated_at") or r.get("ts")
            if ts and (not detail["last_ts"] or ts > detail["last_ts"]):
                detail["last_ts"] = ts
        if sub_id == "h3_prompt":
            # B 方案（2026-11-28）：H3 提示词阶段态 = 按镜进度（程序拼装 / LLM 精修 / 已编辑）。
            # 程序拼装版随分镜提交自动生成（seg.h3Prompt → assemble 收集），LLM 精修 =
            # h3_prompt 提交单元记录 done；已编辑 = h3-prompt.json 行 edited 标记。
            board = _read(root / "storyboard.json") or {}
            total = sum(1 for ep in board.get("episodes", [])
                        for s in ep.get("segments", [])
                        if isinstance(s, dict) and s.get("cuts"))
            doc = _read(root / "h3-prompt.json") or {}
            shots = [r for r in (doc.get("shots") or []) if isinstance(r, dict)]
            with_prompt = [r for r in shots if str(r.get("prompt") or "").strip()]
            detail["shots"] = {"total": total,
                               "with_prompt": len(with_prompt),
                               "refined": sum(1 for r in recs if r.get("status") == "done"),
                               "edited": sum(1 for r in shots if r.get("edited"))}
            status = "done" if with_prompt else "pending"
        elif not exists:
            status = "pending"
        elif detail["errors"]:
            status = "error"
        elif detail["gate_fail"]:
            status = "gate_fail"
        else:
            status = "done"
        detail["status"] = status
        out[stage] = {"exists": exists, "detail": detail}
    return out


def arrange_context(root: Path, ep: int | None = None) -> dict:
    """分镜导演台一次性页面上下文（Rev.3.0 重设计数据源，§二目标布局）。

    一次返回：出生设定 / 五段工作流进度（剧本→资产→分镜→视频→成片）/
    集列表（每集 首帧x/y·段数·秒数·成片数）/ 场次树（场次→视频段→切镜三层级，
    段含 首帧/成片/提示词/导演三态）/ 成片存在性——前端不再拼多端点。
    """
    cfg = _read(root / "project.json") or {}
    board = _read(root / "storyboard.json") or {}
    art = _read(root / "art.json") or {}
    st = stage_detail(root)
    try:
        from pipeline import h3prompt
        have_prompt = {str(r.get("shotId")) for r in h3prompt.load_prompt_doc(root).get("shots", [])
                       if isinstance(r, dict) and str(r.get("prompt") or "").strip()}
    except Exception:  # noqa: BLE001
        have_prompt = set()
    scene_names = {s.get("id"): s.get("name") for s in art.get("scenes", []) if s.get("id")}
    max_s = float(cfg.get("maxShotSeconds") or 15)

    episodes, scenes_out = [], []
    for e in board.get("episodes", []):
        try:
            ep_no = int(e.get("ep"))
        except (TypeError, ValueError):
            continue
        segs = [s for s in e.get("segments", []) if isinstance(s, dict) and s.get("cuts")]
        if ep is not None and ep_no != ep:
            episodes.append({"ep": ep_no,
                             "grids": f"{sum(1 for s in segs if s.get('gridImage'))}/{len(segs)}",
                             "segments": len(segs),
                             "seconds": round(sum(float(c.get('seconds') or 0) for s in segs for c in s.get('cuts', [])), 1),
                             "videos": sum(1 for s in segs if (root / "videos" / f"{s.get('id')}.mp4").is_file())})
            continue
        segs_out = []
        scene_groups = {}
        for seg in segs:
            sid = str(seg.get("id") or "")
            cuts = seg.get("cuts", [])
            key = str(seg.get("sceneId") or "?")
            seg_row = {"shotId": sid, "sceneId": key, "seconds": round(sum(float(c.get("seconds") or 0) for c in cuts), 1),
                       "gridImage": seg.get("gridImage"), "video": f"videos/{sid}.mp4",
                       "videoExists": (root / "videos" / f"{sid}.mp4").is_file(),
                       "promptReady": sid in have_prompt,
                       # 批次②-A 兜底：下发程序拼装版提示词（h3-prompt.json 缺失时前端有内容可显示/编辑）
                       "h3PromptAssembled": str(seg.get("h3Prompt") or ""),
                       "cuts": [{"index": i, "seconds": float(c.get("seconds") or 0),
                                 "size": c.get("size"), "camera": c.get("camera"),
                                 "frame": c.get("frame")} for i, c in enumerate(cuts)]}
            segs_out.append(seg_row)
            scene_groups.setdefault(key, []).append(seg_row)
        for key, rows in scene_groups.items():
            scenes_out.append({"sceneId": key, "name": scene_names.get(key, key),
                               "segments": len(rows), "seconds": round(sum(r["seconds"] for r in rows), 1),
                               "rows": rows})
        episodes.append({"ep": ep_no,
                         "grids": f"{sum(1 for s in segs_out if s.get('gridImage'))}/{len(segs_out)}",
                         "segments": len(segs_out),
                         "seconds": round(sum(r["seconds"] for r in segs_out), 1),
                         "videos": sum(1 for s in segs_out if s.get("videoExists")),
                         "scenes": scenes_out if ep is not None else []})

    # 五段工作流进度（§7 工作流程提示：剧本/资产/分镜/视频/成片）——导演三态已移除，资产态只看质量门
    def _stage(s): return (st.get(s) or {}).get("detail", {}).get("status", "pending")
    all_segs = [s for e in board.get("episodes", []) for s in e.get("segments", []) if isinstance(s, dict) and s.get("cuts")]
    videos_done = sum(1 for s in all_segs if (root / "videos" / f"{s.get('id')}.mp4").is_file())
    final_file = root / "ep01-final.mp4"
    video_state = "未生成" if not videos_done else ("已完成" if videos_done == len(all_segs) else f"生成中 {videos_done}/{len(all_segs)}")
    progress = {
        "script": "已确认" if _stage("script") == "done" else _stage("script"),
        "assets": "已确认" if _stage("art") == "done" else _stage("art"),
        "storyboard": "编辑中" if all_segs else _stage("storyboard"),
        "video": video_state,
        "final": "已合成" if final_file.is_file() else "未合成",
    }
    return {"project": {"aspect": cfg.get("aspect"), "tier": cfg.get("tier"),
                        "minutesPerEpisode": cfg.get("minutesPerEpisode"),
                        "maxShotSeconds": max_s, "episodes_total": cfg.get("episodes")},
            "progress": progress,
            "final": {"exists": final_file.is_file(), "file": "ep01-final.mp4"},
            "episodes": episodes, "scenes": scenes_out}


def project_summary(root: Path) -> dict:
    """项目聚合（项目总览卡真实数据源，§8.1）。"""
    st = stage_detail(root)
    # P0-02 修复（UI/UX 审查报告 2026-11-29）：进度分子只数五阶段流水线——
    # h3_prompt 是提示词加工阶段（依附分镜），不计入「x/5 阶段」（否则 6 个
    # 提交全 done 时显示 6/5）。分母同样从枚举派生，不再硬编码。
    five_stages = ("outline", "characters", "art", "script", "storyboard")
    stages_done = sum(1 for k in five_stages if st[k]["detail"]["status"] == "done")

    def _count_assets(doc_file: str, arr_key: str, img_key: str = "image") -> dict:
        doc = _read(root / doc_file) or {}
        arr = doc.get(arr_key, [])
        total = len(arr)
        pending = sum(1 for a in arr if not ((a.get(img_key) or {}).get("file")))
        return {"total": total, "pending": pending}

    characters = _count_assets("cast.json", "characters")
    art = _read(root / "art.json") or {}
    scenes = {"total": len(art.get("scenes", [])),
              "pending": sum(1 for s in art.get("scenes", []) if not ((s.get("image") or {}).get("file")))}
    board = _read(root / "storyboard.json") or {}
    cuts = [c for ep in board.get("episodes", []) for s in ep.get("segments", []) for c in s.get("cuts", [])]
    segs = [s for ep in board.get("episodes", []) for s in ep.get("segments", []) if isinstance(s, dict)]
    segs_all = [s for s in segs if s.get("cuts")]
    grids = {"total": len(segs_all), "pending": sum(1 for s in segs_all if not s.get("gridImage")),
             "videos_done": sum(1 for s in segs_all
                                if (root / "videos" / f"{s.get('id')}.mp4").is_file())}
    # P1-05（审查报告）：封面候选 = 第一段关键帧 > 角色图 > 场景图——真实产物封面替代渐变占位
    cover = None
    for s in segs:
        hit = s.get("gridImage")
        if hit:
            cover = str(hit).replace("\\", "/")   # 历史契约可能落 Windows 反斜杠——统一正斜杠供前端拼 URL
            break
    if not cover:
        for ch in (_read(root / "cast.json") or {}).get("characters", []):
            f = (ch.get("image") or {}).get("file")
            if f:
                cover = str(f).replace("\\", "/")
                break
    if not cover:
        for sc in (_read(root / "art.json") or {}).get("scenes", []):
            f = (sc.get("image") or {}).get("file")
            if f:
                cover = str(f).replace("\\", "/")
                break
    # 最近编辑 = 关键产物 mtime 最大值（book/五契约/project.json）
    import os as _os
    _mt = 0.0
    for f in ("book.txt", "project.json", "outline.json", "cast.json",
              "art.json", "script.json", "storyboard.json"):
        p = root / f
        if p.is_file():
            _mt = max(_mt, p.stat().st_mtime)
    updated_at = _time.strftime("%Y-%m-%d %H:%M", _time.localtime(_mt)) if _mt else None
    return {"stages": {k: v["detail"]["status"] for k, v in st.items()},
            "stages_done": f"{stages_done}/{len(five_stages)}",
            "assets": {"characters": characters, "scenes": scenes, "grids": grids},
            "episodes": len(board.get("episodes", [])),
            "aspect": (_read(root / "project.json") or {}).get("aspect"),
            "cover": cover, "updated_at": updated_at}


def dependents(root: Path, kind: str, aid: str) -> list[dict]:
    """资产 → 引用它的分镜段（G2 变更传播数据源）。

    语义修正（2026-11-29 用户定案）：平时只显示「被 N 个镜头引用」；
    只有真正生成了成片之后又修改了资产图（图比成片新），才标 review（已过期）。
    未出图 / 未生成 → 一律 info（中性提示），不再有红色 rerun 洪水。

    - review（已过期）：该镜已有成片 + 资产图修改时间晚于成片 → 成片用了旧图
    - info（仅提示）：其余一切（没生成过 / 资产未出图 / 图比成片旧）

    - character：资料库资产 id = 显示名；分镜 cut.characters 存 outline id（C01）→
      outline 提供 id↔名双向映射，双向命中都算（段级缺 characters 时由 cuts 并集派生，
      与 h3plan._seg_normalized 同源）
    - scene：宫格化契约段只有 sceneIndex（1 起场次序）→ 用 h3plan._seg_scene_id
      按剧本场序回填 sceneId 再比对（段级显式 sceneId 的旧契约直接比对）
    - prop：cut.props 存 outline 道具 id（P01，2026-11-30 实证已落契约）→ cut 级
      id↔名双向匹配
    """
    if kind == "grid":
        return []
    board = _read(root / "storyboard.json") or {}
    outline = _read(root / "outline.json")
    oc = (outline or {}).get("characters", [])
    name_by_id = {c.get("id"): c.get("name") for c in oc}
    id_by_name = {v: k for k, v in name_by_id.items() if v}
    prop_name_by_id = {p.get("id"): p.get("name") for p in (outline or {}).get("props", [])
                       if isinstance(p, dict)}
    prop_id_by_name = {v: k for k, v in prop_name_by_id.items() if v}
    # cut 值可能是 outline id 也可能是显示名（demo/真实产物并存）——双向目标集
    if kind == "character":
        targets = {aid, name_by_id.get(aid) or aid, id_by_name.get(aid) or aid}
    elif kind == "prop":
        targets = {aid, prop_name_by_id.get(aid) or aid, prop_id_by_name.get(aid) or aid}
    else:
        targets = {aid}
    # 资产图路径与修改时间（过期判定基准：图比成片新才算过期）
    src_docs = {"character": "cast.json", "scene": "art.json", "prop": "art.json"}
    asset_mtime = None
    if kind in src_docs:
        doc = _read(root / src_docs[kind]) or {}
        pool = doc.get("characters" if kind == "character" else ("scenes" if kind == "scene" else "props"), [])
        hit = next((a for a in pool
                    if (a.get("name") if kind == "character" else a.get("id")) in targets), None)
        af = str(((hit or {}).get("image") or {}).get("file") or "").strip()
        if af:
            fp = root / af
            if fp.is_file():
                asset_mtime = fp.stat().st_mtime
    if kind == "scene":
        from pipeline.h3plan import _seg_scene_id   # 惰性导入（与上方 h3prompt 同例）
    out = []
    for ep in board.get("episodes", []):
        for seg in ep.get("segments", []):
            if not isinstance(seg, dict):
                continue
            via = None
            seg_chars = [str(c) for c in (seg.get("characters") or [])]
            cut_chars = [str(x) for c in (seg.get("cuts") or []) for x in (c.get("characters") or [])]
            cut_props = [str(x) for c in (seg.get("cuts") or []) for x in (c.get("props") or [])]
            if kind == "character":
                if any(x in targets for x in seg_chars):
                    via = "segment.characters"
                elif any(x in targets for x in cut_chars):
                    via = "cut.characters"
            elif kind == "scene":
                sid = _seg_scene_id(root, seg)       # sceneIndex（1 起）→ sceneId 回填
                if sid and sid in targets:
                    via = "segment.sceneIndex"
                elif str(seg.get("sceneId") or "") in targets:
                    via = "segment.sceneId"
            elif kind == "prop":
                if any(x in targets for x in cut_props):
                    via = "cut.props"
            if via:
                vpath = root / "videos" / f"{seg.get('id')}.mp4"
                has_video = vpath.is_file()
                # 2026-11-29 用户定案：没生成过就永远不算过期；只有「有成片且图比成片新」才提示
                stale = has_video and asset_mtime is not None and asset_mtime > vpath.stat().st_mtime
                severity = "review" if stale else "info"
                reason = "已产出成片用了旧版资产图——图改过，成片过期" if stale else "该镜尚未生产"
                out.append({"shotId": seg.get("id"), "ep": ep.get("ep"),
                            "video": has_video, "via": via,
                            "severity": severity, "reason": reason})
    order = {"review": 0, "info": 1}
    out.sort(key=lambda x: order.get(x["severity"], 3))
    return out
