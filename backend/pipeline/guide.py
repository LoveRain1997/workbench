# -*- coding: utf-8 -*-
"""引导模式状态机（docs/GUIDED-MODE-DESIGN.md 评审修订版实现）。

七步主线：import → choose_method → content → assets → keyframes → videos → final
（keyframes 链路 2026-11-30 已退役——宫格图与视频链解耦，状态恒为 retired，
 P0/P1 均不展示；assets 是视频参考图来源，正常展示。）

设计要点（对应评审修订）：
- 状态八态：pending / ready / running / succeeded / skipped / partial / failed / blocked
  （skipped=用户主动跳过；partial=部分完成；blocked=前置未满足——不能只用 done 布尔）
- 状态聚合直调业务模块（audit / h3plan / imgqueue / settings），不经 HTTP 自调
- 用户选择持久化 projects/<pid>/guide.json（branch / skipped 记录），
  不混入只读的出生设定 project.json
- content.done 必须五阶段全部过门（audit.stage_detail 的 done 语义含质量门），
  不只看文件存在
- final 按集管理：每集 = 段齐备情况 + ep{nn}-final.mp4 存在性，不是单个 done
"""

from __future__ import annotations

import json
import logging
import time
from pathlib import Path

log = logging.getLogger("workbench.pipeline.guide")

# 七步稳定 ID（评审 §五：版本只控制可见性，不改步骤 ID）
STEPS = ("import", "choose_method", "content", "assets", "keyframes", "videos", "final")

# 各版本可见步骤（评审 §五：P0 界面显示 6 步——assets 必须可见，因为视频参考图
# 全缺时服务端 MEDIA_INPUT_MISSING 诚实报错；keyframes 已退役恒隐藏）
VISIBLE = {
    "P0": ("import", "choose_method", "content", "assets", "videos", "final"),
    "P1": STEPS,
}

CONTENT_STAGES = ("outline", "cast", "art", "script_scenes", "storyboard")


def _guide_file(root: Path) -> Path:
    return root / "guide.json"


def load_guide_meta(root: Path) -> dict:
    """用户引导选择（branch / skipped / 恢复信息）——独立于出生设定的工作流元数据。"""
    try:
        d = json.loads(_guide_file(root).read_text(encoding="utf-8"))
        if isinstance(d, dict):
            return d
    except (OSError, json.JSONDecodeError):
        pass
    return {}


