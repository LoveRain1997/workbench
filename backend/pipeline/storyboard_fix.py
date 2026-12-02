# -*- coding: utf-8 -*-
"""storyboard 分镜阶段（固化管线）：seed → LLM 切镜填充 → 程序拼 H3 → repair_loop → export。

分工沿 shuohao.py 定调：结构/语法由 novel-storyboard.mjs 说了算，本层只编排；
LLM 只在 JSON 契约内填内容（切镜字段 + 段级 blocking/soundscape/music + 每切英文画面描述 desc）。

填充的批次粒度：**逐集编排、按节拍区间分批调用**——一集全字段产出 10+ 段 × 每切 ~300 token，
一次产出会撞 max_tokens 上限且 GLM 思考阶段实测 ~216s/段起；按 45 秒节拍预算分批后
每批只需 3-5 段（数十秒级）。段号、h3 拼装、质量门、export 仍以集为单位，分批边界只落在整拍上。

**h3Prompt 结构（Rev.3.0 官方 Full-reference 模板，用户 2026-11-19 定稿）**：

    参考声明行（程序生成）：
      Reference images for the target video — character appearance and spatial layout MUST
      follow the matching design sheet below; Picture 1: scene design sheet of {场景} …;
      Picture 2: character design sheet of {主角} …
      （**Picture 1 = 场景锚点，Picture 2.. = 人物锚点（主角在前）**——编号与引擎注入张量
        顺序严格一致；不再使用官方 per-cut 图钉对齐行——两模式下无每切图）
    subject_definitions:（程序生成，锚定语义固定）
      <Subject 1> 场景环境（<Picture 1>）持续锚定；<Subject 2..> 人物（<Picture 2..>）身份锚定
    summary: [reference generation]（+续接段 [reference generation + video continuation] 块）
    retention_analysis: 各 <Subject N> fully_preserved
    detailed_description: [Shot 1] 无时间戳；[Shot k≥2] At 00:XX.XXX, the camera cuts to: …
      （**H3 在单段 15s 内按时间轴完成切镜**；台词 <Subject k> (Sx), speaking in …, says:
      <d>[Chinese] 台词逐字</d>——(Sx) 为段内说话人稳定 ID）
    overall_soundscape:（英文）／non_diegetic_music:（无配乐写 N/A）

程序逐字拼装（h3-structure 门对账）；修复轮之后**重拼**（结构说了算）。真实 GPU 多段续接
全链验收仍待完成（单镜已验证）。
"""

import json
import logging
import math
import re
import sys
from contextlib import contextmanager
from pathlib import Path

_BACKEND = Path(__file__).resolve().parents[1]          # 允许 python pipeline/storyboard_fix.py 直跑
if str(_BACKEND) not in sys.path:
    sys.path.insert(0, str(_BACKEND))

from pipeline import shuohao
from llm import client as llm_client
from robust import jobs

# 分镜填充是本管线最大的单次 JSON 产出（45 秒节拍一批 ≈ 4-5 段全字段）。GLM（glm-5.3-flash，
# 思考模型）实测：同一填充请求思考阶段首字节 ~216s，关思考后 22s——不关思考一集根本跑不完，
# 且一集全字段产出 ~20k token 会撞 max_tokens 上限。llm client 不透传 extra body 字段，
# 需要进程内给 GLM 在线调用注入 thinking=disabled（llama_cpp 本地路径不经 _post_json，不受影响）。
#
# 全局状态泄漏修复（项目化审计）：原实现 import 即永久改写 llm_client._post_json /
# DEFAULT_TIMEOUT——首次跑过 storyboard 后，其他阶段/其他项目的 LLM 调用全被外溢
# （thinking 关闭 + 超时 1500s）。现改为**阶段作用域**：thinking_disabled() 上下文内
# 生效，退出必还原（并发窗口内其他线程短暂共享该开关，属可接受残留，见审计报告）。
_orig_post_json = llm_client._post_json
_orig_default_timeout = llm_client.DEFAULT_TIMEOUT


def _is_local_llm(url: str) -> bool:
    """本地 llama-server（llama.cpp/Basalt）端点判定——它不认 GLM 的 thinking 字段。"""
    u = str(url or "")
    return "127.0.0.1" in u or "localhost" in u


@contextmanager
def thinking_disabled():
    """storyboard 阶段作用域：拉长超时；推理控制已移交统一策略系统（llm/reasoning.py
    Rev.1.0）——**不再 monkeypatch _post_json 关思考**（旧实现覆盖不了 OpenAI SDK
    主路径，且会与任务级推理档位互相打架）。函数名保留兼容既有调用点，
    现在语义是「长推理预算上下文」：思维链开足时单次调用可达 10+ 分钟。"""
    llm_client.DEFAULT_TIMEOUT = max(_orig_default_timeout, 2400)
    try:
        yield
    finally:
        llm_client.DEFAULT_TIMEOUT = _orig_default_timeout


log = logging.getLogger("workbench.storyboard_fix")

PASSES = ["storyboard-pass.md", "shot-writing.md", "frame.md",
          # director-assistant V2 方法论（电影语法/节奏运镜/连续性台账/场景模板）
          "director-assistant/film-grammar.md",
          "director-assistant/rhythm-camera.md",
          "director-assistant/continuity-ledger.md",
          "director-assistant/scene-playbooks.md"]

SB_PARAMS = {"maxSegmentSeconds": 15, "minCutSeconds": 2, "maxCutSeconds": 5,
             "maxOnScreen": 3, "tolerance": 0.15}

# ---- H3 en 骨架 token（Rev.3.0 官方 Full-reference 六段结构）----
# 用户 2026-11-19 定稿（覆盖官方 per-cut 图钉对齐行——两模式下无每切图）：
# Picture 1 = 场景锚点，Picture 2.. = 人物锚点（主角在前）；Subject 持续锚定；
# [Shot k] 时间点切镜由 H3 在单段 15s 内完成；段间连续性 = 上段尾 22 帧 AddGuide。
# 官方六段：subject_definitions（程序）→ summary → retention_analysis →
#           detailed_description → overall_soundscape → non_diegetic_music
H3_REF_HEAD = ("Reference images for the target video — "
               "character appearance and spatial layout MUST follow the matching design sheet below; ")
H3_FIELD_SUBJECTS = "subject_definitions:"
H3_FIELD_SUMMARY = "summary:"
H3_FIELD_RETENTION = "retention_analysis:"
H3_FIELD_DESC = "detailed_description:"
H3_FIELD_SOUND = "overall_soundscape:"
H3_FIELD_MUSIC = "non_diegetic_music:"
H3_CONTINUATION = ("[reference generation + video continuation]\n"
                   "This segment continues directly from the preceding segment. "
                   "The opening action begins from the exact motion state, body posture, "
                   "hand position, movement direction, and spatial relationship established "
                   "at the end of the preceding segment. Carry over the preceding segment's "
                   "residual emotional state as well: its intensity, breathing, vocal texture, "
                   "gaze direction, and the aftereffect of the last spoken line — play that "
                   "residue for the first one to two seconds before advancing this segment's "
                   "new goal; do not reset to a neutral expression or a fresh start. Preserve "
                   "the same character identity and the same environment. Continue the action "
                   "naturally without restarting, repeating the opening action, resetting the "
                   "character's pose, or changing the established scene.")

# Rev.3.1：景别英文短语（与 novel-storyboard.mjs SHOT_SIZES[*].phrase 逐字一致——对齐哨兵测试锁定）
SHOT_SIZE_EN = {"extreme-wide": "Extreme wide shot", "wide": "Wide shot",
                "medium": "Medium shot", "close": "Close-up", "extreme-close": "Extreme close-up"}


def grid_ref_name(root, seg) -> str | None:
    """段 → 宫格图作为视频参考的声明名（seg.gridUse=True 且宫格图现存 → 段 id）。

    2026-12-01 用户定案「分镜宫格图有时只是参考」：分镜宫格图不强制进视频参考——
    按段 gridUse 开关决定；注入殿后（场景→人物→风格→宫格），声明行同步编号。"""
    try:
        f = str(seg.get("gridImage") or "")
        if f and bool(seg.get("gridUse")) and (Path(root) / f).is_file():
            return str(seg.get("id") or "")
    except Exception:                                      # noqa: BLE001
        pass
    return None


