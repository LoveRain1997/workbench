# -*- coding: utf-8 -*-
"""自适应分镜宫格规划（2026-11-30 用户定案：关键帧概念退役）。

每段（≤15s）剧情由 LLM 先做**导演级镜头规划**——产出结构化 panel 序列
（每格真实时间范围/景别/动作/角色/道具/构图/剪辑关系），图片模型只负责把
镜头视觉化成**一张宫格图**；时间码、剪辑关系由本规划决定，生图模型无权虚构。

三道程序质量门（规划落盘前强制过门）：
1. 镜头覆盖率   —— panel 时间轴合并须覆盖段时长 ≥95%，不遗漏关键动作；
2. 视觉差异度   —— 相邻 panel 的景别/构图至少一项不同，禁止连续同构图；
3. 时间与连续性 —— t 单调递增不重叠、末格收在段时长 ±10%、transition 合法。

不过门带错误反馈重试一次；再不过程序兜底（cuts 直转 panels，source=program
诚实标注）。落盘 storyboard.json 每段 ``gridPlan = {ts, source, fingerprint,
panels}``——切结构不加键。段内容指纹变化 → 自动 stale（UI 提示重新规划）。

提示词模板（出图用）放全局：``projects/_overrides/storyboard-grid-template.txt``
（微调弹窗编辑；清空覆盖 = 回退内置默认）。
"""

import hashlib
import json
import logging
import time
from pathlib import Path

from llm import client as llm_client    # 模块级导入：测试可 monkeypatch（complete_json）

log = logging.getLogger("workbench.gridplan")

VALID_TRANSITIONS = ("hard_cut", "continuous")

# panel 计划渲染进出图 INPUT 的格式（imgqueue._grid_prompt 消费）
_SEG_PANEL_FMT = ("Panel {idx} | {t0}-{t1}s | transition: {transition} | shot: {shot}"
                  " | composition: {composition} | characters: {chars} | props: {props}\n"
                  "  action: {action}")

# 出图提示词模板（全局可编辑；INPUT 数据块由程序拼装追加在模板之后）
GRID_TEMPLATE_DEFAULT = """ADAPTIVE CINEMATIC STORYBOARD GRID — SINGLE IMAGE GENERATION

## TASK
Transform the supplied screenplay segment into one professional cinematic storyboard contact sheet.
The input describes one video segment with a total runtime of no more than 15 seconds.
Generate ONE complete storyboard grid image containing the planned number of sequential storyboard panels.
The panel plan supplied in the INPUT section is the directorial authority: render its panels in order, one panel each.
A simple scene may need only a few panels; a complex action sequence needs more. Use the minimum number of panels required to communicate the complete visual sequence clearly.

## 1. DIRECTORIAL ANALYSIS BEFORE COMPOSITION
Interpret the segment as a director planning a real film sequence: opening visual state, main actions and their physical progression, meaningful changes in body position and movement direction, camera movement / distance / viewpoint changes, important cuts, inserts and reaction shots, and the final visual state for continuity with the next segment.
Select panels based on meaningful visual changes, not equal time intervals. Every panel must communicate a distinct piece of visual information. Do not create redundant panels with nearly identical compositions.

## 2. ADAPTIVE PANEL COUNT AND GRID LAYOUT
Follow the panel plan. The grid may use one or multiple rows and two to four columns; larger panels for establishing shots, reveals or climaxes; smaller panels for inserts, reactions and details.
Arrange panels in chronological reading order (left to right, top to bottom), consistent gutters, clearly separated panel boundaries, professional storyboard-sheet layout. Keep every panel large enough to read pose, action, framing and spatial arrangement.
State the grid explicitly as rows and columns in the official syntax (for example "2 rows and 3 columns" or "3×2 (rows × columns)"); describe irregular layouts directly such as "3 panels on the top row and 2 on the bottom row", and address a single panel as "row 2, column 1" when needed.
Do not force unused empty cells to complete a rectangular grid. Do not add decorative, repeated or filler panels.

## 3. CINEMATIC SHOT DESIGN
Each panel is a deliberate camera composition: establishing wides, medium / medium-close shots, close-ups and detail inserts, low or high angles, overheads, subjective viewpoints and eyeline-driven compositions, tracking / following / lateral movement, motivated cuts.
Show both the subject's movement and the camera's relationship to that movement. For a continuous take show the progression of the same camera setup rather than inventing unrelated angles; for a hard cut create a genuinely new composition.

## 4. CHARACTER ACTION AND PHYSICAL CONTINUITY
The same character must remain visually consistent across all panels: facial identity, hairstyle, costume structure and colors, body proportions, distinctive features and established props.
Depict physically plausible motion with connected body mechanics (feet and ground contact, weight transfer, pelvis and torso, shoulders and arms, hands). A character must not teleport, change costume, duplicate props or switch handedness between panels. Maintain coherent spatial relationships between characters, objects and environment.

## 5. PROJECT VISUAL STYLE LOCK
The supplied project visual style text is the mandatory rendering authority. All panels share one consistent visual language: rendering style, anatomy and facial realism, material response, lighting logic, color grading, environmental design.
Character references define identity and design; scene references define the environment; the style text defines the rendering language. Do not let one panel become cartoon while another becomes photorealistic.

## 6. PANEL COMPOSITION
Each panel must look like a real film frame, not an infographic. Use the composition and aspect ratio of the intended final video format. Keep faces, hands, body movement and spatial relationships readable; use foreground, middle ground and background deliberately.
Avoid identical camera placement across every panel unless the scene intentionally uses a locked camera. Avoid excessive empty space, distorted anatomy and unreadable miniature figures.

## 7. TEMPORAL AND EDITING LOGIC
The panels must communicate: opening state, action development, key visual beats, ending state — chronologically coherent with the supplied timeline.
Do not add events absent from the screenplay; do not invent characters, props, locations or interactions; do not silently remove important story actions. A hard cut is a real editorial transition shown as a genuinely new composition; a continuous take stays one camera setup.

## 8. OUTPUT FORMAT
Produce exactly one complete image: a clean professional multi-panel cinematic storyboard sheet with clear panel separation, consistent rendering, readable actions, deliberate camera compositions and natural chronological flow.
Do not place paragraphs, dialogue, subtitles, speech bubbles, logos, watermarks, UI elements or decorative typography inside the panels. Do not render fake timestamps or long textual shot descriptions.
The final image is a visual storyboard reference; exact timing and shot metadata stay in the structured storyboard data managed by the production pipeline.
"""