def save_guide_meta(root: Path, **patch) -> dict:
    meta = load_guide_meta(root)
    meta.update(patch)
    meta["updated_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
    tmp = _guide_file(root).with_suffix(".tmp")
    tmp.write_text(json.dumps(meta, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(_guide_file(root))
    return meta


def reset_guide_meta(root: Path) -> dict:
    """重开引导：清掉 branch/skip 记录（出生设定与产物一律不动）。"""
    meta = {"reset_at": time.strftime("%Y-%m-%d %H:%M:%S")}
    _guide_file(root).write_text(json.dumps(meta, ensure_ascii=False, indent=1),
                                 encoding="utf-8")
    return meta


# ---------------- 各步探测 ----------------


def _step_import(root: Path) -> dict:
    book = root / "book.txt"
    if book.is_file():
        size = book.stat().st_size
        return {"status": "succeeded", "chars": size, "file": "book.txt"}
    return {"status": "blocked", "reason": "还没有小说原文（book.txt 不存在）"}


def _step_choose_method(root: Path, meta: dict) -> dict:
    branch = meta.get("branch")
    if branch in ("local", "external"):
        return {"status": "succeeded", "branch": branch, "locked": True}
    return {"status": "pending", "options": ["local", "external"]}


def _active_provider() -> dict | None:
    try:
        from config import settings
        return settings.get_active()
    except Exception:                                       # noqa: BLE001
        return None


OUT_FILE = {"outline": "outline.json", "cast": "cast.json", "art": "art.json",
            "script_scenes": "script.json", "storyboard": "storyboard.json"}


def _stage_ok(root: Path, sid: str) -> str:
    """单阶段判定：最新一条提交记录优先（audit.stage_detail 是累计制，
    历史 gate_fail 残留会永久污染聚合值——引导状态按"项目实际完成了什么"判定）。
    无提交记录但产物存在（如手工落盘/翻译）也算 succeeded。"""
    from glue import audit
    if not (root / OUT_FILE[sid]).is_file():
        return "pending"
    recs = audit._submission_records(root, sid)
    if not recs:
        return "succeeded"
    latest = max(recs, key=lambda r: str(r.get("updated_at") or r.get("ts") or ""))
    st = latest.get("status")
    if st in ("error", "gate_fail"):
        return "failed"
    return "succeeded"


def _step_content(root: Path, meta: dict) -> dict:
    """五阶段全部过门才算完成（不只看文件存在——评审 §二）。"""
    stages = {sid: _stage_ok(root, sid) for sid in CONTENT_STAGES}
    all_ok = all(v == "succeeded" for v in stages.values())
    any_fail = any(v == "failed" for v in stages.values())
    if all_ok:
        status = "succeeded"
    elif any_fail:
        status = "partial"
    else:
        status = "pending"
    out = {"status": status, "stages": stages}
    if status == "pending" and meta.get("branch") == "local" and not _active_provider():
        out["status"] = "blocked"
        out["reason"] = "本机生成需要先连接一个 AI 助手（上一步里配置）"
    return out


def _missing_assets(root: Path) -> dict:
    """角色/场景缺图统计（imgqueue.collect 的 include_done=False 语义）+ 总量。"""
    try:
        from pipeline import imgqueue
        chars = imgqueue.collect(root, "character", include_done=False)
        scenes = imgqueue.collect(root, "scene", include_done=False)
        chars_all = imgqueue.collect(root, "character", include_done=True)
        scenes_all = imgqueue.collect(root, "scene", include_done=True)
        return {"characters_missing": len(chars), "scenes_missing": len(scenes),
                "characters_total": len(chars_all), "scenes_total": len(scenes_all)}
    except Exception as e:                                  # noqa: BLE001
        log.warning("assets 统计失败：%s", e)
        return {"characters_missing": 0, "scenes_missing": 0,
                "characters_total": 0, "scenes_total": 0, "error": str(e)[:120]}


def _step_assets(root: Path, meta: dict, content: dict) -> dict:
    miss = _missing_assets(root)
    total_missing = miss.get("characters_missing", 0) + miss.get("scenes_missing", 0)
    if content.get("status") not in ("succeeded", "partial"):
        return {"status": "blocked", "reason": "先完成剧本素材，才知道要画哪些角色和场景",
                **miss}
    if total_missing == 0:
        return {"status": "succeeded", **miss}
    return {"status": "partial", **miss}


def _step_keyframes() -> dict:
    """2026-11-30 关键帧退役：宫格图与视频链解耦（api.py _video_refs_for_shot 注释）。
    评审 §一.3 方案 B：没有参考图闭环就不列独立步骤——P0/P1 均不展示。"""
    return {"status": "retired",
            "reason": "关键帧链路已退役（视频参考改走人物/场景设定图 + 宫格图），不作为引导步骤"}


def _video_stats(root: Path) -> dict:
    from pipeline import h3plan
    plan = h3plan.build_plan(root)
    shots = plan.get("shots") or []
    per_ep: dict[int, dict] = {}
    for s in shots:
        try:
            ep = int(s.get("ep"))
        except (TypeError, ValueError):
            continue
        d = per_ep.setdefault(ep, {"total": 0, "ready": 0})
        d["total"] += 1
        if s.get("videoExists"):
            d["ready"] += 1
    ready = sum(d["ready"] for d in per_ep.values())
    total = sum(d["total"] for d in per_ep.values())
    return {"plan": plan, "per_ep": per_ep, "ready": ready, "total": total}


def _step_videos(root: Path, meta: dict, content: dict) -> dict:
    if content.get("status") not in ("succeeded", "partial"):
        return {"status": "blocked", "reason": "先完成剧本素材（分镜），才有镜头可以生成视频"}
    try:
        st = _video_stats(root)
    except Exception as e:                                  # noqa: BLE001
        return {"status": "blocked", "reason": f"分镜读取失败：{e}"}
    shots = st["plan"].get("shots") or []
    no_prompt = [s["shotId"] for s in shots if not s.get("promptReady")]
    if st["total"] == 0:
        return {"status": "blocked", "reason": "分镜里没有任何镜头段"}
    base = {"ready": st["ready"], "total": st["total"], "perEpisode": st["per_ep"],
            "promptMissing": len(no_prompt)}
    if st["ready"] == st["total"]:
        return {"status": "succeeded", **base}
    if st["ready"] > 0:
        return {"status": "partial", **base}
    return {"status": "pending", **base}


def _step_final(root: Path, meta: dict, videos: dict) -> dict:
    """成片按集管理：每集 = 段齐备 + ep{nn}-final.mp4 存在（评审 §一.6）。"""
    try:
        from pipeline import storyboard as sb_mod
        board = sb_mod._board(root)                          # storyboard.json episodes
        eps = [int(e.get("ep")) for e in (board.get("episodes") or [])
               if str(e.get("ep") or "").isdigit() or isinstance(e.get("ep"), int)]
    except Exception:                                       # noqa: BLE001
        try:
            from pipeline import h3plan as _hp
            board_eps = _hp._board(root).get("episodes") or []
            eps = [int(e.get("ep")) for e in board_eps if e.get("ep")]
        except Exception:
            eps = []
    episodes = []
    for ep in sorted(set(eps)):
        d = (videos.get("perEpisode") or {}).get(ep) or {}
        seg_total, seg_ready = d.get("total", 0), d.get("ready", 0)
        final = root / f"ep{ep:02d}-final.mp4"
        if final.is_file():
            st = "succeeded"
            file = f"ep{ep:02d}-final.mp4"
        elif seg_total and seg_ready == seg_total:
            st = "ready"
            file = None
        else:
            st = "pending"
            file = None
        episodes.append({"ep": ep, "status": st, "file": file,
                         "segmentsReady": seg_ready, "segmentsTotal": seg_total})
    if not episodes:
        return {"status": "blocked", "reason": "还没有可合成的集（先生成视频）"}
    done = sum(1 for e in episodes if e["status"] == "succeeded")
    out = {"episodes": episodes, "done": done, "totalEps": len(episodes)}
    if done == len(episodes):
        out["status"] = "succeeded"
    elif done:
        out["status"] = "partial"
    else:
        out["status"] = "pending"
    return out


def _active_jobs(pid: str) -> list[dict]:
    try:
        from robust import jobs as wb_jobs
        return [{"id": j.get("jobId"), "kind": j.get("kind"), "stage": j.get("stage"),
                 "label": j.get("label"), "status": j.get("status"),
                 "progress": j.get("progress")}
                for j in wb_jobs.list_jobs(project=pid, limit=10)
                if j.get("status") in ("running", "pending")]
    except Exception:                                       # noqa: BLE001
        return []


# ---------------- 主聚合 ----------------


def build_state(pid: str, root: Path) -> dict:
    """引导状态一次聚合：项目实际完成了什么 → 还有什么没完成 → 下一步允许做什么。"""
    meta = load_guide_meta(root)
    import_s = _step_import(root)
    choose_s = _step_choose_method(root, meta)

    content_s = _step_content(root, meta)
    assets_s = _step_assets(root, meta, content_s)
    kf_s = _step_keyframes()
    videos_s = _step_videos(root, meta, content_s)
    final_s = _step_final(root, meta, videos_s)

    skipped = meta.get("skipped") or {}
    for key, step in (("assets", assets_s), ("keyframes", kf_s)):
        if key in skipped and step.get("status") in ("pending", "partial", "ready"):
            step["status"] = "skipped"
            step["skip_reason"] = skipped[key].get("reason", "user_skipped")

    steps = {"import": import_s, "choose_method": choose_s, "content": content_s,
             "assets": assets_s, "keyframes": kf_s, "videos": videos_s, "final": final_s}

    # recommendedNext：第一个未 succeeded/skipped/retired 的可见步
    order = {"import": 0, "choose_method": 1, "content": 2, "assets": 3,
             "keyframes": 4, "videos": 5, "final": 6}
    blockers: list[str] = []
    recommended_next, recommended_action = None, None
    for s in STEPS:
        st = steps[s].get("status")
        if st in ("succeeded", "skipped", "retired"):
            continue
        recommended_next = s
        if st == "blocked":
            blockers.append(steps[s].get("reason") or "前置条件未满足")
        break
    # recommendedAction 细化（评审 §二）
    if recommended_next == "videos":
        if videos_s.get("status") == "partial":
            recommended_action = "retry_failed"
        elif videos_s.get("status") == "succeeded":
            recommended_next = "final"
    if recommended_next == "final" and final_s.get("status") == "partial":
        recommended_action = "compose_remaining"
    if recommended_next is None:
        recommended_next, recommended_action = "final", "all_done"

    if content_s.get("status") == "pending" and choose_s.get("status") == "succeeded":
        if meta.get("branch") == "local" and not _active_provider():
            blockers.append("本机生成需要先连接 AI 助手")
    if videos_s.get("status") == "pending" and videos_s.get("promptMissing"):
        pass  # h3 提示词由管线补齐，不作为 blocker

    return {
        "project": {"id": pid, "name": root.name,
                    "bookReady": import_s.get("status") == "succeeded"},
        "version": "P0",
        "visibleSteps": list(VISIBLE["P0"]),
        "branch": {"chosen": meta.get("branch") or None,
                   "configured": bool(_active_provider()),
                   "locked": bool(meta.get("branch"))},
        "steps": steps,
        "activeJobs": _active_jobs(pid),
        "blockers": blockers,
        "recommendedNext": recommended_next,
        "recommendedAction": recommended_action,
        "skipped": skipped,
    }
