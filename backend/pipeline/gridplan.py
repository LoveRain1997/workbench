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
import re
import time
from pathlib import Path

from llm import client as llm_client    # 模块级导入：测试可 monkeypatch（complete_json）

log = logging.getLogger("workbench.gridplan")

VALID_TRANSITIONS = ("hard_cut", "continuous")

# panel 计划渲染进出图 INPUT 的格式（imgqueue._grid_prompt 消费）。
# 2026-12-01 替罪羊2 审计：旧格式 "Panel 1 | 0.0-2.5s | transition: hard_cut | ..."
# 的方括号/竖线/时间码被图片模型原样画进图（伪文字主诱因之一）——改自然语句，
# 时间写成英文单词 seconds，不再出现可被当作"图上文字"的 token。
_SEG_PANEL_FMT = ("Panel {idx}: the segment runs from {t0} to {t1} seconds; "
                  "{transition} from the previous panel. Shot: {shot}. "
                  "Composition: {composition}. In frame: {chars}; props: {props}.\n"
                  "  Action: {action}")

# 常见中文构图/机位词 → 英文（出图提示词单语言规则；未收录词原样保留——诚实优先）。
_COMPOSITION_EN = {
    "对称构图": "symmetrical composition",
    "三分法": "rule-of-thirds framing",
    "中央构图": "centered composition",
    "中心构图": "centered composition",
    "对角线构图": "diagonal composition",
    "引导线构图": "leading-lines composition",
    "框架式构图": "frame-within-frame composition",
    "框架构图": "frame-within-frame composition",
    "过肩": "over-the-shoulder framing",
    "前景遮挡": "foreground-occlusion framing",
    "留白构图": "negative-space composition",
    "俯拍": "high-angle view",
    "仰拍": "low-angle view",
    "平视": "eye-level view",
    "略高机位": "slightly high camera position",
    "略低机位": "slightly low camera position",
    "标准构图": "standard framing",
}


def composition_en(v) -> str:
    """composition 字段中→英映射（整句匹配或前缀替换；无映射原样返回）。"""
    s = str(v or "").strip()
    if not s or re.fullmatch(r"[A-Za-z0-9 ,\-'/]+", s):
        return s or "standard framing"
    out = s
    for zh, en in _COMPOSITION_EN.items():
        out = out.replace(zh, en)
    # 残留纯中文短语压缩：逗号规整
    out = re.sub(r"\s{2,}", " ", out).strip(" ，,")
    return out or "standard framing"

def sheet_layout(panel_count: int, aspect: str = "9:16") -> dict:
    """宫格整体画幅计算（2026-12-01 Rev.1.0 §11）：单格画幅 × 行列 → 整图比例。
    整图比例 ≠ 单格比例（4 个 9:16 竖格 2×2 整图仍是 9:16，6 个 → 27:32）。
    布局：1=1×1；2=1 行 2 列；3=1 行 3 列；4=2×2；5=上 3 下 2（不规则）；
    6=2 行 × 3 列；>6 取近方阵（rows=ceil(sqrt(n))）。忽略 gutters 微小面积。"""
    n = max(1, int(panel_count))
    try:
        pw, ph = (float(x) for x in str(aspect).split(":"))
    except Exception:                                      # noqa: BLE001
        pw, ph = 9.0, 16.0
    if n <= 1:
        rows, cols, desc = 1, 1, "one single panel"
    elif n == 2:
        rows, cols, desc = 1, 2, "two panels side by side in one row"
    elif n == 3:
        rows, cols, desc = 1, 3, "three panels in one row"
    elif n == 4:
        rows, cols, desc = 2, 2, "two rows and two columns"
    elif n == 5:
        rows, cols, desc = 2, 3, "three panels on the top row and two on the bottom row"
    elif n == 6:
        rows, cols, desc = 2, 3, "two rows and three columns"
    else:
        import math
        rows = int(math.ceil(math.sqrt(n)))
        cols = int(math.ceil(n / rows))
        desc = f"{rows} rows and {cols} columns"
    w, h = cols * pw, rows * ph
    from math import gcd
    g = gcd(int(round(w)), int(round(h))) or 1
    return {"rows": rows, "cols": cols, "desc": desc,
            "sheet_ratio": f"{int(round(w)) // g}:{int(round(h)) // g}"}