def grid_template(project_root: Path) -> str:
    """宫格出图模板（_overrides 覆盖 > 内置默认）。"""
    p = Path(project_root).parent / "_overrides" / "storyboard-grid-template.txt"
    try:
        if p.is_file():
            t = p.read_text(encoding="utf-8").strip()
            if t:
                return t
    except Exception:                                      # noqa: BLE001
        pass
    return GRID_TEMPLATE_DEFAULT


def save_grid_template(root_projects_dir: Path, text: str) -> None:
    """保存全局宫格模板（空串 = 删除覆盖文件回退默认）。"""
    d = Path(root_projects_dir) / "_overrides"
    d.mkdir(parents=True, exist_ok=True)
    p = d / "storyboard-grid-template.txt"
    if (text or "").strip():
        p.write_text(text.strip() + "\n", encoding="utf-8")
    elif p.is_file():
        p.unlink()


# ---------------------------------------------------------------- 规划状态

def _seg_fingerprint(seg: dict) -> str:
    """段内容指纹：panel 规划依赖的内容（切 frame 文本 + 人物 + 秒数 + 道具声明）。"""
    h = hashlib.sha1()
    h.update(str(seg.get("id")).encode("utf-8"))
    h.update("|".join(str(x) for x in (seg.get("characters") or [])).encode("utf-8"))
    h.update("|".join(str(x) for x in (seg.get("props") or [])).encode("utf-8"))
    for c in seg.get("cuts", []):
        if isinstance(c, dict):
            h.update(str(c.get("frame")).encode("utf-8"))
            h.update(str(c.get("seconds")).encode("utf-8"))
    return h.hexdigest()[:16]


def state(board: dict) -> dict:
    """宫格规划状态（全项目汇总）：planned/stale/done/total/source。"""
    segs = [s for ep in board.get("episodes", [])
            for s in ep.get("segments", []) if isinstance(s, dict) and s.get("cuts")]
    planned = stale = 0
    sources = set()
    for seg in segs:
        plan = seg.get("gridPlan")
        if not isinstance(plan, dict) or not plan.get("panels"):
            continue
        planned += 1
        sources.add(plan.get("source"))
        if plan.get("fingerprint") != _seg_fingerprint(seg):
            stale += 1
    return {"planned": planned > 0, "stale": planned > 0 and stale == planned,
            "stale_count": stale, "done": planned, "total": len(segs),
            "source": sorted(x for x in sources if x)}


# ---------------------------------------------------------------- 质量门

