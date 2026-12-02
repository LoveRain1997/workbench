# -*- coding: utf-8 -*-
"""导出 MiniMax H3 Director 导演包（*.mmxpack.zip）。

插件契约（ComfyUI_MiniMaxH3_Director/director/pack.py）：
- 纯 ASCII zip 路径；pack.json + shared_params/ + asset_groups/NN/；timeline.json 可选，
  转换工具不写它（插件会按 group.json 无损组装时间轴 v5）。
- 一个 asset_group = 我们的一条 Segment（一次 H3 生成单元）。
- 提示词同源：h3-prompt.json（edited 版优先）> 段级 h3Prompt > 从切镜字段确定性兜底。
- Picture 编号同源：h3plan.seg_subject_slots（场景 Picture1，人物按 roster 续排；
  无场景图时人物从 Picture1 起），与提示词里的 <Picture N> 严格一致。
- frameCount 是插件的时长权威：本段 Σcut.seconds × 24，按 17k+5 帧格向上对齐
  （同 h3video.align_frame_count；此处内联避免导入 GPU 引擎）。

只读项目契约，产物落临时目录（不写 projects/ 用户资料）。
"""

from __future__ import annotations

import json
import re
import shutil
import tempfile
import zipfile
from pathlib import Path

from robust import errors as wb_errors

from pipeline import exim
from pipeline import h3plan
from pipeline import h3prompt

FORMAT = "minimax-h3-director-pack"
VERSION = 1
TASK_TYPE = "r2v"                 # 参考主体生视频：场景图 + 人物图 + Full-reference 六段提示词
ASCII_PATH_RE = re.compile(r"^[A-Za-z0-9_./]+$")
MAX_PICTURES = 9
FPS = 24


def _write_json(path: Path, obj) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(obj, ensure_ascii=False, indent=1), encoding="utf-8")


def _align_frames(seconds: float) -> int:
    """与 h3video.align_frame_count 同语义（17k+5 帧格向上对齐，H3 合法 clip）。"""
    n = max(5, int(round(float(seconds or 0) * FPS)))
    while n % 17 != 5:
        n += 1
    return n


def _timecode(seconds: float) -> str:
    ms = max(0, int(round(float(seconds) * 1000)))
    return f"00:{ms // 1000:02d}.{ms % 1000:03d}"


def _usable_prompt(text) -> bool:
    """只把真正的六段提示词当权威；demo / 半截草稿不冒充。"""
    if not isinstance(text, str):
        return False
    s = text.strip()
    return len(s) >= 80 and "subject_definitions:" in s and "detailed_description:" in s


def _fallback_prompt(seg: dict, slots: list[dict], seconds: float) -> str:
    """没有生成好的 H3 提示词时，从契约字段确定性拼一份（明示来源，不冒充 LLM 稿）。"""
    refs = [s for s in slots if s.get("picture")]
    if refs:
        ref_line = ("Reference images for the target video — " + "; ".join(
            f"<Picture {s['picture']}> "
            f"{'scene design sheet' if s.get('kind') == 'scene' else 'character design sheet'} of {s.get('name')}"
            for s in refs) + ".")
    else:
        ref_line = "No reference images are attached to this segment; identity follows the descriptions."
    subjects = "\n".join(
        f"<Subject {s['subject']}> {s.get('name')} — "
        f"{'persistent environment anchor' if s.get('kind') == 'scene' else 'identity anchor'}."
        for s in slots)
    lead = ", ".join(f"<Subject {s['subject']}>" for s in slots if s.get("kind") != "scene") or "the scene"
    lines = [
        "# Auto-composed from storyboard fields (H3 prompt not generated yet)",
        ref_line,
        "subject_definitions:", subjects,
        f"summary: [reference generation] The target video shows {lead} within the persistent environment of <Subject 1>.",
        "retention_analysis:",
        "\n".join(f"<Subject {s['subject']}> fully_preserved." for s in slots),
        "detailed_description:",
    ]
    cursor = 0.0
    for k, cut in enumerate(seg.get("cuts") or [], 1):
        if not isinstance(cut, dict):
            continue
        size = str(cut.get("size") or "medium shot")
        desc = str(cut.get("action") or cut.get("shot") or cut.get("frameBrief") or cut.get("frame")
                   or "The action continues.")
        camera = str(cut.get("camera") or "Static Shot")
        head = "[Shot 1]" if k == 1 else f"At {_timecode(cursor)}, the camera cuts to:"
        lines.append(f"{head} {size} — {desc} The camera executes {camera}.")
        cursor += float(cut.get("seconds") or 0)
    lines += [
        f"overall_soundscape: {seg.get('soundscape') or 'Ambient sound follows the action.'}",
        f"non_diegetic_music: {seg.get('non_diegetic_music') or 'N/A'}",
    ]
    del seconds
    return "\n".join(lines)


