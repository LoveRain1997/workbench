# -*- coding: utf-8 -*-
"""H3 按需提示词领域模块（h3_prompt 提交的服务方）：程序门 / 双出口读写 / 风格链。

分工边界：runner（submissions/runner.py）按注册表声明派生单元、拼四件套、跑门、修复循环；
本模块只放 H3 提示词的域知识——

- program_gate：h3_prompt 提交的**程序门**（结构对账，不走 skill .mjs——提示词是拆分出来的
  独立产物，不再受 storyboard .mjs 门管辖）：参考声明行逐字对账、subject_definitions 存在、
  六段字段按序、[Shot k] 段落齐全、认领台词逐字进 <d>、禁角色名、续接段官方 continuation 块。
  strict=False（params.system_prompt 覆盖运行，规则原文已让位）或 sd25 风格时只查非空。
- 双出口：h3-prompt.json = 自动喂（h3video 链式生成经 prompt_for_shot 取用）+
  用户可调（API 读/改，edited 标记防重拼覆盖）。
- prompt_style 风格链（模板按摄影机档案选择）：params.prompt_style（只改本次运行）
  > project.json prompt_style > config/generators.yaml 摄影机档案 prompt_style > "h3"。
  h3=复杂格式（现状）；sd25=白话+时间轴简单模式（占位模板，真实 sd2.5 端点接入属后续）。

方法论出处（规则原文 backend/pipeline/rules/h3-prompt-journal.md 同源）：
- docs/h3-integration.md §4（五层流水线、L5 长视频分段续接写法三件套）
- Rev.3.0 定稿：续接段 summary 注入官方 continuation 块（storyboard_fix.H3_CONTINUATION），
  旧 journal 承接/交接句式退役；Downloads/SKILL.md §10/§12（Clip 间连续性六状态承接表、
  正式提示词完整自包含标准）
"""

import json
import logging
import re
import time
from pathlib import Path

from robust import errors as wb_errors

log = logging.getLogger("workbench.pipeline.h3prompt")

PROMPT_FILE = "h3-prompt.json"          # 项目根产物（assemble.collect 落盘形状）
STYLES = ("h3", "sd25")

# h3 风格的三字段（顺序即契约；与 storyboard_fix.H3_FIELD_* 同源）
H3_FIELDS = ("subject_definitions:", "summary:", "retention_analysis:",
             "detailed_description:", "overall_soundscape:", "non_diegetic_music:")