def _gate_continuity(seg: dict, panels: list[dict]) -> list[str]:
    """时间与连续性：t 单调递增不重叠、首格起于 0、末格收在段时长 ±10%。"""
    errors = []
    seconds = sum(float(c.get("seconds") or 0) for c in seg.get("cuts", [])
                  if isinstance(c, dict))
    prev_t1 = 0.0
    for i, p in enumerate(panels):
        try:
            t0, t1 = float(p.get("t0")), float(p.get("t1"))
        except (TypeError, ValueError):
            errors.append(f"panel{i + 1} 时间字段缺失/非法")
            continue
        if t1 <= t0:
            errors.append(f"panel{i + 1} 时长非法（{t0}→{t1}）")
        if t0 < prev_t1 - 0.2:
            errors.append(f"panel{i + 1} 起点早于上一格终点（时间回退/重叠）")
        if str(p.get("transition") or "hard_cut") not in VALID_TRANSITIONS:
            errors.append(f"panel{i + 1} transition 非法（{p.get('transition')}）")
        prev_t1 = max(prev_t1, t1)
    if seconds > 0 and panels:
        last = panels[-1]
        try:
            if not (0.9 * seconds <= float(last.get("t1")) <= 1.1 * seconds):
                errors.append(f"末格终点 {last.get('t1')}s 未收在段时长 {seconds}s ±10% 内")
        except (TypeError, ValueError):
            pass
    if not panels:
        errors.append("panel 序列为空")
    return errors


def _gate_coverage(seg: dict, panels: list[dict]) -> list[str]:
    """镜头覆盖率：panel 时间轴合并覆盖段时长 ≥95%。"""
    seconds = sum(float(c.get("seconds") or 0) for c in seg.get("cuts", [])
                  if isinstance(c, dict))
    spans = []
    for p in panels:
        try:
            spans.append((max(0.0, float(p.get("t0"))), float(p.get("t1"))))
        except (TypeError, ValueError):
            continue
    if seconds <= 0 or not spans:
        return []
    spans.sort()
    merged = []
    for t0, t1 in spans:
        if merged and t0 <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], t1))
        else:
            merged.append((t0, t1))
    covered = sum(t1 - t0 for t0, t1 in merged)
    if covered < 0.95 * seconds:
        errors = [f"时间覆盖率 {covered:.1f}/{seconds:.1f}s < 95%——关键动作遗漏"]
    else:
        errors = []
    return errors


def _gate_diversity(panels: list[dict]) -> list[str]:
    """视觉差异度：相邻 panel 景别/构图至少一项不同。"""
    errors = []
    for i in range(1, len(panels)):
        a, b = panels[i - 1], panels[i]
        if (str(a.get("shot") or "").strip() == str(b.get("shot") or "").strip()
                and str(a.get("composition") or "").strip()
                == str(b.get("composition") or "").strip()):
            errors.append(f"panel{i}/{i + 1} 景别与构图完全相同（无视觉变化）")
    return errors


def run_gates(seg: dict, panels: list[dict]) -> list[str]:
    """三道质量门合并执行（不过门的错误清单；空 = 全过）。"""
    return _gate_continuity(seg, panels) + _gate_coverage(seg, panels) \
        + _gate_diversity(panels)


# ---------------------------------------------------------------- 程序兜底

def _program_panels(seg: dict) -> list[dict]:
    """程序兜底规划：cuts 直转 panels（每切一格，时间累计，边界沿用切 boundary）。"""
    panels, t = [], 0.0
    for c in seg.get("cuts", []):
        if not isinstance(c, dict):
            continue
        dur = float(c.get("seconds") or 0)
        panels.append({"t0": round(t, 2), "t1": round(t + dur, 2),
                       "shot": "medium shot",
                       "action": str(c.get("frame") or c.get("action") or "").strip(),
                       "characters": [str(x) for x in (c.get("characters") or [])],
                       "props": [],
                       "composition": "standard framing",
                       "transition": str(c.get("boundary") or "hard_cut")})
        t += dur
    return panels


# ---------------------------------------------------------------- LLM 规划

_SEG_SYSTEM = (
    "你是短剧导演，为一段不超过 15 秒的分镜剧情做镜头规划（Adaptive Storyboard Grid）。"
    "把剧情切分成有意义镜头状态序列（panel）：按剧情节拍与剪辑节奏决定格数——"
    "简单对白戏 2~4 格，动作/追逐/多硬切戏可到 6~8 格；一格 = 一个有意义的镜头状态，"
    "不是固定一秒。为每格给出：真实时间范围 t0/t1（秒，连续不重叠，覆盖全段，"
    "末格收在段末）、景别 shot（establishing wide / medium / medium-close / close-up / "
    "extreme close-up / overhead...）、画面动作 action（具体可视化描述）、出场角色 "
    "characters（用给定角色名）、入镜道具 props（用给定道具名，画面必需才列）、"
    "构图 composition（机位/视角/景深/主体位置）、与上一格的剪辑关系 transition"
    "（hard_cut=真剪辑换构图 / continuous=同一镜头的进程）。"
    "相邻格景别与构图必须至少一项不同；不遗漏剧情关键动作。"
    '只输出 JSON：{"panels":[{"t0":0,"t1":3.2,"shot":"...","action":"...",'
    '"characters":["..."],"props":["..."],"composition":"...","transition":"hard_cut"}]}'
)


