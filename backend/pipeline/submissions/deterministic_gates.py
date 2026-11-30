# -*- coding: utf-8 -*-
"""确定性对账门（程序算违规，不让 LLM 解释）。

分工与动机（Sprint 1 核心门改造）：
- skill .mjs 门管结构/语法/质量，权威=产物自带字段——模型改写输出 params 就能绕过
  （实测翻车：输入 4 集，模型输出 5 集且自带 params.episodes:5，.mjs 拿输出自带的值
  当权威放行）。
- 本模块管「出生设定权威对账」：提交的输入参数（episodes/minutesPerEpisode，
  来自 UI 出生设定，runner 传入）是唯一权威，LLM 不得改写。违规文本由程序生成，
  每条含【违反点+期望值+实际值】，形状与 skill 门一致（字符串列表），
  直接接入 runner._gate_issues / _gate_repair_loop（既有 ≤2 轮修复轮回）。

覆盖原则：先读 skill .mjs 门，它已覆盖的检查不重复；只补两类——
1) 权威错位类（.mjs 拿产物自带 params 当权威）：episodes 数量/编号/params 与输入权威值对账；
2) .mjs 因「可选字段跳过」或「全局而非逐集口径」漏掉的引用闭合类检查。

novel-outline.mjs 已覆盖（本模块不重复）：sceneIds/characterIds/propIds ⊆ 登记全集
（props 字段存在时）、登记场景/角色/道具从未被引用、爽点 episode 为正整数、
characterIds≥3 的集 crowdPlan 必填、每集三栏齐全、ep1 钩子、风险预警、梗概叙述体、
爽点间隔与大爆点时机、角色分档上限、场景/道具 id 格式。
本模块补：props 字段缺失时 episodes[].propIds 的引用闭合（.mjs 在 hasProps=False 时整段跳过）。

novel-script.mjs 已覆盖（合并后整集跑、本模块不重复其权威语义）：
单句台词 ≤35（doc.params.maxLineChars）、每集估时 ±15%（doc.params 容差）、
说话人在本场 characters 或 VO、每场至少一个动作拍、动作叙述体、hookBeat 认领、
钩子/悬念落纸面、scene.characters ⊆ 大纲登记角色（全局口径）、光照/道具对账美术、爽点认领。
本模块补：逐集口径的角色闭合（scene.characters ⊆ 该集 outline.characterIds，.mjs 只查全局），
并复算台词上限/估时/说话人三类指标——不是替代 .mjs，而是给「修复轮回传违规场次」
提供结构化的违规→场次映射（.mjs 只回文本行，无法定位场次），阈值同源
（decl.assemble.base.params，与 .mjs doc.params 是同一份）。
"""

import re
from collections import Counter

from robust import errors as wb_errors

# 违规文本前缀：提交记录按它筛出确定性门的对账结果（与 .mjs 门文本区分）
PREFIX = "【确定性对账】"

# script 合并门的阈值缺省 = novel-script.mjs DEFAULT_PARAMS 同源值；
# 运行时以 decl["assemble"]["base"]["params"] 声明为准（阈值不硬编码在门里）
DEFAULT_SCRIPT_PARAMS = {
    "charsPerSecond": 4.5,   # 台词语速：字/秒
    "actionSeconds": 2.5,    # 每个动作节拍估时
    "tolerance": 0.15,       # 每集估时容差 ±15%
    "maxLineChars": 35,      # 单句台词上限
}

_LINE_WS = re.compile(r"\s+")
_SENT_RE = re.compile(r"[^。！？\n]*[。！？]")      # 句级切分（宽松匹配对齐单位）
_PUNCT_RE = re.compile(r"[\s，。！？：；「」『」『』\"“”'‘’（）()、—…·,.;:!?\-—]")


def _line_chars(line) -> int:
    """台词计秒字符数：去空白（与 novel-script.mjs lineChars 同口径）。"""
    return len(_LINE_WS.sub("", str(line or "")))


def _fmt_ids(ids) -> str:
    return "、".join(str(x) for x in ids) if ids else "（无）"


# ---------------------------------------------------------------- 权威参数