# cut.frame 文本清洗（2026-11-30 替罪羊实证）：上游分镜把景别写进 frame 开头
# （"全景，阴天白天吊唁。…"），与 panel 计划 shot 字段语义重复且互相矛盾（shot 说
# medium shot、文本说全景——模型听谁的？景别唯一归 shot 字段）；另有相邻重复词
# 噪声（"一幅遗像的遗像"）。读取端统一清洗——契约原文不改写。
_SEG_PREFIX_RE = re.compile(
    r"^\s*(?:大远景|远景|全景|中景|中近景|近景|特写|大特写|俯拍|仰拍|鸟瞰)"
    r"[，,、\s]+")
_DUP_WORD_RE = re.compile(r"([\u4e00-\u9fff]{1,6})的\1(?=[，。；、！？\s]|$)")


def clean_cut_text(text: str) -> str:
    """cut.frame → 干净画面描述：剥开头景别前缀 + 修相邻重复词（X的X→X）。"""
    t = _SEG_PREFIX_RE.sub("", str(text or "").strip())
    t = _DUP_WORD_RE.sub(r"\1", t)
    return t.strip()


# 程序兜底 shot 映射：cut.size（分镜 skill 契约枚举）→ 英文景别
# （此前恒 medium shot 属假数据——wide/特写段全被写成中景，构图门形同虚设）
_SIZE_SHOT = {"extreme-wide": "extreme wide establishing shot", "wide": "wide shot",
              "medium": "medium shot", "close": "close-up",
              "extreme-close": "extreme close-up"}