def _output_block(root: Path, segments: list[dict]) -> dict:
    try:
        cfg = json.loads((root / "project.json").read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        cfg = {}
    aspect = str(cfg.get("aspect") or "9:16").replace(" ", "")
    width, height = (480, 864) if aspect.startswith("9:") else (864, 480)
    return {
        "mode": "fixed", "width": width, "height": height,
        "frameRate": 24, "maxExportFrames": 0,
        "exportMode": "all", "audioMode": "generate",
        "refImageSize": "match",
        "continuityEnabled": len(segments) > 1,
        "continuityOverlapFrames": 22,
        "continuityMode": "guide",
        "continuityRedraw": 0.1,
        "continuityKeepTail": True,
    }


def export_mmxpack(pid: str, *, episode: int | None = None, out_path: Path | None = None) -> Path:
    """把项目导出为 H3 Director 导演包 zip；返回落盘路径（只读项目）。"""
    root = Path(exim.PROJECTS_DIR) / pid
    if not root.is_dir():
        raise wb_errors.WorkbenchError("FILE", f"项目不存在：{pid}")
    board = exim._load_or_none(root / "storyboard.json")
    episodes = (board or {}).get("episodes") or []
    if episode is not None:
        episodes = [ep for ep in episodes if str(ep.get("ep")) == str(episode)]
    if not episodes:
        raise wb_errors.WorkbenchError("FILE", "storyboard.json 没有可分集的分镜段（先生成分镜）")

    segments: list[tuple[int, dict]] = []
    for ep in episodes:
        try:
            ep_no = int(ep.get("ep") or 1)
        except (TypeError, ValueError):
            ep_no = 1
        for seg in ep.get("segments") or []:
            if isinstance(seg, dict):
                segments.append((ep_no, seg))
    if not segments:
        raise wb_errors.WorkbenchError("FILE", "所选剧集没有视频段（storyboard.json segments 为空）")

    prompt_doc = h3prompt.load_prompt_doc(root)
    prompt_by_id = {
        str(r.get("shotId")): str(r.get("prompt") or "").strip()
        for r in prompt_doc.get("shots", [])
        if isinstance(r, dict) and r.get("prompt") and str(r.get("prompt")).strip()
    }

    staging = Path(tempfile.mkdtemp(prefix="mmxpack-"))
    try:
        pack = {
            "format": FORMAT, "formatVersion": VERSION, "taskType": TASK_TYPE,
            # widgets.task_type 必须留空：插件的 combo 合法值是 "r2v — 参考主体生视频(...)"
            # 这种「键 — 标签」格式；填裸键会被导入端直接采用（跳过 _task_combo 转换），
            # ComfyUI combo 校验失败 → invalid prompt / prompt_outputs_failed_validation。
            # 只写 taskType（裸键），插件导入时自行 _task_combo 转换。其余采样旋钮保留导演台现值。
            "widgets": {},
            "output": _output_block(root, segments),
            "project": {"pid": pid, "episodes": len(episodes)},
        }
        _write_json(staging / "pack.json", pack)
        _write_json(staging / "shared_params" / "shared_params.json", {
            "commonEnabled": False, "commonCollapsed": True, "prompt": "",
            "refs": [], "refAudios": [], "refVideos": [], "t2vCommon": False,
        })

        cursor = 0
        for i, (ep_no, seg) in enumerate(segments, 1):
            seg_id = str(seg.get("id") or f"E{ep_no:02d}-{i:02d}")
            folder = f"asset_groups/{i:02d}"
            cuts = [c for c in (seg.get("cuts") or []) if isinstance(c, dict)]
            seconds = round(sum(float(c.get("seconds") or 0) for c in cuts), 3)
            fc = _align_frames(seconds)
            slots = h3plan.seg_subject_slots(root, seg).get("slots", [])

            refs = []
            for slot in slots:
                pic = slot.get("picture")
                if not pic:
                    continue
                pic = int(pic)
                if pic > MAX_PICTURES:
                    raise wb_errors.WorkbenchError(
                        "CONFIG", f"段 {seg_id} 参考图超过插件 Picture{MAX_PICTURES} 上限（收窄参考集）")
                src = root / str(slot.get("file") or "")
                if not src.is_file():
                    continue
                ext = src.suffix.lower() or ".png"
                name = f"Picture{pic}{ext}"
                rel = f"{folder}/{name}"          # 中文资产源名 → ASCII 槽位名
                (staging / rel).parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(src, staging / rel)
                refs.append({"index": pic - 1, "imageFile": rel, "fileName": name,
                             "type": "input", "subfolder": folder})

            # 旧导入数据的 h3Prompt 可能带 <Subject N> 连续重复（2026-11-30 替罪羊实证）——
            # 导出前统一坍缩（新拼装已在源头去重，这里兜底存量）
            from pipeline.storyboard_fix import _collapse_subject_dups as _csd
            _raw = (prompt_by_id.get(seg_id)
                    or (seg.get("h3Prompt") if _usable_prompt(seg.get("h3Prompt")) else None)
                    or _fallback_prompt(seg, slots, seconds))
            prompt = _csd(_raw) if _raw else _raw
            _write_json(staging / folder / "group.json", {
                "id": seg_id,
                "prompt": prompt,
                "negativePrompt": str(seg.get("negativePrompt") or ""),
                "durationSec": seconds,
                "frameCount": fc, "length": fc, "start": cursor,
                "taskType": TASK_TYPE,
                "refs": refs, "refAudios": [], "refVideos": [],
                "continuityFromPrev": i > 1,
                "refImageSize": "match",
                "loras": [],
            })
            cursor += fc

        names = sorted(p.relative_to(staging).as_posix() for p in staging.rglob("*") if p.is_file())
        for n in names:
            if not ASCII_PATH_RE.match(n):
                raise wb_errors.WorkbenchError("INTERNAL", f"导演包内出现非 ASCII 路径：{n}")

        target = Path(out_path) if out_path is not None else Path(tempfile.gettempdir()) / (
            f"mmxpack-{pid.encode('ascii', 'ignore').decode() or 'project'}.zip")
        target.parent.mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as zf:
            for n in names:
                zf.write(staging / n, n)
        return target
    finally:
        shutil.rmtree(staging, ignore_errors=True)