def authority_inputs(decl: dict, params: dict | None, birth: dict | None = None) -> dict:
    """出生设定权威值：decl.inputs 为默认 ← 项目出生设定（birth）← UI 运行参数同键覆盖。

    优先级（改造方案 §6.8 同构）：单次任务参数 > 项目出生设定（project.json，全链只读）
    > registry 声明默认。覆盖值按声明默认值的类型收敛（数字被 UI 传成字符串时归位），
    避免对账误报。返回 {} 表示该提交没有输入权威（cast/art/script_scenes 等无 inputs 声明）。
    """
    inputs = decl.get("inputs") or {}
    src = inputs.get("params") if isinstance(inputs.get("params"), dict) else inputs
    auth = dict(src) if isinstance(src, dict) else {}
    for layer in (birth or {}, params or {}):          # birth 先盖默认，params 最后盖
        for k, v in layer.items():
            if v is None:
                continue
            d = auth.get(k)
            if isinstance(d, int) and not isinstance(d, bool) and not isinstance(v, bool):
                try:
                    v = int(v)
                except (TypeError, ValueError):
                    pass
            elif isinstance(d, float):
                try:
                    v = float(v)
                except (TypeError, ValueError):
                    pass
            auth[k] = v
    return {k: v for k, v in auth.items() if v is not None}


# ---------------------------------------------------------------- outline 权威门

def outline_authority_gate(doc, authority: dict) -> dict:
    """outline 产物 vs 出生设定输入的对账（权威=输入 params，不是输出自带的）。

    返回 {"issues": [违规文本]}；违规含违反点+期望值+实际值。
    """
    issues: list[str] = []
    auth = authority if isinstance(authority, dict) else {}
    if not auth:
        return {"issues": issues}
    doc = doc if isinstance(doc, dict) else {}
    params = doc.get("params") if isinstance(doc.get("params"), dict) else {}
    eps = doc.get("episodes") if isinstance(doc.get("episodes"), list) else None
    n_auth = auth.get("episodes")

    if isinstance(n_auth, int) and n_auth > 0:
        # 1) 输出 params.episodes 必须原样等于输入权威值（模型改写=绕过权威链）
        p_ep = params.get("episodes")
        if p_ep != n_auth:
            issues.append(f"{PREFIX}params.episodes 与出生设定不符：权威值={n_auth}，"
                          f"产物={p_ep}（分集总数由输入固定，不得改写）")
        # 2) episodes 数组长度 == 输入权威值
        actual = len(eps) if eps is not None else None
        if actual != n_auth:
            shown = actual if actual is not None else "缺失"
            issues.append(f"{PREFIX}分集数组 episodes 数量不符：权威值={n_auth} 集，实际={shown}")
        # 3) ep 编号 1..N 连续无断（缺/重都列出）
        if eps is not None:
            nums = sorted(e.get("ep") for e in eps
                          if isinstance(e, dict) and isinstance(e.get("ep"), int))
            expect = list(range(1, n_auth + 1))
            if nums and nums != expect:
                missing = sorted(set(expect) - set(nums))
                dups = sorted(k for k, v in Counter(nums).items() if v > 1)
                issues.append(f"{PREFIX}分集编号必须 1..{n_auth} 连续无断：实际 {nums[:24]}"
                              f"（缺 {missing or '无'}；重复 {dups or '无'}）")
            # 4) 引用闭合（权威口径）：beats[].episode ∈ 1..N
            for b in doc.get("beats") or []:
                be = b.get("episode") if isinstance(b, dict) else None
                if isinstance(be, int) and not (1 <= be <= n_auth):
                    issues.append(f"{PREFIX}爽点 {b.get('id', '?')} 落在第 {be} 集："
                                  f"超出权威总集数 1..{n_auth}")
            # 5) 引用闭合：props 字段缺失/为空时 episodes[].propIds 也要对账（.mjs 跳过此情形）
            reg_props = sorted({p.get("id") for p in (doc.get("props") or [])
                                if isinstance(p, dict) and p.get("id")})
            for e in eps:
                if not isinstance(e, dict):
                    continue
                stray = [pid for pid in (e.get("propIds") or []) if pid not in reg_props]
                if stray:
                    issues.append(f"{PREFIX}第 {e.get('ep', '?')} 集 propIds 引用了未登记的道具 "
                                  f"{'、'.join(str(x) for x in stray)}（登记全集：{_fmt_ids(reg_props)}）")

    # 6) 输出 params.minutesPerEpisode 同样不得改写
    m_auth = auth.get("minutesPerEpisode")
    if isinstance(m_auth, (int, float)) and m_auth > 0:
        p_min = params.get("minutesPerEpisode")
        if p_min != m_auth:
            issues.append(f"{PREFIX}params.minutesPerEpisode 与出生设定不符：权威值={m_auth}，"
                          f"产物={p_min}（单集时长由输入固定，不得改写）")
    return {"issues": issues}


# ---------------------------------------------------------------- script 合并门