def h3_reference_line(scene_names: list, char_names: list,
                      style_names: list | None = None,
                      grid_name: str | None = None) -> str:
    """参考声明行：Picture 编号 ↔ 场景/人物/风格三层权威。

    编号规则与引擎张量顺序严格一致（Ref2VA 分支）：
    Picture 1..k = 场景设定图（场景锚点在前）；
    Picture k+1..N = 人物设定图（主角在前）；
    Picture N+1.. = 风格参考图（style_names 存在时——attribute transfer only，
    只转处理方式不转内容；编号=注入位次末尾，与 ref_roles.attach_style_slots 同源）。
    编号 = 现存文件注入位次。scene_names/char_names/style_names 全部按注入顺序编号。
    """
    items = []
    n = 0
    for name in scene_names:
        n += 1
        items.append(f"Picture {n}: scene design sheet of {name} "
                     f"(spatial layout and props follow this sheet)")
    for name in char_names:
        n += 1
        items.append(f"Picture {n}: character design sheet of {name} "
                     f"(character appearance follows this sheet)")
    for name in (style_names or []):
        n += 1
        items.append(f"Picture {n}: visual-style reference of {name} (attribute transfer only — "
                     f"transfer its artistic direction, cinematography, color palette, lighting "
                     f"logic, material rendering and mood; it must NOT contribute any recognizable "
                     f"person, face, hairstyle, wardrobe, object, architecture, composition, "
                     f"camera angle, pose or action)")
    if grid_name:
        n += 1
        items.append(f"Picture {n}: storyboard composition reference of segment {grid_name} "
                     f"(panel composition, character staging and spatial relationships follow this sheet)")
    if not items:
        # 无任何参考图（设定图未生成）时的诚实降级——锚定语义由 subject_definitions 承担
        return ("Reference images for the target video — no reference images are attached to "
                "this segment; character appearance and the environment follow the design "
                "sheets defined in subject_definitions.")
    return H3_REF_HEAD + "; ".join(items) + "."

FILL_CONTRACT = """{"segments":[            // 按剧情顺序排列；段不跨场次；每段总秒数 ≤ 15
  "sceneIndex": 1,
  "blocking": "中文·必填：该段开场一瞬谁在画面左/右、面朝哪、相距多远（步数/厘米）——整段的空间地基",
  "soundscape": "中文：环境声/动作声/非语言人声，不复述台词，不写 <>",
  "music": "中文：配乐器乐与速度，不写括号；没有配乐给空字符串",
  "soundscapeEn": "English 1-4 sentences: same ambience/action/non-verbal sounds; never quote lines",
  "musicEn": "English 1-3 sentences (instruments + tempo), or N/A",
  "cuts":[                    // 本次任务区间内的每一拍被各切按顺序连续认领：不重不漏
    {"beats": [1,4],           // 认领该场第几拍到第几拍（含两端，整数，单拍给 [n,n]）；必须落在本次任务的 claimRange 内且属于 sceneIndex 那场
     "seconds": 4.5,           // = 认领节拍秒数之和（beats 每拍有 seconds），下限 2 上限 5；装不下就拆切
     "size": "medium",         // extreme-wide|wide|medium|close|extreme-close
     "camera": "Push In",      // H3 官方词表原样：Static Shot|Push In|Pull Out|Zoom In|Zoom Out|Pan Left|Pan Right|Truck Left|Truck Right|Tilt Up|Tilt Down|Pedestal Up|Pedestal Down|Arc Shot|Tracking Shot|Shake Slightly|Shake Strongly|POV|Roll Clockwise|Roll Counterclockwise
     "characters": ["C01"],    // 只能是该场 characters 里的编号；空镜给空数组；同框 >3 人必须给 note
     "props": ["P01"],         // 只能是该场 props 里的编号；没有给空数组
     "frame": "中文分镜图提示词：直呼角色名（名字指向其设定图），必须含与 size 对应的景别中文词（大远景/全景/中景/特写/大特写），写主体、此刻位置状态（已上船/在舱内…）、动作瞬间、光线氛围",
     "shot": "中文镜头正文：通用身份（禁角色名，名字只许在台词里），禁时间秒数/镜头编号/图片引用/{}<>（）()符号；一切一个运镜写成自然的动作句，动作要在这几秒内做得完",
     "lens": "50mm 标准，中浅景深",
     "cameraPosition": "年轻女子 + 背后平视跟随",
     "composition": "中心构图",
     "eyeline": "前方雾中",
     "focus": "锁定年轻女子背影与怀中皮箱",
     "stability": "stable",     // stable|slight-shake|handheld
     "sfx": "",                 // 可选：这一镜自己的音效，没有给空字符串
     "lighting": "",            // 可选：这一镜特有的光影，没有给空字符串
     "note": "",                // 仅当单切同框 >3 人时必填：中文拆解说明
     "desc": "ENGLISH one paragraph for H3 [Shot k], written as six beats in this order — "
             "(1) CAMERA PLACEMENT: where the camera physically is (height + side + distance from subject); "
             "(2) BLOCKING: who stands where in the frame relative to the scene's fixed anchors; "
             "(3) ACTION: what the subject does during these seconds, including the action's RESULT or "
             "end state (a grip, a turn, a frozen pose), not just the motion; "
             "(4) CAMERA MOVE: weave THIS cut's official camera term into the action as one natural "
             "sentence, used exactly once; do not combine contradictory camera behaviors; "
             "(5) HANDOFF: non-final cuts end with one clause handing state to the next shot — the body "
             "part / held object / gaze direction the following cut continues from; vary the phrasing, "
             "never reuse a fixed formula; "
             "(6) SPEECH INTRO: if this cut claims line beats, after the handoff clause END with an "
             "English speech intro of the speaker — generic identity only (an old ferryman, never a "
             "name), age/build/clothes/voice/tone, stable (S1)/(S2) tags across the segment, ending "
             "with ':' — the program appends the verbatim lines in <d>[Chinese]…</d>; if the speaker "
             "is VO write 'says in an off-screen voiceover … while their lips remain completely "
             "closed'; cuts without dialogue simply end after the handoff. Length follows physical "
             "complexity (guidance, not a gate): plain everyday action 35-55 words; standard "
             "multi-character cut 45-75 words; complex multi-subject or action-heavy cut 65-95 words — "
             "plain stays plain, complex earns words. If a claimed beat carries delivery cues (visible "
             "gestures / vocal attack), the speech intro and action must reflect them in English — but "
             "delivery authorizes HOW the line is performed, never NEW story actions (no smashing, "
             "stomping, jumping that the script doesn't have). NO character names, NO dialogue text, "
             "NO newlines, no [Shot k] markers, no art-style words"}
  ]}]}

硬规则（validate 逐条对账，违规会喂回来修复）：本次任务 claimRange 内的节拍被恰好一个分镜认领、
按顺序、连续，不得认领区间外的拍（coverage）；认领节拍的台词秒数 ≤ 该切 seconds（dialogue-fit）；
**cut.seconds 由程序按认领节拍秒数之和权威重算（你填的值仅作草稿）——单个完整台词拍独立成切
时保留原值（可 <2 如 0.4s、可 >5 如 7.6s；<1s 仅 advisory 提示 H3 执行风险，不拦截），
多拍切必须 2–5，装不下就拆切**；
每段 Σseconds ≤ 15（segment-cap）；段号由程序生成不用你管；
不新增剧本没有的人物/道具/动作/可见文字；不写画风句（desc 与 frame 都不写画风）；
desc/soundscapeEn/musicEn 全英文且禁角色名；frame/shot/blocking/soundscape/music 用中文。"""


# ---------------------------------------------------------------- 确定性小工具

def _r1(n: float) -> float:
    """对齐 .mjs 的 r1 = Math.round(n*10)/10（正数半升进位）。"""
    return math.floor(n * 10 + 0.5) / 10