def _load_json(p: Path):
    try:
        return json.loads(Path(p).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None


# ---------------------------------------------------------------- 风格链（模板按档案选择）

def resolve_style(project_root: str | Path, params: dict | None = None) -> str:
    """提示词风格：params（只改本次运行）> project.json > 摄影机档案 > "h3"。"""
    p = str((params or {}).get("prompt_style") or "").strip()
    if p in STYLES:
        return p
    pj = _load_json(Path(project_root) / "project.json") or {}
    p = str(pj.get("prompt_style") or "").strip()
    if p in STYLES:
        return p
    return "h3"


# ---------------------------------------------------------------- 参考集（结构产物的一部分）

def shot_ref_set(project_root: str | Path) -> dict:
    """项目内现存的参考图清单（images/ 下人物/场景/首帧）——喂给单元做 <Picture N> 对位。"""
    root = Path(project_root)

    def _scan(rel: str) -> list[dict]:
        d = root / rel
        if not d.is_dir():
            return []
        hits = sorted([*d.glob("*.png"), *d.glob("*.jpg")])
        return [{"name": h.stem, "file": str(h)} for h in hits]

    return {"characters": _scan("images/character"),
            "scenes": _scan("images/scene"),
            "frames": _scan("images/frame")}


# ---------------------------------------------------------------- 程序门（结构对账）

def program_gate(doc: dict, *, root, docs: dict, strict: bool = True) -> list[str]:
    """h3_prompt 提交的程序门。

    doc: 组装后的 h3-prompt.json 形状 {"source","style","shots":[{shotId,style,prompt,…}]}。
    docs: runner 的上游产物表（storyboard/script_scenes/cast）。
    root: 项目目录（参考声明行与 seg_ref_plan 现存参考集逐字对账）。
    strict=False（params.system_prompt 覆盖——规则原文已让位）或 sd25 风格：只查非空。
    """
    shots = doc.get("shots")
    if not isinstance(shots, list) or not shots:
        return ["h3-prompt.json 缺 shots 行（契约：{\"shotId\",\"style\",\"prompt\"} 收集）"]
    issues: list[str] = []
    # 程序拥有区先刷新（内存内）：存储文本的声明行是拼装时快照——设定图生成后
    # 已过期，直接对账会把「图片晚于拼装生成」误判成「程序段被改写」。
    refresh_program_sections(root, doc)
    board: dict[str, dict] = {}
    order: list[str] = []
    for ep in (docs.get("storyboard") or {}).get("episodes", []):
        try:
            ep_no = int(ep.get("ep"))
        except (TypeError, ValueError):
            continue
        for seg in ep.get("segments", []):
            if isinstance(seg, dict) and seg.get("id") and seg.get("cuts"):
                board[str(seg["id"])] = {**seg, "_ep": ep_no}
                order.append(str(seg["id"]))
    cast = docs.get("cast") or {}
    names = [str(c.get("name")) for c in cast.get("characters", [])
             if isinstance(c, dict) and c.get("name")]
    script = docs.get("script_scenes") or {}
    beats_cache: dict[int, dict] = {}
    default_style = str(doc.get("style") or "h3")

    for row in shots:
        sid = str(row.get("shotId") or "?")
        prompt = str(row.get("prompt") or "")
        seg = board.get(sid)
        if seg is None:
            issues.append(f"{sid} 不在 storyboard 里（先跑分镜提交，再生成提示词）")
            continue
        if not prompt.strip():
            issues.append(f"{sid} 提示词为空")
            continue
        row_style = str(row.get("style") or default_style)
        if row_style != "h3" or not strict:
            continue                    # sd25 占位 / 覆盖运行：只查非空（上文）
        from pipeline import storyboard_fix as sbf
        from pipeline import h3plan as _h3plan
        cuts = seg["cuts"]
        # Rev.3.1：参考声明行/Subject/Picture 由 slots 单源驱动；声明行一致性在下方白名单
        # 重建比对中统一裁决（不再单列 startswith 检查——避免同一问题双报）
        scene_names, char_names, _, _ = _h3plan.seg_ref_plan(root, seg)
        if H3_FIELDS[0] not in prompt:
            issues.append(f"{sid} 缺 subject_definitions 段（Full-reference 六段结构）")
        for k in range(1, len(cuts) + 1):
            if f"[Shot {k}]" not in prompt:
                issues.append(f"{sid} 缺 [Shot {k}] 段落（每切一段）")
        idx = [prompt.find(f) for f in H3_FIELDS]
        if min(idx) < 0 or idx != sorted(idx):
            issues.append(f"{sid} 六段字段缺失或顺序不对"
                          "（subject_definitions → summary → retention_analysis → detailed_description "
                          "→ overall_soundscape → non_diegetic_music）")
        # 官方 H3 契约 QA（2026-12-01 吸收；只接新增错误码，现有字段/段数检查不重复）
        try:
            from pipeline import h3_prompt_qa as _qa
            _dur = sum(float(c.get("seconds") or 0) for c in cuts)
            _new = _qa.check_prompt(prompt, duration=_dur or None, shot_count=len(cuts))
            _codes = {"non_monotonic_timecodes", "duration_budget",
                      "h3_duplicate_definition", "h3_speaker_in_retention",
                      "h3_retention_marker", "h3_cutoff_misplaced"}
            for _it in _new:
                if _it["severity"] == "error" and _it["code"] in _codes:
                    issues.append(f"{sid} H3 QA · {_it['code']}：{_it['message']}")
        except Exception:                                  # noqa: BLE001 —— QA 门失效不阻塞主流程
            pass
        ep_no = seg["_ep"]
        if ep_no not in beats_cache:
            beats_cache[ep_no] = sbf._script_beats(script, ep_no)
        scene_beats = beats_cache[ep_no].get(int(seg.get("sceneIndex") or 0), [])
        for c in cuts:
            for _sp, t, _del in sbf._cut_dialogues(c, scene_beats):
                if not re.search(r"<d>\[Chinese\]\s*" + re.escape(str(t)) + r"\s*</d>", prompt):
                    issues.append(f"{sid} 认领节拍的台词「{str(t)[:12]}…」未逐字进 <d>[Chinese] …</d> 块")
        # ---- Rev.3.1 禁角色名：字段级重建-扣减白名单 ----
        # 程序拥有区（参考声明行 / subject_definitions / retention_analysis / 声线行）由**同一组
        # 纯函数**重建，与 prompt 逐区精确比对：完全一致 → 豁免；被改写 → 单独报 issue 且该区
        # **不豁免**（剩余文本继续接受名字检查）。summary / detailed_description / music 永不豁免
        # （summary 含 LLM 衍生动作文本，desc 是 LLM 主创作区）。
        name_by_id = _h3plan._name_by_id(root)
        sp_ids: list[str] = []
        for c in cuts:
            for sp, _t, _d in sbf._cut_dialogues(c, scene_beats):
                if sp and sp != "VO" and sp not in sp_ids:
                    sp_ids.append(sp)
        slots_doc = _h3plan.seg_subject_slots(root, seg, speakers=sp_ids, name_by_id=name_by_id)
        # 参考归类同源（与拼装/单元任务一致）：style 槽位参与重建；extraction_only 防虚构
        from pipeline import ref_roles as _rr
        slots_doc = _rr.attach_style_slots(slots_doc, root)
        style_names = _rr.style_names_of(slots_doc)
        cast_by_name = {c.get("name"): c for c in cast.get("characters", []) if isinstance(c, dict)}
        rebuilds = [("参考声明行", sbf.h3_reference_line(scene_names, char_names, style_names,
                                                     grid_name=sbf.grid_ref_name(root, seg)), 0),
                    ("subject_definitions", sbf._subject_definitions(slots_doc), 1),
                    ("retention_analysis", sbf._retention_analysis(slots_doc), 1)]
        # 声线行重建：优先 seg._speakers（程序拼装路径）；缺则从剧本+cast 重建（h3_prompt 路径）
        voice_bits = []
        for sp_row in (seg.get("_speakers") or []):
            nm = sp_row.get("name")
            vp = (sp_row.get("voicePrompt") or "").strip()
            if not vp and sp_row.get("id"):
                display = name_by_id.get(sp_row["id"], sp_row["id"])
                card = cast_by_name.get(display) or cast_by_name.get(sp_row["id"]) or {}
                vp = (card.get("voice") or {}).get("prompt", "")
                nm = display
            if vp:
                voice_bits.append(f"{nm}: {vp}")
        if not voice_bits:                        # seg 无 _speakers（旧产物）→ 从剧本重建
            for sp in sp_ids:
                display = name_by_id.get(sp, sp)
                card = cast_by_name.get(display) or cast_by_name.get(sp) or {}
                vp = (card.get("voice") or {}).get("prompt", "")
                if vp:
                    voice_bits.append(f"{display}: {vp}")
        voice_prefix = ("Character voice consistency — " + "; ".join(voice_bits) + ". ") if voice_bits else ""
        exempt: list[tuple[int, int]] = []
        p_start = prompt.find(rebuilds[0][1])
        if p_start == 0:
            exempt.append((0, len(rebuilds[0][1])))
        elif prompt.lstrip().startswith(rebuilds[0][1]):
            exempt.append((len(prompt) - len(prompt.lstrip()), len(prompt) - len(prompt.lstrip()) + len(rebuilds[0][1])))
        else:
            issues.append(f"{sid} 程序段被改写（参考声明行）——Rev.3.1 白名单只豁免与程序重建"
                          "逐字一致的段（主题定义/保留分析同规）")
        idx_map = {f: prompt.find(f) for f in H3_FIELDS}
        bounds = [(H3_FIELDS[0], H3_FIELDS[1], rebuilds[1]),
                  (H3_FIELDS[2], H3_FIELDS[3], rebuilds[2])]
        for marker, nxt, (rname, want_text, _k) in bounds:
            m0, m1 = idx_map.get(marker, -1), idx_map.get(nxt, -1)
            if m0 < 0 or m1 < 0:
                continue                          # 结构缺失已由字段顺序门报告
            region = prompt[m0:m1].rstrip("\n")
            if region.rstrip() == want_text.rstrip():
                exempt.append((m0, m0 + len(want_text)))
            else:
                issues.append(f"{sid} 程序段被改写（{rname}）——Rev.3.1 白名单只豁免与程序重建"
                              "逐字一致的段；改写区仍受角色名检查约束")
        # 声线行豁免（批次②定稿：只豁免程序真正生成的声线前缀，且必须位于
        # overall_soundscape 字段内容的开头——字段标记与声线行之间只允许空白字符）。
        # 禁止：整字段白名单 / 非空白间隔 / 扩大到 summary、detailed_description、retention。
        # 声线行缺失或位置不符 → 不豁免（显示名继续受角色名检查约束）。
        sound_at = idx_map.get(H3_FIELDS[4], -1)
        if voice_prefix and sound_at >= 0:
            after = prompt[sound_at + len(H3_FIELDS[4]):]          # 字段标记之后的内容
            lead_ws = after[:len(after) - len(after.lstrip())]     # 前导空白（空格/\t/换行）
            if after.lstrip().startswith(voice_prefix):
                vs = sound_at + len(H3_FIELDS[4]) + len(lead_ws)
                exempt.append((vs, vs + len(voice_prefix)))
        check_text = prompt
        for s0, s1 in sorted(exempt, reverse=True):
            check_text = check_text[:s0] + "\n" + check_text[s1:]
        rest = re.sub(r"<d>[\s\S]*?</d>", " ", check_text)   # 台词区豁免后查角色名
        for nm in names:
            if nm and nm in rest:
                issues.append(f"{sid} 在台词之外出现角色名「{nm}」（用通用身份代替，名字只许在台词里）")
        # extraction_only 参考防虚构（ref_roles 通用规则）：构图/动作截图不进注入集、
        # 不建 Subject/Picture——提示词里出现其文件名即视为 LLM 虚构 Picture 引用
        for stem in _rr.forbidden_stems(root):
            # 词边界匹配：短 stem（如 comp）不能误伤 composition 这类正常英文词
            if stem and re.search(r"(?<![A-Za-z0-9])" + re.escape(stem) + r"(?![A-Za-z0-9])", prompt):
                issues.append(f"{sid} 提示词出现构图参考「{stem}」——extraction-only 参考不进 "
                              "Picture 注入集也不建 Subject，只把其空间/动作约束写成文字")
        i = order.index(sid)
        if i > 0 and "[reference generation + video continuation]" not in prompt:
            # Rev.3.0 定稿：续接语义由官方 continuation 块声明（H3_CONTINUATION，summary 开头）——
            # 旧 journal 体「CONTINUITY FROM / TRANSITION OUT」已退役，不再作为门条件
            issues.append(f"{sid} 是续接段：summary 缺官方续接块"
                          "「[reference generation + video continuation]」"
                          "（声明从上一段结束的精确运动状态进入——程序拼装模板同源）")
    return issues


# ---------------------------------------------------------------- 双出口：读写

def _rebuild_program_regions(root: Path, seg: dict, script, prompt: str) -> str | None:
    """单镜程序拥有区重建（返回新 prompt 文本；无变化/结构缺失 → None）。

    参考声明行 / subject_definitions / retention_analysis 三区是**程序拥有区**
    （Rev.3.1 白名单：与 program_gate 同一组纯函数、同 slots 单源）——设定图
    生成/更新后从当前契约重建替换。声线行不动（说话人不随图片变化，存储版
    在拼装时已定，gate 对存储版原样豁免）。只动程序拥有区；summary /
    detailed_description / 台词等 LLM 主创作区一字不碰（edited 永不被覆盖）。
    六段结构缺失 → 不盲改（交给门报告）。
    """
    from pipeline import storyboard_fix as sbf
    from pipeline import h3plan as _h3plan
    from pipeline import ref_roles as _rr

    cuts = [c for c in (seg.get("cuts") or []) if isinstance(c, dict)]
    scene_names, char_names, _, _ = _h3plan.seg_ref_plan(root, seg)
    name_by_id = _h3plan._name_by_id(root)
    ep_no = seg.get("_ep")
    scene_beats = []
    try:
        scene_beats = sbf._script_beats(script, int(ep_no)).get(
            int(seg.get("sceneIndex") or 0), [])
    except Exception:                                      # noqa: BLE001
        scene_beats = []
    sp_ids: list[str] = []
    for c in cuts:
        for sp, _t, _d in sbf._cut_dialogues(c, scene_beats):
            if sp and sp != "VO" and sp not in sp_ids:
                sp_ids.append(sp)
    slots_doc = _h3plan.seg_subject_slots(root, seg, speakers=sp_ids,
                                          name_by_id=name_by_id)
    slots_doc = _rr.attach_style_slots(slots_doc, root)
    style_names = _rr.style_names_of(slots_doc)
    new_decl = sbf.h3_reference_line(scene_names, char_names, style_names,
                                     grid_name=sbf.grid_ref_name(root, seg))
    new_subj = sbf._subject_definitions(slots_doc)
    new_ret = sbf._retention_analysis(slots_doc)

    m0 = prompt.find(H3_FIELDS[0])
    m1 = prompt.find(H3_FIELDS[1])
    m2 = prompt.find(H3_FIELDS[2])
    m3 = prompt.find(H3_FIELDS[3])
    if min(m0, m1, m2, m3) < 0:
        return None                        # 六段结构缺失：交给门报告，不盲改

    def _swap(text: str, a: int, b: int, want: str) -> tuple[str, bool]:
        region = text[a:b]
        core = region.rstrip("\n")
        trail = region[len(core):]         # 保留区尾换行（字段间分隔不动）
        if core.rstrip() == want.rstrip():
            return text, False
        return text[:a] + want.rstrip() + trail + text[b:], True

    out, changed = prompt, False
    out, ch = _swap(out, m2, m3, new_ret)          # 倒序替换：前部偏移不受影响
    changed |= ch
    out, ch = _swap(out, m0, m1, new_subj)
    changed |= ch
    if out[:m0].rstrip() != new_decl.rstrip():
        out = new_decl + "\n\n" + out[m0:]
        changed = True
    return out if changed else None


def refresh_program_sections(root, doc, *, persist: bool = False) -> bool:
    """整档程序拥有区刷新（2026-11-30 用户反馈「生成图片后弹窗得自动带出」）。

    设定图（人物/场景/道具）生成/更新后，h3-prompt.json 里按拼装时快照写的
    参考声明行等程序拥有区已过期——弹窗看不到 @/Picture 对位，视频提交时
    程序门与重建逐字对账也会失配。本函数从**当前契约**（image.file 现存指针）
    重建三区并替换；persist=True 写回。返回是否有变化。
    """
    root = Path(root)
    sb = _load_json(root / "storyboard.json") or {}
    board = {str(seg["id"]): {**seg, "_ep": ep.get("ep")}
             for ep in sb.get("episodes", [])
             for seg in ep.get("segments", [])
             if isinstance(seg, dict) and seg.get("id") and seg.get("cuts")}
    if not board:
        return False
    script = _load_json(root / "script.json") or {}
    default_style = str(doc.get("style") or "h3")
    changed_any = False
    for row in doc.get("shots", []):
        if not isinstance(row, dict):
            continue
        if str(row.get("style") or default_style) != "h3":
            continue
        seg = board.get(str(row.get("shotId") or "?"))
        prompt = str(row.get("prompt") or "")
        if seg is None or not prompt.strip():
            continue
        new = _rebuild_program_regions(root, seg, script, prompt)
        if new is not None:
            row["prompt"] = new
            changed_any = True
    if changed_any and persist:
        p = root / PROMPT_FILE
        tmp = p.with_suffix(".tmp")
        tmp.write_text(json.dumps(doc, ensure_ascii=False, indent=1), encoding="utf-8")
        tmp.replace(p)
    return changed_any


def load_prompt_doc(project_root: str | Path) -> dict:
    """读 h3-prompt.json（缺/坏 → 空骨架）。"""
    doc = _load_json(Path(project_root) / PROMPT_FILE)
    return doc if isinstance(doc, dict) else {"shots": []}


def prompt_for_shot(project_root: str | Path, shot_id: str) -> str | None:
    """双出口·自动喂：链式生成取该镜提示词（含用户改过的版本）；没有 → None（调用方兜底）。"""
    for row in load_prompt_doc(project_root).get("shots", []):
        if isinstance(row, dict) and str(row.get("shotId")) == str(shot_id):
            p = str(row.get("prompt") or "").strip()
            return p or None
    return None


def save_prompt_edit(project_root: str | Path, shot_id: str, text: str) -> dict:
    """双出口·用户可调：改该镜提示词（edited 标记——重拼/修复不覆盖用户文本）。"""
    doc = load_prompt_doc(project_root)
    for row in doc.get("shots", []):
        if isinstance(row, dict) and str(row.get("shotId")) == str(shot_id):
            row["prompt"] = str(text)
            row["edited"] = True
            row["updated_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
            p = Path(project_root) / PROMPT_FILE
            tmp = p.with_suffix(".tmp")
            tmp.write_text(json.dumps(doc, ensure_ascii=False, indent=1), encoding="utf-8")
            tmp.replace(p)
            return row
    raise wb_errors.WorkbenchError("FILE", f"{PROMPT_FILE} 里没有镜头 {shot_id}"
                                           "（先点「生成 H3 提示词」再编辑）")