def script_merged_gate(doc, docs: dict, thresholds: dict | None = None,
                       *, strict: bool = True) -> dict:
    """script_scenes 合并成 script.json 后的整集对账（组装落盘前）。

    返回 {"issues": [违规文本], "scene_scope": [(ep, 场次序号 1-based)]}：
    scene_scope 供修复轮回传「违规场次」——场次级违规定位到该场；
    集级违规（估时偏差）定位到该集全部场次（修时长必须整集再平衡）。
    strict=False（规则原文被用户覆盖运行）时跳过阈值类检查（台词上限/估时容差），
    引用闭合与说话人归属仍查（一致性底线，非规则阈值）。
    """
    th = {**DEFAULT_SCRIPT_PARAMS, **(thresholds or {})}
    doc = doc if isinstance(doc, dict) else {}
    docs = docs if isinstance(docs, dict) else {}
    episodes = doc.get("episodes")
    if not isinstance(episodes, list) or not episodes:
        return {"issues": [f"{PREFIX}script.json 缺 episodes 数组（合并形状 "
                           "{\"episodes\":[{ep,targetSeconds,scenes[]}]}）"],
                "scene_scope": []}
    outline = docs.get("outline") or {}
    outline_eps = {e.get("ep"): e for e in outline.get("episodes", []) if isinstance(e, dict)}
    all_chars: set = set()
    for e in outline.get("episodes", []):
        if isinstance(e, dict):
            all_chars.update(e.get("characterIds") or [])

    issues: list[str] = []
    scope: list[tuple] = []

    def _scope_ep(ep, n_scenes):
        scope.extend((ep, i) for i in range(1, n_scenes + 1))

    for ep_row in episodes:
        if not isinstance(ep_row, dict):
            continue
        ep = ep_row.get("ep")
        scenes = ep_row.get("scenes") if isinstance(ep_row.get("scenes"), list) else []
        allowed = set(outline_eps.get(ep, {}).get("characterIds") or []) or all_chars

        # —— 整集估时：台词字数/语速 + 动作拍×秒/拍，偏差 > 容差列违规（含实际值）——
        dlg_chars = act_count = 0
        for sc in scenes:
            for b in (sc.get("flow") or []) if isinstance(sc, dict) else []:
                if isinstance(b.get("line"), str):
                    dlg_chars += _line_chars(b["line"])
                elif isinstance(b.get("action"), str):
                    act_count += 1
        est = dlg_chars / th["charsPerSecond"] + act_count * th["actionSeconds"]
        target = ep_row.get("targetSeconds")
        if strict and isinstance(target, (int, float)) and target > 0:
            dev = abs(est - target) / target
            if dev > th["tolerance"]:
                issues.append(f"{PREFIX}第 {ep} 集估时 {est:.0f}s 偏离目标 {target}s 超过 "
                              f"±{round(th['tolerance'] * 100)}%（实际偏差 {round(dev * 100)}%；"
                              f"台词 {dlg_chars} 字 / 动作 {act_count} 拍）——需整集再平衡")
                _scope_ep(ep, len(scenes))

        for i, sc in enumerate(scenes, 1):
            if not isinstance(sc, dict):
                continue
            sid = sc.get("sceneId", "?")
            cast = set(sc.get("characters") or [])

            # —— 引用闭合（逐集口径，.mjs 只查全局）：本场 characters ⊆ 该集大纲 characterIds ——
            stray = sorted(c for c in cast if c not in allowed)
            if stray:
                issues.append(f"{PREFIX}第 {ep} 集 {sid} 的角色 {'、'.join(stray)} "
                              f"不在该集大纲 characterIds（{_fmt_ids(sorted(allowed))}）里——逐集引用闭合")
                scope.append((ep, i))

            for b in sc.get("flow") or []:
                line = b.get("line")
                if not isinstance(line, str):
                    continue
                # —— 台词单句 ≤ maxLineChars（阈值来自 assemble.base.params）——
                n = _line_chars(line)
                if strict and n > th["maxLineChars"]:
                    issues.append(f"{PREFIX}第 {ep} 集 {sid} 台词 {n} 字超上限 {th['maxLineChars']}："
                                  f"「{line[:12]}…」")
                    scope.append((ep, i))
                # —— 说话人必须在本场 characters 里，或明确标画外音 VO ——
                sp = b.get("speaker")
                if sp != "VO" and sp not in cast:
                    shown = sp if sp is not None else "（缺 speaker）"
                    issues.append(f"{PREFIX}第 {ep} 集 {sid} 的说话人 {shown} 不在本场 characters 里"
                                  f"（{_fmt_ids(sorted(cast))}）——改归属或标 VO")
                    scope.append((ep, i))

    # 去重保序
    seen: set = set()
    uniq_scope = [s for s in scope if not (s in seen or seen.add(s))]
    return {"issues": issues, "scene_scope": uniq_scope}


# ---------------------------------------------------------------- 声明分发