# 出图提示词模板（全局可编辑；INPUT 数据块由程序拼装追加在模板之后）
GRID_TEMPLATE_DEFAULT = """ADAPTIVE CINEMATIC STORYBOARD GRID — SINGLE IMAGE GENERATION

## TASK
Create one unannotated cinematic visual storyboard grid as a single finished image. "Contact sheet" wording never appears on the canvas — this is a pure visual storyboard, not a production annotation board.
The input describes one video segment with a total runtime of no more than 15 seconds.
Generate ONE complete storyboard grid image containing the planned number of sequential storyboard panels.
The panel plan supplied in the INPUT section is the directorial authority: render its panels in order, one panel each.
A simple scene may need only a few panels; a complex action sequence needs more. Use the minimum number of panels required to communicate the complete visual sequence clearly.

## CHARACTER INSTANCE AND COVERAGE RULES

Every panel depicts one frozen moment in time. A named character appears at most ONCE within any individual panel. The same character may appear again in a later panel as the same continuous person, but never twice in one panel: no cloned, mirrored, duplicated, ghosted or split-pose character compositions, and no character placed opposite their own duplicate to imitate a dialogue or reverse shot.
Environmental insert panels (wind, falling petals, leaves, objects) contain no people when no character is listed for that frame — never add a character to fill a panel.
A dialogue reverse shot is used only when two distinct participants are established in the same physical conversation space and the panel plan lists both. A single-character scene uses single-character performance views, environmental inserts, point-of-view compositions or motivated viewpoint changes instead of shot-reverse-shot coverage. A telephone conversation between separate locations remains a cross-cut between independent spaces; do not invent an unplanned remote participant.
Camera movement (tracking, push-in, arc) is represented by ONE selected static composition per panel — never as multiple copies of a character or a motion trail. A hard cut is represented by a genuinely different next composition, not by a visible cut symbol.

## 1. DIRECTORIAL ANALYSIS BEFORE COMPOSITION
Interpret the segment as a director planning a real film sequence: opening visual state, main actions and their physical progression, meaningful changes in body position and movement direction, camera movement / distance / viewpoint changes, important cuts, inserts and reaction shots, and the final visual state for continuity with the next segment.
Select panels based on meaningful visual changes, not equal time intervals. Every panel must communicate a distinct piece of visual information. Do not create redundant panels with nearly identical compositions.

## 2. SPATIAL BLOCKING AND DIRECTORIAL COVERAGE — MANDATORY
Before composing any panel, design the physical staging of the scene as a film director. The INPUT panel plan's blocking, camera and coverage fields are the directorial authority: render them faithfully, do not invent your own staging.
SCENE GEOGRAPHY AND BLOCKING: every panel must show an intentional spatial relationship between characters, props and environment — who stands where (foreground / midground / background, left / center / right third), facing which direction, looking at what, moving from where to where. Props named in the panel plan (phones, cups, letters) must actually appear in the panels and be used by the right character with the right hand.
SCREEN DIRECTION AND EYELINE CONTINUITY: preserve screen direction and matching eyelines across connected shots on the same axis; do not reverse left-right positions arbitrarily. For telephone conversations between separate locations, treat them as cross-cutting between two independent spaces — keep each location's own geography and eyeline direction, and never invent a shared physical axis between remote callers.
DIALOGUE COVERAGE: when the plan alternates speaker / reverse / reaction panels, render a genuine coverage pattern — establishing or master, speaker shot, reverse or over-the-shoulder perspective, reaction close-up for listening, hesitation or emotion, return to the speaker on a new beat. Never render a dialogue exchange as repeated identical portraits of alternating characters; adjacent panels must differ in directorial function, not merely in camera distance.
CAMERA PLACEMENT AND MOVEMENT: the plan's camera field is binding — locked framing stays still; slow push-in shows a progression of the same setup growing closer across continuous panels; tracking / lateral movement shows the subject or spatial reveal progressing. Every camera position must be physically plausible; no decorative angle changes.
COVERAGE FUNCTIONS: establishing = geography and placement; master = the whole action in one composition; speaker = delivering the line; reverse / over_shoulder = the opposing viewpoint; reaction = the emotional response; insert = an object, hand action or clue. Render each panel according to its declared function.

## 3. ADAPTIVE PANEL COUNT AND GRID LAYOUT
Follow the panel plan. The grid may use one or multiple rows and two to four columns; larger panels for establishing shots, reveals or climaxes; smaller panels for inserts, reactions and details.
Arrange panels in chronological reading order (left to right, top to bottom), consistent gutters, clearly separated panel boundaries, professional storyboard-sheet layout. Keep every panel large enough to read pose, action, framing and spatial arrangement.
State the grid explicitly as rows and columns in the official syntax (for example "2 rows and 3 columns" or "3×2 (rows × columns)"); describe irregular layouts directly such as "3 panels on the top row and 2 on the bottom row", and address a single panel as "row 2, column 1" when needed.
Do not force unused empty cells to complete a rectangular grid. Do not add decorative, repeated or filler panels.

## 4. CINEMATIC SHOT DESIGN
Each panel is a deliberate camera composition: establishing wides, medium / medium-close shots, close-ups and detail inserts, low or high angles, overheads, subjective viewpoints and eyeline-driven compositions, tracking / following / lateral movement, motivated cuts.
Show both the subject's movement and the camera's relationship to that movement. For a continuous take show the progression of the same camera setup rather than inventing unrelated angles; for a hard cut create a genuinely new composition.

## 5. CHARACTER ACTION AND PHYSICAL CONTINUITY
The same character must remain visually consistent across all panels: facial identity, hairstyle, costume structure and colors, body proportions, distinctive features and established props.
Depict physically plausible motion with connected body mechanics (feet and ground contact, weight transfer, pelvis and torso, shoulders and arms, hands). A character must not teleport, change costume, duplicate props or switch handedness between panels. Maintain coherent spatial relationships between characters, objects and environment.

## 6. PROJECT VISUAL STYLE LOCK
The supplied project visual style text is the mandatory rendering authority. All panels share one consistent visual language: rendering style, anatomy and facial realism, material response, lighting logic, color grading, environmental design.
Character references define identity and design; scene references define the environment; the style text defines the rendering language. Do not let one panel become cartoon while another becomes photorealistic.

## 7. PANEL COMPOSITION
Each panel must look like a real film frame, not an infographic. Use the composition and aspect ratio of the intended final video format. Keep faces, hands, body movement and spatial relationships readable; use foreground, middle ground and background deliberately.
Avoid identical camera placement across every panel unless the scene intentionally uses a locked camera. Avoid excessive empty space, distorted anatomy and unreadable miniature figures.

## 8. TEMPORAL AND EDITING LOGIC
The panels must communicate: opening state, action development, key visual beats, ending state — chronologically coherent with the supplied timeline.
Do not add events absent from the screenplay; do not invent characters, props, locations or interactions; do not silently remove important story actions. A hard cut is a real editorial transition shown as a genuinely new composition; a continuous take stays one camera setup.

## 9. OUTPUT FORMAT
Produce exactly one complete image: a clean professional multi-panel cinematic storyboard sheet with clear panel separation, consistent rendering, readable actions, deliberate camera compositions and natural chronological flow.
Do not place paragraphs, dialogue, subtitles, speech bubbles, logos, watermarks, UI elements or decorative typography inside the panels. Do not render fake timestamps or long textual shot descriptions.
The image contains no text, letters, numbers, labels or captions — no Chinese characters, Latin letters, numerals or pseudo-glyphs anywhere on the canvas. Do not add panel numbers, shot labels, FRONT / SIDE / BACK markers, timestamps, subtitles, speech bubbles, logos, watermarks, UI elements or decorative typography in any panel or margin.
The final image is a visual storyboard reference; exact timing and shot metadata stay in the structured storyboard data managed by the production pipeline.
Everything under "## INPUT" (section headers, PANEL PLAN numbering, time ranges, field labels, the word "Panel") is production metadata for you to follow — it is NEVER part of the picture and must never be rendered, quoted, or hinted at inside the image.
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
            h.update(str(c.get("frameBrief") or c.get("frame")).encode("utf-8"))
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
    """程序兜底规划：cuts 直转 panels（每切一格，时间累计，边界沿用切 boundary）。
    景别由 cut.size 官方枚举映射（不再恒 medium shot）；composition 透传分镜
    声明；action 过 clean_cut_text 清洗（剥景别前缀/修重复词）。"""
    panels, t = [], 0.0
    for c in seg.get("cuts", []):
        if not isinstance(c, dict):
            continue
        dur = float(c.get("seconds") or 0)
        size = str(c.get("size") or "").strip().lower()
        panels.append({"t0": round(t, 2), "t1": round(t + dur, 2),
                       "shot": _SIZE_SHOT.get(size, "medium shot"),
                       "action": clean_cut_text(str(c.get("frameBrief") or c.get("frame") or c.get("action") or "")),
                       "characters": [str(x) for x in (c.get("characters") or [])],
                       "props": [str(x) for x in (c.get("props") or [])],
                       "composition": composition_en(c.get("composition")),
                       "transition": str(c.get("boundary") or "hard_cut")})
        t += dur
    return panels


# ---------------------------------------------------------------- LLM 规划

_SEG_SYSTEM = (
    "你是短剧导演，为一段不超过 15 秒的分镜剧情做镜头规划（Adaptive Storyboard Grid）。"
    "把剧情切分成有意义镜头状态序列（panel）：按剧情节拍与剪辑节奏决定格数——"
    "简单对白戏 2~4 格，动作/追逐/多硬切戏可到 6~8 格；一格 = 一个有意义的镜头状态，"
    "不是固定一秒。先设计场面调度再选机位：每个角色的站位/前景中后景层次/朝向/视线目标/"
    "走位起止必须明确；相关镜头保持银幕方向与视线连续（同轴），不许左右乱跳。"
    "对白戏要有真正的镜头覆盖设计——establishing/master → speaker → reverse/reaction → "
    "回切 speaker，按需要取舍，禁止把对话拍成两张同构图人物像轮流念稿；"
    "跨空间电话戏 = 两个独立空间的交叉剪辑（各保各的空间地理与视线方向），"
    "绝不虚构共同物理轴线。运镜是独立导演决策：每格给 camera movement "
    "(static / slow_push_in / pull_back / pan / tilt / tracking / lateral / handheld)，"
    "有叙事动机才动，静止也是选择。"
    "为每格给出：真实时间范围 t0/t1（秒，连续不重叠，覆盖全段，末格收在段末）、"
    "景别 shot（establishing wide / medium / medium-close / close-up / "
    "extreme close-up / overhead...）、画面动作 action（具体可视化描述）、出场角色 "
    "characters（用给定角色名）、入镜道具 props（用给定道具名，画面必需才列——"
    "剧情出现的手机/杯子等关键道具必须入镜并写进 blocking）、"
    "构图 composition（机位/视角/景深/主体位置）、与上一格的剪辑关系 transition"
    "（hard_cut=真剪辑换构图 / continuous=同一镜头的进程）、"
    "镜头功能 coverage（establishing / master / two_shot / speaker / reverse / "
    "reaction / insert / over_shoulder / moving）、"
    "调度 blocking（每角色一行：screen_position（left_third/center/right_third/"
    "foreground/midground/background）+ facing（朝向什么）+ eyeline（看什么）+ "
    "movement（从哪到哪）；道具给 position）、"
    "运镜 camera（movement + movement_direction，必要时 height）。"
    "相邻格景别与构图必须至少一项不同；不遗漏剧情关键动作；"
    "每格的导演功能（coverage）必须与相邻格不同，不许只是同一个人的重复肖像。"
    "2026-12-01 替罪羊2 审计硬规则：①panel 的 action/composition 一律**英文**"
    "（最终出图提示词单语言；中文会被图片模型画成伪文字）；②台词拍不把台词文本当"
    "action——转译成可见表演（口型/手势/表情/持机姿态），台词归视频提示词；"
    "③纯环境空镜拍（风、落叶、物件）characters 留空数组、不挂人物；"
    "④景别必须与内容匹配：表情/手部细节=close-up，环境交代=wide，禁错位。"
    "⑤**每格人物实例数≤1**：同格禁同一角色多姿势/镜像/分身/残影；不同格可连续出现。"
    "⑥正反打/过肩只在**两个不同角色同处一个物理对话空间**时启用；电话戏=两独立空间"
    "交叉剪辑，另一端人物只有剧本明确要求入画才可画，禁虚构第二人。"
    "⑦props 只列**人物手持/操作的剧情道具**（手机/洒水壶/皮箱），花丛/藤萝/墙等"
    "环境元素不进 props（归场景描述）；石桌等固定物件也不算手持道具。"
    '只输出 JSON：{"panels":[{"t0":0,"t1":3.2,"shot":"...","action":"...",'
    '"characters":["..."],"props":["..."],"composition":"...","transition":"hard_cut",'
    '"coverage":"establishing","blocking":{"陈清":"left_third midground, facing stone '
    'table, eyeline phone, walks from rose bed to table","手机":"stone_table foreground"},'
    '"camera":{"movement":"slow_push_in","movement_direction":"toward character"}}]}'
)


def _plan_one_seg(root: Path, seg: dict, provider: dict | None) -> dict:
    """单段规划：LLM（→过门重试一次）→ 程序兜底。返回 gridPlan dict。"""
    seconds = sum(float(c.get("seconds") or 0) for c in seg.get("cuts", [])
                  if isinstance(c, dict))
    screenplay = "\n".join(
        f"[{i:02d}] ({float(c.get('seconds') or 0):g}s, {str(c.get('boundary') or 'hard_cut')}) "
        f"{clean_cut_text(c.get('frame') or c.get('action') or '')}"
        for i, c in enumerate(seg.get("cuts", [])) if isinstance(c, dict))
    # 段级 characters 缺失（旧项目分镜契约无段级声明）→ cuts 并集回填，
    # 规划 LLM 才知道这段有谁出场（否则 panel 人物列全是猜）
    seg_chars = [str(x) for x in (seg.get("characters") or []) if str(x).strip()]
    if not seg_chars:
        for c in seg.get("cuts", []):
            if not isinstance(c, dict):
                continue
            for ch in (c.get("characters") or []):
                ch = str(ch).strip()
                if ch and ch not in seg_chars:
                    seg_chars.append(ch)
    seg_props = [str(x) for x in (seg.get("props") or []) if str(x).strip()]
    user = json.dumps({
        "segment_id": seg.get("id"), "duration_seconds": seconds,
        "screenplay_cuts": screenplay,
        "characters": seg_chars,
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