def cut_starts(cuts: list[dict]) -> list[float]:
    """段内切点时刻表 [0, c1, c1+c2, …]（不含结尾）——.mjs cutStarts()。"""
    starts: list[float] = []
    t = 0.0
    for c in cuts:
        starts.append(_r1(t))
        t += float(c.get("seconds") or 0)
    return starts


def h3_cut_time(t: float) -> str:
    """[Shot k] 切点时刻 00:03.000（分:秒.毫秒）——.mjs h3CutTime()。"""
    m = int(t // 60)
    s = int(t % 60)
    ms = int(math.floor((t - math.floor(t)) * 1000 + 0.5))
    return f"{m:02d}:{s:02d}.{ms:03d}"


# Rev.3.0 废弃：per-cut 对齐指令行（Picture k (from Shot k) aligns with…）随首帧图钉链退役；
# 参考声明统一由 h3_reference_line 承担（场景锚点在前/人物在后，与注入张量同源）。


def _clean_desc(text) -> str:
    """LLM 的英文画面描述清理：压平成一行、去掉不该由它写的 H3 标记。"""
    d = re.sub(r"<d>[\s\S]*?</d>", " ", str(text or ""))
    d = re.sub(r"</?d>", " ", d)
    d = re.sub(r"\[\s*(?:Shot|镜头)\s*\d+\s*\]", " ", d, flags=re.IGNORECASE)
    # 旧契约零信息模板句（2026-11-30 替罪羊旧导入包实测）：剥掉后剩下的才是真实画面
    d = _LEGACY_FILLER_RE.sub(" ", d)
    d = re.sub(r"\s+", " ", d).strip()
    # 清洗残留的孤立标点（; . / : , 叠连）
    d = re.sub(r"\s*([;:,])\s*(?=[;:.]|$)", " ", d)
    d = re.sub(r"\s+\.", ".", d)
    d = re.sub(r"\s{2,}", " ", d).strip().strip('"“”').lstrip(" :：;,.")
    return d.rstrip(".")


# ---------------------------------------------------------------- LLM 填充 → 归一化

def _scene_chunks(scene: dict, max_seconds: float = 45.0) -> list[tuple[int, int]]:
    """把一场的节拍按秒数预算切成 LLM 填充批次（整拍边界，不拆拍）。

    一集一次填充实测在 GLM 上超时（产出 10+ 段全字段），按 45 秒节拍预算分批，
    每批 3-5 段——批次边界只落在整拍上，段号与质量门仍按集收口。
    """
    beats = scene.get("beats") or []
    chunks: list[tuple[int, int]] = []
    start, acc = 0, 0.0
    for i, b in enumerate(beats):
        acc += float(b.get("seconds") or 0)
        if acc >= max_seconds and i + 1 < len(beats):
            chunks.append((start + 1, i + 1))
            start, acc = i + 1, 0.0
    chunks.append((start + 1, len(beats)))
    return [c for c in chunks if c[0] <= c[1]]


def _script_scene(script_ep: dict, scene_index: int) -> dict:
    """剧本该集第 sceneIndex 场原文（flow 带 delivery 语气，供 desc 的说话人音色参考）。"""
    scenes = script_ep.get("scenes") or []
    return scenes[scene_index - 1] if 1 <= scene_index <= len(scenes) else {}


def _normalize_fill(ep: int, raw: dict, seed_ep: dict) -> list[dict]:
    """LLM 一集的填充 → 段结构：程序连段号、裁剪可选字段；h3Prompt 之后再拼。"""
    if isinstance(raw, list):
        raw = {"segments": raw}
    segs: list[dict] = []
    n = 0
    # G4-1 权威秒数源：seed 节拍表（mjs expandScript 输出；Python 不复算 CPS）
    seed_beats: dict[int, dict[int, float]] = {}
    for sc in (seed_ep or {}).get("seedScenes", []):
        try:
            idx = int(sc.get("sceneIndex") or 0)
        except (TypeError, ValueError):
            continue
        seed_beats[idx] = {int(b["n"]): float(b["seconds"]) for b in sc.get("beats", [])
                           if isinstance(b, dict) and b.get("n") is not None
                           and isinstance(b.get("seconds"), (int, float))}
    for rs in raw.get("segments") or []:
        try:
            scene_index = int(rs.get("sceneIndex"))
        except (TypeError, ValueError):
            log.warning("E%02d 有一段缺合法 sceneIndex，跳过（coverage 门会兜底）", ep)
            continue
        cuts: list[dict] = []
        for rc in rs.get("cuts") or []:
            try:
                nums = [int(x) for x in (rc.get("beats") or [])]
            except (TypeError, ValueError):
                nums = []
            if not nums:
                log.warning("E%02d 有一切缺合法 beats，跳过（coverage 门会兜底）", ep)
                continue
            beats = [min(nums), max(nums)]      # LLM 可能给 [起, 止] 也可能给逐拍列表，归一成闭区间
            try:
                seconds = _r1(float(rc.get("seconds") or 0))
            except (TypeError, ValueError):
                seconds = 0.0
            # G4-1 权威重算：cut.seconds = Σ认领节拍秒数（seed 缺失/缺拍时回落声明值——诚实降级）。
            # 单台词拍保留原值（可 <2 或 >5，cutLen 门有对应例外）；多拍切超 5s 由 coverage/门回传拆切。
            bm = seed_beats.get(int(rs.get("sceneIndex") or 0)) if seed_beats else None
            if bm and all(m in bm for m in range(beats[0], beats[1] + 1)):
                seconds = _r1(sum(bm[m] for m in range(beats[0], beats[1] + 1)))
            cut: dict = {"beats": beats, "seconds": seconds,
                         "size": str(rc.get("size") or "").strip(),
                         "camera": str(rc.get("camera") or "").strip(),
                         "characters": [str(c).strip() for c in (rc.get("characters") or [])],
                         "frame": str(rc.get("frameBrief") or rc.get("frame") or "").strip(),
                         "shot": str(rc.get("shot") or "").strip()}
            for f in ("lens", "cameraPosition", "composition", "eyeline", "focus", "stability"):
                cut[f] = str(rc.get(f) or "").strip()
            if [str(p).strip() for p in (rc.get("props") or [])]:
                cut["props"] = [str(p).strip() for p in rc.get("props")]
            for opt in ("sfx", "lighting", "note"):
                v = str(rc.get(opt) or "").strip()
                if v:
                    cut[opt] = v
            desc = _clean_desc(rc.get("desc"))
            if desc:
                cut["_desc"] = desc          # 私有键：拼 h3Prompt / 修复后重拼用，落盘前剥掉
            cuts.append(cut)
        cuts.sort(key=lambda c: c["beats"][0])
        if not cuts:
            continue
        n += 1
        seg = {"id": f"E{ep:02d}-{n:02d}", "sceneIndex": scene_index, "cuts": cuts,
               "blocking": str(rs.get("blocking") or "").strip(),
               "soundscape": str(rs.get("soundscape") or "").strip(),
               "_soundscapeEn": str(rs.get("soundscapeEn") or "").strip(),
               "_musicEn": str(rs.get("musicEn") or "").strip()}
        music = str(rs.get("music") or "").strip()
        if music:
            seg["music"] = music
        segs.append(seg)
    segs.sort(key=lambda s: s["sceneIndex"])         # 场次不回退；同场内保持 LLM 顺序
    for i, s in enumerate(segs, 1):                  # 连号必须落在最终顺序上
        s["id"] = f"E{ep:02d}-{i:02d}"
    return segs


# ---------------------------------------------------------------- h3Prompt 程序拼装

def _script_beats(script: dict, ep: int) -> dict[int, list[dict]]:
    """剧本该集各场的节拍原文（kind/text/speaker/delivery），台词逐字从这里取——与 .mjs 同源。

    Rev.3.1：透传 delivery（台词表演执行提示，剧本原字段，无漂移）；seconds 是计算字段，
    权威源 = seed（G4-1），此处**不**计算——避免 Python/MJS 双源漂移。
    """
    out: dict[int, list[dict]] = {}
    for e in script.get("episodes", []):
        if e.get("ep") != ep:
            continue
        for i, sc in enumerate(e.get("scenes", []), 1):
            out[i] = [{"kind": "line" if isinstance(b.get("line"), str) else "action",
                       "text": b.get("line") if isinstance(b.get("line"), str) else b.get("action"),
                       "speaker": b.get("speaker"),
                       "delivery": b.get("delivery") or ""}
                      for b in sc.get("flow", [])]
    return out


def _beat_range(beats) -> tuple[int, int]:
    """beats 认领区间归一：契约 [from, to]；容忍 int / 单元素 [x]（demo 骨架 / 外部导入数据）→ (x, x)。"""
    if isinstance(beats, (int, float)):
        return int(beats), int(beats)
    if isinstance(beats, (list, tuple)):
        vals = [int(b) for b in beats if isinstance(b, (int, float))]
        if len(vals) == 1:
            return vals[0], vals[0]
        if len(vals) >= 2:
            return vals[0], vals[-1]
    raise ValueError(f"cut.beats 不是合法认领区间（契约 [from,to]）：{beats!r}")


def _cut_dialogues(cut: dict, beats: list[dict]) -> list[tuple[str, str, str]]:
    """认领区间内的台词（逐字），按剧本顺序 → [(speaker, text, delivery)]（speaker 可为 VO）。

    Rev.3.1：三元组携带 delivery（表演执行提示）；delivery 只进英文 desc 的表演/引入句，
    永不进声线字段（voice.prompt 是长期身份，delivery 是本次执行——两不相混）。
    """
    from_b, to_b = _beat_range(cut.get("beats"))
    return [(b.get("speaker") or "VO", b["text"], b.get("delivery") or "")
            for b in (beats or [])[(from_b - 1):to_b] if b.get("kind") == "line" and b.get("text")]


def _attach_speakers(seg: dict, cast_by_name: dict, beats_by_scene: dict | None = None,
                     name_by_id: dict | None = None) -> None:
    """段内台词说话人 → {name, id, voicePrompt, resolved}（cast.voice 唯一声源 + 官方 (Sx) ID）。

    Rev.3.1 键修复：剧本 speaker 是 outline id（C03），cast.json 按显示名键控——
    经 name_by_id 解析显示名后查卡（旧实现按 id 查 → voice.prompt 永远 miss）。
    _speakerIds 双键（id + 显示名）；未知 speaker 记 unresolved=True（降级路径 +
    门 warning，**不 VO 化**——画面外说话 ≠ 旁白，剧作关系不得偷换）。
    """
    speakers = {}
    scene_beats = (beats_by_scene or {}).get(int(seg.get("sceneIndex") or 0), [])
    for cut in seg.get("cuts", []):
        for sp, _t, _d in _cut_dialogues(cut, scene_beats):
            if sp and sp != "VO" and sp not in speakers:
                display = (name_by_id or {}).get(sp, sp)
                card = cast_by_name.get(display) or cast_by_name.get(sp) or {}
                speakers[sp] = {"name": display, "id": sp,
                                "voicePrompt": (card.get("voice") or {}).get("prompt", ""),
                                "resolved": bool(cast_by_name.get(display) or cast_by_name.get(sp))}
    seg["_speakers"] = list(speakers.values())
    ids: dict[str, str] = {}
    for i, sp in enumerate(speakers):                 # dict 保序 = 首次出场序
        ids[sp] = f"S{i + 1}"
        ids[speakers[sp]["name"]] = f"S{i + 1}"       # 双键：id 与显示名都映射到同一 Sx
    seg["_speakerIds"] = ids


def _subject_definitions(slots: dict) -> str:
    """subject_definitions（程序段，锚定语义固定——官方 Full-reference 模板）。

    Rev.3.1 由 seg_subject_slots 驱动：Subject 1 = 场景（恒在；有图引用 Picture，无图降级为
    身份描述）；人物 Subject 2.. 按 roster 序——**Picture 编号取槽位值**（场景缺图时人物从
    Picture 1 起，修复旧 `pic = i + 2` 硬编码的编号错位）；无图人物给降级身份行（不虚构
    Picture 引用）。
    """
    out = [H3_FIELD_SUBJECTS]
    for s in slots["slots"]:
        if s["kind"] == "style":
            # 风格参考槽位（ref_roles.attribute_transfer）：只转处理方式，禁止转内容——
            # 官方 attribute-transfer 语义（风格参考与身份锚定彻底分离，防串脸串景）
            out.append(
                f"<Subject {s['subject']}> is reference image <Picture {s['picture']}> ({s['name']}) "
                "used solely as a visual-style reference. Transfer only its artistic direction, "
                "cinematography, lens character, color palette, saturation, color-temperature "
                "relationship, exposure, contrast, lighting logic, material rendering, depth of "
                "field, grain, highlight roll-off, shadow density, atmospheric perspective, and "
                "overall mood. Do not transfer any recognizable people, faces, hairstyle, wardrobe, "
                "objects, architecture, text, composition, camera angle, pose, or action from this "
                "reference. Character identity, wardrobe, the scene, blocking, and action come only "
                "from the fully preserved subjects; all shots must continuously retain this "
                "reference's visual treatment without grading or lighting-ratio jumps across cuts.")
            continue
        if s["kind"] == "grid":
            # Rev.3.2-G1：宫格图槽位（Picture 2）——镜头序列/构图/动作权威，不覆盖场景环境
            lay = s.get("layout") or "grid"
            cut_n = len(s.get("cut_ids") or [])
            out.append(
                f"<Subject G> is the storyboard contact sheet shown in <Picture {s['picture']}>: "
                f"a {lay} grid of {cut_n} panels, each panel mapping to exactly one Cut of this "
                "segment in chronological order. It is the authoritative shot-sequence reference: "
                "follow its panel order, shot composition, camera framing, character placement "
                "and visual action for every [Shot k] of the detailed description. It controls "
                "shot sequencing and framing only — it must NOT override the scene environment "
                "of <Subject 1> (architecture, layout, lighting stay as <Picture 1> defines) and "
                "must NOT change the character identity defined by the character reference "
                "pictures. The video reproduces the panel sequence as the camera cuts.")
            continue
        if s["kind"] == "scene":
            if s.get("picture"):
                out.append(
                    f"<Subject 1> is the complete scene and environment shown in <Picture {s['picture']}> ({s['name']}). "
                    "It is the persistent environment reference for the entire target video. Preserve the same "
                    "location identity, spatial layout, architectural structure, floor, walls, ceiling, doors, "
                    "windows, background surfaces, fixed furniture, visible props, object positions, materials, "
                    "dominant colors, lighting direction, brightness, exposure, shadow characteristics, and "
                    "established environmental details. The camera may change its physical position, viewing "
                    "direction, framing, and distance, but the environment itself remains the same place with "
                    "the same spatial arrangement throughout every shot.")
            else:
                out.append(
                    f"<Subject 1> is the scene and environment of this segment: {s['name']}. The environment "
                    "remains the same place with the same spatial arrangement throughout every shot.")
            continue
        main = "main" if s["subject"] == 2 else "secondary"
        if s.get("picture"):
            out.append(
                f"<Subject {s['subject']}> is the {main} character shown in <Picture {s['picture']}> ({s['name']}). It is the "
                "persistent character identity and appearance reference for the entire target video. "
                "Preserve the same individual, facial identity, facial proportions, head and body "
                "proportions, hairstyle, hair color, skin appearance, clothing, accessories, and "
                "distinctive identifying features. The character may perform different actions, "
                "expressions, gestures, and poses while remaining recognizably the same person. The "
                "reference defines identity and appearance, not a requirement to hold the original "
                "reference pose.")
        else:
            out.append(
                f"<Subject {s['subject']}> is {s['name']}, present in this segment with no reference image "
                "attached; keep this identity consistent with the other subjects throughout the segment.")
    return "\n".join(out)


def _retention_analysis(slots: dict) -> str:
    """retention_analysis（程序段：各 Subject fully_preserved——官方模板语义；slots 驱动）。

    Rev.3.2-G1：三层权威关系（P1 场景环境权威 / P2 宫格图镜头序列权威 / P3.. 人物身份权威）。
    """
    out = [H3_FIELD_RETENTION]
    for s in slots["slots"]:
        if s["kind"] == "style":
            out.append(
                f"<Subject {s['subject']}> (visual-style reference, <Picture {s['picture']}>): "
                "attribute_transfer - only its artistic direction, color system, lighting logic, "
                "material rendering, and mood are transferred; no recognizable content (people, "
                "wardrobe, objects, architecture, composition, or action) is taken from it.")
            continue
        if s["kind"] == "grid":
            out.append(
                f"<Subject G> (storyboard contact sheet, <Picture {s['picture']}>): fully_preserved - "
                "the same panel count, panel order, shot composition, camera framing and character "
                "placement are retained across every [Shot k]; the scene environment of <Subject 1> "
                "remains authoritative over the grid, and character identity of the character "
                "references remains authoritative over the panels.")
            continue
        if s["kind"] == "scene":
            detail = ("the same scene identity, architecture, spatial layout, background, fixed props, "
                      "object positions, lighting characteristics, exposure, palette, and environmental "
                      "details" if s.get("picture") else "the same scene identity and spatial arrangement")
            out.append(
                f"<Subject 1> (appears throughout the target video): fully_preserved - {detail} are retained "
                "in every shot.")
        elif s.get("picture"):
            out.append(
                f"<Subject {s['subject']}> (appears throughout the target video): fully_preserved - the same "
                f"character identity ({s['name']}), facial features, proportions, hairstyle, clothing, "
                "accessories, and distinctive appearance are retained in every shot while the character "
                "performs the newly described actions.")
        else:
            out.append(
                f"<Subject {s['subject']}> (appears throughout the target video): fully_preserved - the same "
                f"character identity ({s['name']}) is retained in every shot (no reference image attached; "
                "identity carried by the descriptions).")
    return "\n".join(out)


def _collapse_subject_dups(text: str) -> str:
    """<Subject N> 连续重复坍缩（2026-11-30 替罪羊 E01-02 实证 <Subject 2>×5）：
    拼装缺陷/旧导入数据的防御层——同一 token 连续出现只保留一处。"""
    return re.sub(r"(<Subject \d+>)(?:\s+\1)+", r"\1", str(text or ""))


def _build_h3_prompt(seg: dict, beats_by_scene: dict[int, list[dict]], root: Path | None = None,
                     only_cut: int | None = None) -> str:
    """官方 Full-reference 六段 h3Prompt（Rev.3.1，程序逐字拼装）。

    结构：参考声明行 + subject_definitions（程序）+ summary（程序/续接块）+
    retention_analysis（程序）+ detailed_description（size 短语前缀 + [Shot k] 时间点切镜 +
    (Sx) 台词）+ overall_soundscape（声线一致性行）+ non_diegetic_music。
    参考声明/Subject/Picture 编号全部由 seg_subject_slots 单源驱动（场景缺图时人物从
    Picture 1 起——修复混合降级编号错位）；cut.size 经 SHOT_SIZE_EN 程序注入（字段复活）；
    delivery 由 LLM 在 desc 内转译（程序不拼接）。
    only_cut（2026-11-29 切级生成）：非 None 时只拼该切（1-based）——refs/Subject/声线
    保持段级口径（参考图整体注入），detailed_description 单切 + 边界上下文句。
    """
    cuts = seg["cuts"]
    starts = cut_starts(cuts)
    beats = beats_by_scene.get(seg["sceneIndex"], [])

    # 参考计划（声明与注入同源；root 缺省时名字降级为段 characters）
    char_names: list = []
    scene_names: list = []
    name_by_id: dict = {}
    slots_doc: dict | None = None
    style_names: list = []
    if root is not None:
        from pipeline import h3plan as _h3plan
        scene_names, char_names, _, _ = _h3plan.seg_ref_plan(root, seg)
        name_by_id = _h3plan._name_by_id(root)
        sp_ids: list[str] = []
        for cut in cuts:
            for sp, _t, _d in _cut_dialogues(cut, beats):
                if sp and sp != "VO" and sp not in sp_ids:
                    sp_ids.append(sp)
        slots_doc = _h3plan.seg_subject_slots(root, seg, speakers=sp_ids, name_by_id=name_by_id)
        # 风格/构图参考归类（ref_roles 通用声明层）：attribute_transfer 追加槽位（Picture 末尾），
        # extraction_only 不注入、只作 referenceNotes 文字约束——三处消费方同源调用。
        from pipeline import ref_roles as _rr
        slots_doc = _rr.attach_style_slots(slots_doc, root)
        style_names = _rr.style_names_of(slots_doc)
    else:                                   # 无项目上下文：最小 slots（沿用 ref 集口径）
        slots_doc = {"slots": [{"subject": 1, "kind": "scene",
                                "name": (scene_names[0] if scene_names else (seg.get("sceneId") or "the scene")),
                                "picture": 1 if scene_names else None, "file": None}] +
                     [{"subject": i + 2, "kind": "char", "key": n, "name": n,
                       "picture": (1 + (1 if scene_names else 0) + i) if n in char_names else None,
                       "file": None, "has_image": n in char_names, "speaks": False,
                       "undeclared": False} for i, n in enumerate(char_names)],
                     "ref2v": bool(char_names or scene_names)}

    # summary（程序）：动作摘要 = 各切镜描述首句拼接
    action_bits = [c.get("_desc", "").rstrip(".") for c in cuts if c.get("_desc", "").strip()]
    action = "; ".join(action_bits[:2]) or "the scripted actions of this segment"
    summary_body = (f"[reference generation] The target video shows <Subject 2> {action} within "
                    "the persistent environment of <Subject 1>. The video uses a coherent multi-shot "
                    "sequence with consistent character identity, stable environmental continuity, "
                    "purposeful camera movement, and synchronized audiovisual events.")
    if seg.get("_continuation"):
        summary_body = H3_CONTINUATION + "\n" + summary_body

    # detailed_description：size 短语前缀 + [Shot k] 时间点切镜 + (Sx) 台词（官方稳定说话人 ID）
    subj_of: dict = {}
    for s in slots_doc["slots"]:
        if s["kind"] == "char":
            subj_of[s["name"]] = s["subject"]
            if s.get("key"):
                subj_of[s["key"]] = s["subject"]    # 剧本 speaker 用 id，声明行用显示名——双键
    fallback_subj = next((s["subject"] for s in slots_doc["slots"] if s["kind"] == "char"), 2)
    sid_map = seg.get("_speakerIds") or {}
    # 切级模式：只拼该切（1-based）——无时间点引用（独立生成无段内时间轴），带边界上下文
    sel_cuts = cuts if only_cut is None else [cuts[only_cut - 1]]
    paras = []
    for k, cut in enumerate(sel_cuts, 1):
        desc = cut.get("_desc", "")
        phrase = SHOT_SIZE_EN.get(str(cut.get("size") or "").strip())
        prefix = f"{phrase} — " if phrase else ""
        if k == 1:
            body = f"[Shot 1] {prefix}{desc}".rstrip()
        else:
            body = (f"[Shot {k}] At {h3_cut_time(starts[k - 1])}, "
                    f"the camera cuts to: {prefix}{desc}".rstrip())
        cam = cut.get("camera", "")
        if cam and cam.lower() not in body.lower():
            # camera-phrase 门要求运镜官方词落在自己 [Shot k] 段落里；程序补句插在镜头行开头
            fallback = f"The camera executes {cam}."
            if k == 1:
                body = f"[Shot 1] {prefix}{fallback} {desc}".rstrip()
            else:
                marker = "the camera cuts to:"
                i = body.index(marker) + len(marker)
                body = f"{body[:i]} {fallback}{body[i:]}"
        # 切级边界上下文（2026-11-29）：在相机兜底之后追加——不会被任何重建分支覆盖
        if only_cut is not None and only_cut > 1:
            b = str(cut.get("boundary") or "hard_cut")
            ctx = ("Continuous take from the previous shot — inherit body position, "
                   "motion trajectory and camera path seamlessly."
                   if b == "continuous_take"
                   else "The video begins with a hard cut from the previous shot.")
            body = f"[Shot 1] {ctx} " + body[len("[Shot 1] "):]
        # 稳定性枚举进正文（2026-11-30 P0-3：分镜字段有 ≠ H3 拿到——可枚举字段程序直译；
        # 自由文本字段（lens/eyeline/focus 中文原料）由分镜 LLM 在 desc 内转译，程序不机翻）
        stab = str(cut.get("stability") or "").strip().lower()
        _STAB_EN = {"stable": "The camera stays locked and stable.",
                    "slight-shake": "A slight natural camera shake keeps the framing alive.",
                    "handheld": "Handheld camera feel with subtle organic movement."}
        stab_line = _STAB_EN.get(stab)
        if stab_line and stab_line.lower() not in body.lower():
            body = f"{body} {stab_line}"
        said_subjects: set[int] = set()
        for sp, text, _delivery in _cut_dialogues(cut, beats):
            if sp == "VO":
                body += (f" The narration (VO) says in an off-screen voiceover: "
                         f"<d>[Chinese] {text}</d>")
            else:
                subj_n = subj_of.get(sp, fallback_subj)   # 未在 roster 的说话人回落主角位
                sx = sid_map.get(sp) or sid_map.get(name_by_id.get(sp, sp), "S1")
                # Subject 锚定每镜每说话人只出现一次——同切多句台词重复 token 会让模型误读
                # （2026-11-30 替罪羊 E01-02 实证：<Subject 2>×5 连续重复）
                anchor = f"<Subject {subj_n}> " if subj_n not in said_subjects else ""
                said_subjects.add(subj_n)
                body += (f" {anchor}({sx}), speaking in [stable voice identity, timbre, "
                         f"language, accent, and delivery], says: <d>[Chinese] {text}</d>")
        paras.append(body)
    ss = (seg.get("_soundscapeEn") or "N/A").strip()
    # 声音一致性（用户定稿）：段内出场角色的 voice.prompt 统一注入 soundscape——
    # 同一角色跨段同一声线，不让 LLM 自由发挥（Rev.3.1：显示名 + voice 键修复后真正生效）
    voice_lines = []
    for sp in (seg.get("_speakers") or []):
        vp = (sp.get("voicePrompt") or "").strip()
        if vp:
            voice_lines.append(f"{sp.get('name')}: {vp}")
    if voice_lines:
        ss = "Character voice consistency — " + "; ".join(voice_lines) + ". " + ss
    mu = (seg.get("_musicEn") or "N/A").strip()
    prompt_head = (h3_reference_line(scene_names, char_names, style_names,
                                     grid_name=grid_ref_name(root, seg))
                   + "\n\n" + _subject_definitions(slots_doc)
                   + f"\n\n{H3_FIELD_SUMMARY} {summary_body}"
                   + "\n\n" + _retention_analysis(slots_doc))
    # Rev.3.2-G1 + D1-#4 防呆补签：正文未引用任何 <Picture N> 且参考集存在时，
    # 在 detailed_description 开头前置槽位要点（借鉴 Director plan.py tag-reminder——
    # 槽位与文字绑定防呆，不让模型忽略参考图）
    referenced = "<Picture" in "\n".join(paras)
    tail_txt = (f"\n\n{H3_FIELD_DESC}\n" + "\n".join(paras)
                + f"\n\n{H3_FIELD_SOUND} {ss}"
                + f"\n\n{H3_FIELD_MUSIC} {mu}")
    if not referenced and slots_doc.get("ref2v"):
        first_pics = [f"<Picture {s['picture']}>" for s in slots_doc["slots"]
                      if s.get("picture") and s["kind"] in ("scene", "grid", "char")]
        if first_pics:
            tail_txt = (f"\n\n{H3_FIELD_DESC}\n"
                        + "Visual references in force: " + ", ".join(first_pics) + ".\n"
                        + "\n".join(paras)
                        + f"\n\n{H3_FIELD_SOUND} {ss}"
                        + f"\n\n{H3_FIELD_MUSIC} {mu}")
    # 画风统一锁（2026-11-29）：project.json style.anchor 存在时，程序在提示词尾部
    # 注入统一风格块——LLM 拼装规则仍禁画风词（防各镜自由发挥），统一风格由编译器
    # 单点注入（stylePromptMustBeInjectedByCompiler）；台词 <d> 块不受影响。
    style_lock = ""
    if root is not None:
        try:
            from pipeline.imgqueue import _style_anchor_text as _sat
            _anchor = (_sat(root) or "").strip()
        except Exception:                              # noqa: BLE001 —— 锚缺失不拦拼装
            _anchor = ""
        if _anchor:
            style_lock = f"\n\n[visual style lock] {_anchor}"
    prompt_full = _collapse_subject_dups(prompt_head + tail_txt + style_lock)
    if only_cut is None:
        seg["h3Prompt"] = prompt_full
    return prompt_full


def build_cut_prompt(root: Path, shot_id: str, cut_idx: int) -> str:
    """单切提示词（2026-11-29 切级生成）：段级装饰（speakers/refs/风格锁）复用，
    detailed_description 只拼该切。产物 = 程序拼装文本（不走 h3-prompt.json 落盘）。

    落盘 storyboard.json 的 cuts 没有 desc 字段（英文 desc 只存在于拼装后的
    h3-prompt.json 的 [Shot k] 段落）——_desc 从 h3-prompt.json 提取（与
    _rebuild_h3_prompts 的 _desc_from_prompt 同源）。"""
    board = None
    try:
        board = json.loads((root / "storyboard.json").read_text(encoding="utf-8"))
    except Exception as e:                                  # noqa: BLE001
        raise ValueError(f"storyboard.json 不可读：{e}")
    seg = None
    ep_no = None
    for ep in board.get("episodes", []):
        for s in ep.get("segments", []):
            if str(s.get("id")) == str(shot_id):
                seg = s
                ep_no = ep.get("ep")
                break
        if seg is not None:
            break
    if seg is None:
        raise ValueError(f"storyboard.json 里没有段 {shot_id}")
    from pipeline import h3plan as _h3p
    script = json.loads((root / "script.json").read_text(encoding="utf-8"))
    beats_by_scene = _script_beats(script, ep_no)      # 已按 sceneIndex 键控
    # 英文 desc 提取：h3-prompt.json 的该镜拼装文本（[Shot k] 段落剥离）
    from pipeline import h3prompt as _hp
    h3 = _hp.prompt_for_shot(root, shot_id) or ""
    for k, cut in enumerate(seg.get("cuts", []), 1):
        d = _desc_from_prompt(h3, k, cut) or ""
        # _desc_from_prompt 保留了拼装时注入的景别短语前缀——剥离（拼装时会再加一次）
        phrase = SHOT_SIZE_EN.get(str(cut.get("size") or "").strip())
        if phrase:
            while d.startswith(phrase + " — "):        # 历史 rebuild 可能叠了多层前缀
                d = d[len(phrase) + 3:]
        cut.setdefault("_desc", d)
        cut.setdefault("boundary", "hard_cut")
    seg["id"] = shot_id
    try:
        cast_by_name = json.loads((root / "cast.json").read_text(encoding="utf-8"))
        chars = cast_by_name.get("characters") if isinstance(cast_by_name, dict) else cast_by_name
        cast_by_name = {c.get("name"): c for c in (chars or []) if isinstance(c, dict)}
    except Exception:                                       # noqa: BLE001 —— cast 缺失降级
        cast_by_name = {}
    name_by_id = _h3p._name_by_id(root)
    _attach_speakers(seg, cast_by_name, beats_by_scene, name_by_id=name_by_id)
    seg["_continuation"] = False                            # 切级提示词不注入段级续接块
    return _build_h3_prompt(seg, beats_by_scene, root=root, only_cut=cut_idx)


# ---------------------------------------------------------------- 修复后的重拼（结构说了算）

# 旧 per-cut Picture 锚定短语（关键帧时代）已退役：导入包旧 h3Prompt 的正文
# "<Picture k>" 引用在新参考计划（Picture 1=场景、2+=人物设定图）下必然错位
# （第 3 切引用 <Picture 3> 而 Picture 3 是某人物设定图）——剥锚定短语与悬挂
# 引用，锚定语义由参考声明行 + <Subject N> 定义承载（2026-11-30 根治）。
_LEGACY_ANCHOR_RE = re.compile(
    r"(?i)(?:the\s+shot\s+anchors?\s+on|anchors?\s+(?:on|to))\s*<Picture\s*\d+>\s*:?\s*")
_LEGACY_PIC_RE = re.compile(r"(?i)\s*<Picture\s*\d+>\s*[:,]?\s*")
# 旧契约零信息模板句黑名单（2026-11-30 替罪羊旧导入包实测：每镜一句废话撑满正文）。
# 与 skill 门 H3_BANNED_PHRASES 同源——程序拼装侧同样不收。
_LEGACY_FILLER_RE = re.compile(
    r"(?i)\s*(?:holds the position and carries out the small physical action"
    r"(?:\s+from the reference frame)?"
    r"|from the reference frame"
    r"|a\s+(?:static|fixed)\s+shot\s+holds\s+the\s+frame"
    r"|the\s+(?:static|fixed)\s+camera\s+holds\s+the\s+frame)\s*")


def _strip_legacy_pic_refs(text: str) -> str:
    """剥正文里退役的 per-cut <Picture k> 锚定（保留其余内容）。"""
    t = _LEGACY_ANCHOR_RE.sub(" ", str(text or ""))
    t = _LEGACY_PIC_RE.sub(" ", t)
    return re.sub(r"\s{2,}", " ", t).strip()


def _desc_from_prompt(h3: str, k: int, cut: dict) -> str:
    """修复轮把 _desc 弄丢时的兜底：从既有 [Shot k] 段落里剥出描述正文。"""
    m = re.search(re.escape(f"[Shot {k}]") + r"([\s\S]*?)(?=\[Shot \d+\]|\Z" + rf"|{re.escape(H3_FIELD_SOUND)})", h3)
    if not m:
        return ""
    body = m.group(1)
    if k >= 2:
        body = re.sub(r"^\s*At\s+\d{2}:\d{2}\.\d{3},\s*(?:the camera cuts to\s*:?\s*)?(?:<Picture \d+>\s*:?\s*)?", "", body)
    body = re.sub(r"<d>[\s\S]*?</d>", " ", body)
    # 拼装期注入物剥离（2026-11-30 旧导入包实测：speaker 标记与景别短语是拼装时
    # 加的——留在 _desc 里会被重拼再注入一次，逐字重复）
    body = re.sub(r"\(\s*S\s*\d+\s*\)[\s\S]*$", " ", body)      # (S1) … says: 台词尾巴
    # 连续多个（历史重拼逐次注入累积）一并吃掉
    body = re.sub(r"(?i)^\s*(?:(?:extreme\s+wide|wide|medium|close-up|extreme\s+close-up)(?:\s+shot)?\s*[—-]\s*)+", " ", body)
    body = re.sub(r"\s+The camera executes [A-Za-z ]+\.\s*$", " ", body)
    body = _strip_legacy_pic_refs(body)
    return _clean_desc(body)


def _rebuild_h3_prompts(board: dict, script: dict, cast_by_name: dict | None = None,
                        root: Path | None = None) -> dict:
    """repair_loop 之后重拼 h3Prompt：修复可能改过 cuts 的秒数/节拍，提示词必须跟着结构走。

    Rev.3.1：第 2..N 段置 _continuation（summary 注入官方续接块）；参考声明/Subject/Picture
    编号由 seg_subject_slots 单源驱动（root 用于 cast/art/outline 反查 + speaker 显示名解析）。
    """
    _cast_by_name = cast_by_name or {}
    name_by_id = {}
    if root is not None:
        from pipeline import h3plan as _h3p
        name_by_id = _h3p._name_by_id(root)
    beats_cache: dict[int, dict[int, list[dict]]] = {}
    for ep in board.get("episodes", []):
        ep_no = ep.get("ep")
        for i, seg in enumerate(ep.get("segments", []), 1):
            seg["id"] = f"E{int(ep_no):02d}-{i:02d}"
            if ep_no not in beats_cache:
                beats_cache[ep_no] = _script_beats(script, ep_no)
            for k, cut in enumerate(seg.get("cuts", []), 1):
                if not str(cut.get("_desc") or "").strip():
                    cut["_desc"] = _desc_from_prompt(str(seg.get("h3Prompt") or ""), k, cut)
            _attach_speakers(seg, _cast_by_name, beats_cache[ep_no], name_by_id=name_by_id)
            seg["_continuation"] = i > 1           # 第 2..N 段 = 续接段（官方 continuation 块）
            _build_h3_prompt(seg, beats_cache[ep_no], root=root)
    return board


def _strip_private(board: dict) -> dict:
    """剥掉拼装期私有键（_desc/_soundscapeEn/_musicEn），落盘形状与 schema 对齐。"""
    for ep in board.get("episodes", []):
        for seg in ep.get("segments", []):
            seg.pop("_soundscapeEn", None)
            seg.pop("_musicEn", None)
            for cut in seg.get("cuts", []):
                cut.pop("_desc", None)
    return board


# ---------------------------------------------------------------- 阶段入口

def stage_storyboard(provider: dict, workdir: Path, script_path: Path, outline_path: Path,
                     sb_out: Path, eps: tuple | None = None, cast_path: Path | None = None) -> Path:
    """分镜阶段：seed → 逐集 LLM 切镜 → 程序拼 H3 → repair_loop → export h3pack。

    eps=(起,止) 集号闭区间（喂 seed --eps）；None = 剧本全部集。
    cast_path：cast.json 路径（供 speaker/voice 注入；缺省从 workdir 同级项目根读取）。
    过门才落盘；过门后导出 H3 投产包（manifest.json + 每段目录）。
    thinking 开关只在本阶段作用域内生效（不外溢其他阶段/其他项目）。
    """
    with thinking_disabled():
        return _stage_storyboard_impl(provider, workdir, script_path, outline_path, sb_out, eps,
                                      cast_path=cast_path)


def _stage_storyboard_impl(provider: dict, workdir: Path, script_path: Path, outline_path: Path,
                           sb_out: Path, eps: tuple | None = None,
                           cast_path: Path | None = None) -> Path:
    workdir, sb_out = Path(workdir), Path(sb_out)
    workdir.mkdir(parents=True, exist_ok=True)
    script = json.loads(Path(script_path).read_text(encoding="utf-8"))
    outline = json.loads(Path(outline_path).read_text(encoding="utf-8"))
    ep_nums = [e["ep"] for e in script.get("episodes", [])]
    lo, hi = (eps[0], eps[1]) if eps else (min(ep_nums), max(ep_nums))

    # 批次⑤修复：stage 路径的 cast 加载（此前 _cast_by_name 未定义 / cast_path 引用悬空——
    # 流水线备用入口 F821 裁决 #4/#5）。cast_path 缺省从项目根（workdir 同级）读取 cast.json。
    _cast_by_name = {}
    _cp = Path(cast_path) if cast_path else (workdir.parent / "cast.json")
    if _cp.is_file():
        _cast_by_name = {c.get("name"): c for c in
                         json.loads(_cp.read_text(encoding="utf-8")).get("characters", [])
                         if c.get("name")}
    name_by_id = {}
    _op = workdir.parent / "outline.json"
    if _op.is_file():
        name_by_id = {c.get("id"): c.get("name") for c in
                      json.loads(_op.read_text(encoding="utf-8")).get("characters", [])
                      if c.get("id")}

    # 站位走位数据（shuohao 产物，可选）：projects/<pid>/staging-blocking.txt
    # 如果存在，按 集/场 匹配传给 LLM 作空间约束（角色在场景里的位置/朝向）
    blocking_path = sb_out.parent / "staging-blocking.txt"
    staging_map = {}
    if blocking_path.is_file():
        for line in blocking_path.read_text(encoding="utf-8").splitlines():
            if "\t" not in line:
                continue
            key, _, text = line.partition("\t")
            m = re.match(r"第 (\d+) 集第 (\d+) 场", key.strip())
            if m:
                staging_map[(int(m.group(1)), int(m.group(2)))] = text.strip()
        log.info("站位走位数据加载：%d 条", len(staging_map))

    seed = json.loads(shuohao.node_call("storyboard", "seed", script_path, "--eps", f"{lo}-{hi}"))
    script_eps = {e["ep"]: e for e in script.get("episodes", [])}
    outline_eps = {e.get("ep"): e for e in outline.get("episodes", [])}
    validate_args = ["validate", "{file}", "--script", str(script_path), "--outline", str(outline_path)]

    episodes = []
    ep_seeds = seed.get("episodes", [])
    for epi, ep_seed in enumerate(ep_seeds, 1):
        ep = ep_seed["ep"]
        jobs.report("storyboard", "切镜", epi, len(ep_seeds), f"第 {ep} 集")
        s_ep = script_eps.get(ep, {})
        outline_ep = outline_eps.get(ep)
        raw_segs: list = []
        for sc in ep_seed.get("seedScenes", []):
            for bi, (from_b, to_b) in enumerate(_scene_chunks(sc), 1):
                raw_path = (workdir / f"storyboard-raw-E{int(ep):02d}"
                            f"-S{int(sc['sceneIndex']):02d}-B{bi:02d}.json")
                if raw_path.is_file():                # 断点续跑：批次粒度
                    raw = json.loads(raw_path.read_text(encoding="utf-8"))
                    log.info("E%02d S%02d 拍 %d-%d 复用已存填充：%s",
                             ep, sc["sceneIndex"], from_b, to_b, raw_path.name)
                else:
                    data = {"params": {**SB_PARAMS, "promptLang": "en",
                                       "targetSeconds": s_ep.get("targetSeconds")},
                            "claimRange": [from_b, to_b],
                            "task": (f"只切第 {ep} 集第 {sc['sceneIndex']} 场的第 {from_b}–{to_b} 拍"
                                     f"（该场共 {len(sc.get('beats') or [])} 拍）；"
                                     "cuts 只认领这一区间，区间内每拍不重不漏，不得认领区间外"),
                            "scene": sc,
                            "scriptScene": _script_scene(s_ep, int(sc["sceneIndex"])),
                            "outlineEpisode": outline_ep,
                            "staging": staging_map.get((ep, int(sc["sceneIndex"])), "")}
                    raw = shuohao.fill(provider, "storyboard", PASSES,
                                       json.dumps(data, ensure_ascii=False)[:60000],
                                       contract=FILL_CONTRACT)
                    raw_path.write_text(json.dumps(raw, ensure_ascii=False, indent=1),
                                        encoding="utf-8")
                raw_segs.extend((raw.get("segments") or []) if isinstance(raw, dict) else (raw or []))
        segs = _normalize_fill(ep, {"segments": raw_segs}, ep_seed)
        beats_by_scene = _script_beats(script, ep)
        for seg in segs:
            _attach_speakers(seg, _cast_by_name, beats_by_scene, name_by_id=name_by_id)
            _build_h3_prompt(seg, beats_by_scene, root=workdir)
        episodes.append({"ep": ep, "segments": segs})
        log.info("E%02d：%d 段 / %d 切", ep, len(segs), sum(len(s["cuts"]) for s in segs))

    board = {"source": seed.get("source") or script.get("source") or "",
             "aspectRatio": seed.get("aspectRatio") or "16:9",
             "promptLang": "en", "params": dict(SB_PARAMS), "episodes": episodes}

    # 首轮体检：给修复循环一个违规基数（LLM 一次成型的质量观察点）
    cand = sb_out.with_suffix(".candidate.json")
    cand.write_text(json.dumps(board, ensure_ascii=False, indent=1), encoding="utf-8")
    first = shuohao.validate("storyboard", *[a if a != "{file}" else cand for a in validate_args])
    log.info("组装完成，首轮 validate：%d 条违规%s", len(first),
             ("\n  " + "\n  ".join(first[:8])) if first else "")
    cand.unlink(missing_ok=True)

    sb_out.parent.mkdir(parents=True, exist_ok=True)
    board = shuohao.repair_loop(provider, "storyboard", board, validate_args, sb_out)
    # 批次⑤：cast_by_name 已在主循环前加载（上面 _cast_by_name），此处直接复用
    cast_by_name = _cast_by_name
    board = _strip_private(_rebuild_h3_prompts(board, script, cast_by_name=cast_by_name, root=workdir))   # 修复可能改结构 → 提示词重拼
    issues = shuohao.validate("storyboard", *[a if a != "{file}" else sb_out for a in validate_args])
    if issues:                                                   # 重拼后仍违 → 再给一轮修复循环兜底
        board = shuohao.repair_loop(provider, "storyboard", board, validate_args, sb_out)
        board = _strip_private(_rebuild_h3_prompts(board, script, cast_by_name=cast_by_name, root=workdir))
        issues = shuohao.validate("storyboard", *[a if a != "{file}" else sb_out for a in validate_args])
        if issues:
            raise shuohao.GateError("storyboard", "\n".join(issues))
    sb_out.write_text(json.dumps(board, ensure_ascii=False, indent=1), encoding="utf-8")

    out = shuohao.node_call("storyboard", "export", sb_out, "--script", script_path,
                            "--protocol", "h3", "--out", workdir / "h3pack")
    log.info("投产包：%s", (out or "").strip().splitlines()[:1])
    log.info("storyboard 质量门全过 → %s", sb_out)
    return sb_out


# ---------------------------------------------------------------- 冒烟自测

class _Capture(logging.Handler):
    """抓本阶段日志行，供冒烟统计修复轮数。"""

    def __init__(self):
        super().__init__()
        self.records: list[str] = []

    def emit(self, record):
        self.records.append(record.getMessage())


def _smoke() -> None:
    import os

    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")     # Windows 控制台重定向时默认 GBK，✗/✓ 会炸
    logging.basicConfig(level=logging.INFO, stream=sys.stdout,
                        format="%(asctime)s %(levelname)s %(name)s %(message)s")
    from config import settings                                   # backend/config/llm.yaml

    provider = settings.get_active()
    if not provider:
        raise SystemExit("backend/config/llm.yaml 没有 active provider")
    skills = shuohao.SKILLS_ROOT
    script_path = skills / "novel-script" / "examples" / "渡口-script.json"
    outline_path = skills / "novel-outline" / "examples" / "渡口-outline.json"
    workdir = _BACKEND / "temp" / "storyboard-smoke"
    workdir.mkdir(parents=True, exist_ok=True)
    os.chdir(workdir)                    # .gates.jsonl 落在冒烟目录，不污染仓库根
    sb_out = workdir / "storyboard.json"

    print("=" * 78)
    print(f"冒烟 stage_storyboard：provider={provider.get('id')} model={provider.get('model')} eps=(1, 1)")
    print(f"script={script_path}")
    print(f"outline={outline_path}")
    print(f"workdir={workdir}")
    cap = _Capture()
    logging.getLogger("workbench").addHandler(cap)

    stage_storyboard(provider, workdir, script_path, outline_path, sb_out, eps=(1, 1))

    board = json.loads(sb_out.read_text(encoding="utf-8"))
    issues = shuohao.validate("storyboard", "validate", sb_out,
                              "--script", str(script_path), "--outline", str(outline_path))
    n_seg = sum(len(e["segments"]) for e in board["episodes"])
    n_cut = sum(len(s["cuts"]) for e in board["episodes"] for s in e["segments"])
    print("-" * 78)
    print(f"过门后 validate 违规：{len(issues)} 条")
    for x in issues[:10]:
        print("  " + x)
    print(f"修复轮数（shuohao.repair_loop 触发）：{sum(1 for m in cap.records if '轮修复' in m)}")
    print(f"产物：{len(board['episodes'])} 集 / {n_seg} 段 / {n_cut} 切 → {sb_out}")
    sample = board["episodes"][0]["segments"][0]
    print("-" * 78)
    print(f"样例 {sample['id']} 的 h3Prompt（程序拼装）：")
    print(sample["h3Prompt"])
    pack = workdir / "h3pack"
    print("-" * 78)
    print("h3pack 产物树：")
    for p in sorted(pack.rglob("*")):
        print(f"  {'[d] ' if p.is_dir() else '    '}{p.relative_to(pack)}")
    print("=" * 78)


if __name__ == "__main__":
    _smoke()