def _plan_one_seg(root: Path, seg: dict, provider: dict | None) -> dict:
    """单段规划：LLM（→过门重试一次）→ 程序兜底。返回 gridPlan dict。"""
    seconds = sum(float(c.get("seconds") or 0) for c in seg.get("cuts", [])
                  if isinstance(c, dict))
    screenplay = "\n".join(
        f"[{i:02d}] ({float(c.get('seconds') or 0):g}s, {str(c.get('boundary') or 'hard_cut')}) "
        f"{c.get('frame') or c.get('action') or ''}"
        for i, c in enumerate(seg.get("cuts", [])) if isinstance(c, dict))
    seg_props = [str(x) for x in (seg.get("props") or []) if str(x).strip()]
    user = json.dumps({
        "segment_id": seg.get("id"), "duration_seconds": seconds,
        "screenplay_cuts": screenplay,
        "characters": [str(x) for x in (seg.get("characters") or [])],
        "declared_props": seg_props,
        "directorial_notes": str(seg.get("notes") or ""),
    }, ensure_ascii=False)
    fp = _seg_fingerprint(seg)
    if provider:
        plan_max = int((provider or {}).get("max_tokens") or 0) or 24576
        for attempt in (1, 2):
            try:
                raw = llm_client.complete_json(
                    provider, _SEG_SYSTEM, user,
                    schema_hint='{"panels":[...]}',
                    max_tokens=plan_max, operation="grid_planning")
                panels = raw.get("panels")
                if not isinstance(panels, list) or not panels:
                    raise ValueError("panels 为空")
                errors = run_gates(seg, panels)
                if errors:
                    if attempt == 1:
                        user_retry = user + "\n\n上一版规划未过质量门（修复后重交）：\n- " \
                            + "\n- ".join(errors)
                        user = user_retry
                        continue
                    log.warning("段 %s LLM 规划两次未过质量门（%s）→ 程序兜底",
                                seg.get("id"), "; ".join(errors[:3]))
                    break
                return {"ts": time.strftime("%Y-%m-%d %H:%M:%S"), "source": "llm",
                        "fingerprint": fp, "panels": panels}
            except Exception as e:  # noqa: BLE001 —— LLM 失败不阻断（诚实降级）
                log.warning("段 %s LLM 宫格规划失败（第 %d 次）：%s",
                            seg.get("id"), attempt, e)
    return {"ts": time.strftime("%Y-%m-%d %H:%M:%S"), "source": "program",
            "fingerprint": fp, "panels": _program_panels(seg)}


def plan_grids(root: Path, provider: dict | None = None,
               *, progress=None, cancel_check=None) -> dict:
    """宫格规划主入口：逐段 LLM 规划 → 质量门 → 逐段落盘 storyboard.json。

    段级断点续跑：指纹一致的已规划段跳过（分镜改过 → 指纹变化自动重规划）。
    返回 {ok, total, done, source_counts, state}。"""
    board_p = Path(root) / "storyboard.json"
    board = json.loads(board_p.read_text(encoding="utf-8"))
    segs = [(ep.get("ep"), s) for ep in board.get("episodes", [])
            for s in ep.get("segments", []) if isinstance(s, dict) and s.get("cuts")]
    if not segs:
        return {"ok": False, "message": "storyboard.json 无切段（先跑分镜）"}
    done, counts = 0, {}
    for i, (ep_no, seg) in enumerate(segs, 1):
        if cancel_check:
            cancel_check()
        old = seg.get("gridPlan")
        if isinstance(old, dict) and old.get("fingerprint") == _seg_fingerprint(seg) \
                and old.get("panels"):
            done += 1
            counts[old.get("source") or "?"] = counts.get(old.get("source") or "?", 0) + 1
            continue
        if progress:
            progress(i, len(segs), f"{seg.get('id')}（第 {i}/{len(segs)} 段）")
        plan = _plan_one_seg(Path(root), seg, provider)
        seg["gridPlan"] = plan
        counts[plan["source"]] = counts.get(plan["source"], 0) + 1
        done += 1
        board_p.write_text(json.dumps(board, ensure_ascii=False, indent=1),
                           encoding="utf-8")       # 逐段落盘（断点安全）
        log.info("宫格规划 %s（ep%s）：source=%s，%d 格",
                 seg.get("id"), ep_no, plan["source"], len(plan["panels"]))
    st = state(board)
    return {"ok": True, "total": len(segs), "done": done, "source_counts": counts,
            "state": st}