def run_program_gate(program: str, doc, *, decl: dict, docs: dict, authority: dict,
                     strict: bool = True) -> dict:
    """按 registry deterministic_gate.program 分发（声明驱动，门函数不认识提交名）。"""
    if program == "outline_authority":
        return outline_authority_gate(doc, authority)
    if program == "script_merged":
        base = (decl.get("assemble") or {}).get("base") or {}
        th = dict(base.get("params") or {})
        return script_merged_gate(doc, docs, th, strict=strict)
    if program == "source":
        return source_gate(doc, decl=decl, docs=docs, strict=strict)
    raise wb_errors.WorkbenchError("CONFIG", f"未知 deterministic_gate.program：{program}")


# ---------------------------------------------------------------------------
# Source Gate（P2 证据体系 · 接入点）
# ---------------------------------------------------------------------------
# 契约（IMPL_PLAN §4 P2 / 设计 §11.1）：任何进入产物的原文引用都能被程序核验，
# 核验不过的不许静默通过。本门检查产物 JSON 里的引文字段：
#   1. 逐字命中原文 → 通过；
#   2. 宽松对齐（去标点归一后唯一命中原句）→ 通过（命中即通过，不要求改写——
#      修复轮的引文对齐由 decl.deterministic_fix 承担）；
#   3. 两级都失败 → 违规（含引用截断与字段路径），不许静默通过。
# 版本一致性/区间越界/指纹不符在 NCE 层由 verify_span 覆盖（P0/P2 严格路径）；
# 本门只对提交产物的自由文本引文做「真的在原文里」的底线核验。
# 声明：deterministic_gate = {"program": "source", "quote_keys": [...]}（缺省
# ["evidence", "quotes", "quote", "citation", "citations", "references"]）。
# 原文由 runner._gate_check 经 docs["_book"] 注入；缺失即 CONFIG 违规——不静默。

_SOURCE_QUOTE_KEYS_DEFAULT = ("evidence", "quotes", "quote", "citation",
                              "citations", "references")
_MIN_QUOTE_CHARS = 8          # 短于它的字符串不当引文（ID/标签/数字）
_MAX_REPORT_CHARS = 40        # 违规文本里引文截断长度


def _collect_quote_strings(node, keys: tuple[str, ...], path: str, out: list) -> None:
    """递归收集引文字段（key ∈ keys 的字符串值），带 JSON 路径定位。"""
    if isinstance(node, dict):
        for k, v in node.items():
            kp = f"{path}.{k}"
            if k in keys and isinstance(v, str):
                out.append((kp, v))
            else:
                _collect_quote_strings(v, keys, kp, out)
    elif isinstance(node, list):
        for i, v in enumerate(node):
            _collect_quote_strings(v, keys, f"{path}[{i}]", out)


def source_gate(doc, *, decl: dict, docs: dict, strict: bool = True) -> dict:
    """源核验门：产物里的引文必须真的存在于原文（逐字或宽松唯一命中）。

    宽松匹配与 ``runner._fix_quote_verbatim`` / ``novel_context.evidence.loose_match``
    同款语义（去标点归一 + 句级包含关系），此处内联实现——保持 pipeline 对
    novel_context 零依赖（IMPL_PLAN 验收约束）。
    """

    def _norm(s: str) -> str:
        return _PUNCT_RE.sub("", s or "")

    def _align(quote: str, text: str):
        """归一后句级包含匹配；唯一命中返回 True（歧义/未命中返回 False）。"""
        q = _norm(quote)
        if not q:
            return False
        hits = 0
        for m in _SENT_RE.finditer(text):
            s = m.group(0).strip()
            if len(s) < 6:
                continue
            ns = _norm(s)
            if ns and (q in ns or ns in q):
                hits += 1
        return hits == 1

    dg = (decl.get("deterministic_gate") or {})
    keys = tuple(dg.get("quote_keys") or _SOURCE_QUOTE_KEYS_DEFAULT)
    book = (docs or {}).get("_book")
    if not book:
        return {"issues": [f"{PREFIX}源门缺原文——docs['_book'] 未注入（runner 接线缺失）"],
                "scene_scope": []}
    doc = doc if isinstance(doc, dict) else {}
    found: list = []
    _collect_quote_strings(doc, keys, "$", found)
    issues: list[str] = []
    seen: set = set()
    for path, quote in found:
        q = (quote or "").strip()
        if len(q) < _MIN_QUOTE_CHARS or q in seen:
            continue
        seen.add(q)
        if q in book:
            continue                                   # 逐字命中
        if _align(q, book):
            continue                                   # 宽松唯一命中（标点/空白差异）
        issues.append(
            f"{PREFIX}源核验不过：{path} 的引文不在原文中——"
            f"「{q[:_MAX_REPORT_CHARS]}{'…' if len(q) > _MAX_REPORT_CHARS else ''}」"
            f"（禁止编造原文，改成逐字引用或删除）")
    return {"issues": issues, "scene_scope": []}
