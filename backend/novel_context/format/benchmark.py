# -*- coding: utf-8 -*-
"""五种文档格式 × 7 项指标的评测（P0-1E-6 / 审计 F-14）。

对每个样本跑**两条路径**：内置固定规则（``structure-v3``）与 Profile 驱动
（用样本自带的"正确的格式判断"过一遍真实的发现 → 编译 → 解析流程）。
格式侦察文档 §7 的 7 项指标，逐项落成可计算的数（**越高越好**）：

=====  ==========================  =====================================================
 #     指标                        怎么算
=====  ==========================  =====================================================
 1     真实章节识别准确率          被判成叙事类型的标题里，真标题占多少（精确率）；
                                   真标题里被认出来的占多少（召回率）。盲区不计入召回，单独上报
 2     非正文区域误识别率          书名 / 简介 / 人物表 / 目录 / 附录这些区域，
                                   没被当成标题、也没落进任何分析单元的比例
 3     标题层级准确率              每个真标题的父节点与真值一致的比例
 4     正文起始位置准确率          第一个叙事节点是否正好落在标定的正文起点
 5     段落边界回读准确率          每个段落按 offset 回读都与自身文本逐字一致的比例
 6     结构不确定性是否被正确保留  没通过编译的规则都进了 uncertain_patterns；
                                   没被解析成节点的候选标题都被校验报告上报；
                                   没进任何单元的正文都被列进 uncovered（没有静默丢失）
 7     模型判断与程序解析的一致性  模型对每个候选标题给出的类型，与程序最终解析出的
                                   节点类型一致的比例（只有 Profile 路径有）
=====  ==========================  =====================================================

第 6 项里的"没有静默丢失"两条路径都算；规则保留与漏识别上报只有 Profile 路径有
（固定规则路径没有模型规则）。第 7 项用的是**编写的正确判断**，所以它衡量的是
"程序有没有忠实执行模型的格式判断"，以及 Profile 路径在理想判断下能到多高——
**它不代表真实模型的表现**（那要 F-15 的真实 LLM 实测）。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from novel_context.format.compiler import KNOWN_SPECIAL_KEYWORDS
from novel_context.format.discovery import discover_format, validate_structure
from novel_context.format.profile import DocumentFormatProfile
from novel_context.format.samples import SAMPLES, FormatSample
from novel_context.format.scanner import line_spans, scan_document, strip_markup
from novel_context.positions import normalize_text
from novel_context.source.structure import (
    NODE_BODY_ROOT,
    NODE_DOCUMENT,
    NODE_TYPES,
    NODE_SCENE,
    build_structure,
)
from novel_context.understanding.units import (
    STRONG_NARRATIVE_TYPES,
    WEAK_NARRATIVE_TYPES,
    build_analysis_units,
)

BENCHMARK_VERSION = "format-benchmark-v1"

PATH_FIXED = "fixed"          # 内置固定规则
PATH_PROFILE = "profile"      # Profile 驱动（脚本化的正确格式判断）
PATHS = (PATH_FIXED, PATH_PROFILE)

# 被判成"叙事内容"的节点类型：书名、人物表、附录、正文根标记都不算"章"。
# 场景节点（标题是 `***`）也不在这里——它由"分隔符识别"单独衡量。
HEADING_TYPES = frozenset((STRONG_NARRATIVE_TYPES | WEAK_NARRATIVE_TYPES)
                          - {NODE_BODY_ROOT, NODE_SCENE})
UNNAMED_PATTERNS = ("implicit_document", "none")      # 没有自己标题行的节点

METRIC_NAMES = (
    "heading_precision", "heading_recall", "non_body_excluded", "hierarchy",
    "body_start", "paragraph_readback", "uncertainty_preserved", "model_parse_consistency",
)


@dataclass
class SampleResult:
    sample_id: str
    title: str
    path: str
    parser_version: str = ""
    metrics: dict = field(default_factory=dict)
    facts: dict = field(default_factory=dict)

    def to_dict(self) -> dict:
        return {"sample_id": self.sample_id, "title": self.title, "path": self.path,
                "parser_version": self.parser_version,
                "metrics": dict(self.metrics), "facts": dict(self.facts)}


# ---------------------------------------------------------------- 脚本化的"正确判断"

_ASSIGNMENT_RE = re.compile(r"^- (HDG_\d+) \| 行 \d+ \| 形状 [\w,]+ \| 原文：(.*)$", re.MULTILINE)


def scripted_model(sample: FormatSample):
    """对一个**正确的**格式侦察模型的回答的脚本化表达。

    只用扫描结果里真实出现的候选标题 ID；每条赋值的类型与规则取自样本的标准答案。
    """
    def caller(system: str, user: str) -> dict:
        assignments, body_start = [], None
        types = []
        for hid, raw in _ASSIGNMENT_RE.findall(user):
            line = raw.strip()
            # 分隔符行（`***`）不能走 strip_markup——强调号会被剥成空串
            hit = next((j for j in sample.judgment if j[0] in (line, strip_markup(line))), None)
            if hit is None:
                continue
            _, proposed, rule = hit
            assignments.append({"candidate_heading_id": hid, "proposed_type": proposed,
                                "rule": dict(rule), "confidence": 0.95})
            if proposed not in types:
                types.append(proposed)
            if hit[0] == sample.body_start_title:
                body_start = hid
        return {"document_type": "fiction_narrative", "hierarchy": types,
                "heading_type_assignments": assignments,
                "special_section_assignments": [],
                "body_start": {"candidate_heading_id": body_start} if body_start else None,
                "story_profile": {}}
    return caller


def profile_for(sample: FormatSample, text: str) -> DocumentFormatProfile:
    """走真实的发现流程（提示词 → 校验 → 编译 → Profile），只是模型换成脚本。"""
    return discover_format(
        text, "V1", caller=scripted_model(sample), canonical_text_hash="sha256:benchmark",
        model_id="scripted/correct-judgment", generation_config={},
        allowed_node_types=frozenset(NODE_TYPES),
        known_special_keywords=KNOWN_SPECIAL_KEYWORDS).profile


# ---------------------------------------------------------------- 评测

def _line_offset(text: str, title: str) -> int | None:
    """标题行的起始 offset（整行等于标题，或 markdown 标题去掉 # 与强调号后等于标题）。"""
    for start, _end, raw in line_spans(text):
        stripped = raw.strip()
        if stripped == title or strip_markup(stripped) == title:
            return start
    return None


def _merge(intervals) -> list[tuple[int, int]]:
    out: list[list[int]] = []
    for s, e in sorted(intervals):
        if s >= e:
            continue
        if out and s <= out[-1][1]:
            out[-1][1] = max(out[-1][1], e)
        else:
            out.append([s, e])
    return [(s, e) for s, e in out]


def _ratio(good: int, total: int, empty: float = 1.0) -> float:
    return empty if total == 0 else good / total


def evaluate(sample: FormatSample, *, path: str, profile=None, text: str | None = None) -> SampleResult:
    """对一个样本的一条解析路径算 7 项指标。"""
    if path not in PATHS:
        raise ValueError(f"未知路径：{path!r}")
    text = text if text is not None else normalize_text(sample.text)
    scan = scan_document(text, "V1")
    if path == PATH_PROFILE and profile is None:
        profile = profile_for(sample, text)
    structure = build_structure(text, "V1", format_profile=profile)
    manifest = build_analysis_units(structure, text)
    nodes = list(structure.nodes)
    titled = [n for n in nodes if n.heading_pattern not in UNNAMED_PATTERNS]
    metrics: dict = {}
    facts: dict = {}

    # ---- 1. 真实章节识别：精确率 / 召回率 ----
    detected = [n.title for n in titled if n.node_type in HEADING_TYPES]
    labeled = [t for t, _kind in sample.narrative_headings]
    remaining = list(detected)
    hits = 0
    for t in labeled:
        if t in remaining:
            remaining.remove(t)
            hits += 1
    metrics["heading_precision"] = _ratio(hits, len(detected))
    metrics["heading_recall"] = _ratio(hits, len(labeled))
    facts["headings_detected"] = detected
    facts["headings_missed"] = [t for t in labeled if t not in detected]
    facts["headings_false"] = remaining
    facts["blind_spots"] = [b for b in sample.blind_spots
                            if b not in [h.title for h in scan.headings]]

    # ---- 2. 非正文区域没被误识别 ----
    clean = total = 0
    facts["non_body_misrecognized"] = []
    for title in sample.non_body_titles:
        off = _line_offset(text, title)
        if off is None:
            continue
        total += 1
        as_heading = any(n.start_offset == off and n.node_type in HEADING_TYPES for n in nodes)
        in_unit = any(u.start_offset <= off < u.end_offset for u in manifest.units)
        if as_heading or in_unit:
            facts["non_body_misrecognized"].append(title)
        else:
            clean += 1
    metrics["non_body_excluded"] = _ratio(clean, total)

    # ---- 3. 标题层级 ----
    ok = 0
    for child, parent_title in sample.parents:
        node = next((n for n in titled if n.title == child), None)
        if node is None:
            continue
        parent = structure.node_by_id(node.parent_id) if node.parent_id else None
        if parent_title is None:
            # 上面没有正文类的父节点：顶层，或者直接挂在书名节点下面
            good = parent is None or parent.heading_pattern in UNNAMED_PATTERNS \
                or parent.node_type == NODE_DOCUMENT
        else:
            good = parent is not None and parent.title == parent_title
        ok += bool(good)
    metrics["hierarchy"] = _ratio(ok, len(sample.parents))

    # ---- 4. 正文起点 ----
    if sample.body_start_title is None:
        good = bool(manifest.units) and manifest.units[0].start_offset == 0
    else:
        off = _line_offset(text, sample.body_start_title)
        first = next((n for n in nodes
                      if n.node_type in HEADING_TYPES or n.node_type == NODE_BODY_ROOT), None)
        good = off is not None and first is not None and first.start_offset == off
    metrics["body_start"] = 1.0 if good else 0.0

    # ---- 5. 段落边界回读 ----
    good = sum(1 for p in structure.paragraphs if text[p.start_offset:p.end_offset] == p.text)
    metrics["paragraph_readback"] = _ratio(good, len(structure.paragraphs))

    # ---- 6. 结构不确定性是否被正确保留 ----
    kept = []
    intervals = [(u.start_offset, u.end_offset) for u in manifest.units]
    for entry in manifest.uncovered:
        for pid in entry.get("paragraph_ids") or ():
            p = structure.paragraph_by_id(pid)
            if p is not None:
                intervals.append((p.start_offset, p.end_offset))
    for p in structure.paragraphs:               # 标题行不是正文，但也不该无影无踪
        if p.is_heading:
            intervals.append((p.start_offset, p.end_offset))
    covered = _merge(intervals)
    non_ws = [i for i, ch in enumerate(text) if not ch.isspace()]
    outside = sum(1 for i in non_ws if not any(s <= i < e for s, e in covered))
    kept.append(1.0 - _ratio(outside, len(non_ws), 0.0))          # 没有静默丢失的正文
    if path == PATH_PROFILE and profile is not None:
        rules = list(profile.heading_rules) + list(profile.special_sections)
        bad = [r for r in rules if r.usable is False and r.status == "uncertain"]
        reported = {p.get("rule_id") for p in profile.uncertain_patterns}
        kept.append(_ratio(sum(1 for r in bad if r.rule_id in reported), len(bad)))
        report = validate_structure(text, structure, scan=scan)
        node_starts = {n.start_offset for n in nodes}
        orphan = [h for h in scan.headings if h.start_offset not in node_starts]
        flagged = {u["candidate_heading_id"] for u in report.unrecognized_heading_lines}
        kept.append(_ratio(sum(1 for h in orphan if h.candidate_heading_id in flagged), len(orphan)))
    metrics["uncertainty_preserved"] = sum(kept) / len(kept)
    facts["dropped_chars"] = outside

    # ---- 7. 模型判断 vs 程序解析 ----
    if path == PATH_PROFILE:
        agree = total = 0
        not_candidates = []        # 判断指向的行根本不是候选：模型看不到它，这条判断不会被发出来
        unrealized = []            # 判断发出了，程序却没有落实成对应类型的节点
        by_start = {n.start_offset: n for n in nodes}
        candidate_starts = {h.start_offset for h in scan.headings}
        for title, proposed, _rule in sample.judgment:
            off = _line_offset(text, title)
            if off is None or off not in candidate_starts:
                not_candidates.append(title)
                continue
            total += 1
            node = by_start.get(off)
            if node is not None and node.node_type == proposed:
                agree += 1
            else:
                # 没落实成节点（规则没通过编译）、或落实成了别的类型，都算不一致——
                # 不能把"没解析出来"从分母里剔掉，那会让一致性虚高
                unrealized.append(f"{title}→{node.node_type if node else None}(应为 {proposed})")
        metrics["model_parse_consistency"] = _ratio(agree, total)
        facts["judgment_unrealized"] = unrealized
        facts["judgment_not_candidates"] = not_candidates
    else:
        metrics["model_parse_consistency"] = None

    facts["units"] = {u.unit_id: u.unit_type for u in manifest.units}
    facts["uncovered"] = sorted({(x["node_type"], x["reason"]) for x in manifest.uncovered})
    facts["toc_paragraphs_in_units"] = sum(len(x["paragraph_ids"]) for x in manifest.toc_paragraphs)
    facts["scene_nodes"] = sum(1 for n in nodes if n.node_type == NODE_SCENE)
    facts["separators_expected"] = sample.separators
    if path == PATH_PROFILE and profile is not None:
        facts["uncertain_rules"] = len(profile.uncertain_patterns)
    return SampleResult(sample.sample_id, sample.title, path, structure.parser_version, metrics, facts)


def run_benchmark(sample_ids=None) -> list[SampleResult]:
    """五个样本 × 两条路径。"""
    wanted = set(sample_ids) if sample_ids else None
    out = []
    for sample in SAMPLES:
        if wanted is not None and sample.sample_id not in wanted:
            continue
        text = normalize_text(sample.text)
        out.append(evaluate(sample, path=PATH_FIXED, text=text))
        out.append(evaluate(sample, path=PATH_PROFILE, text=text))
    return out


def summarize(results: list[SampleResult]) -> dict:
    """按路径汇总（宏平均：每个样本等权；None = 该路径没有这项，不计入）。"""
    summary: dict = {"benchmark_version": BENCHMARK_VERSION, "by_path": {}}
    for path in PATHS:
        rows = [r for r in results if r.path == path]
        metrics = {}
        for name in METRIC_NAMES:
            values = [r.metrics[name] for r in rows if r.metrics.get(name) is not None]
            metrics[name] = round(sum(values) / len(values), 4) if values else None
        summary["by_path"][path] = {
            "parser_version": rows[0].parser_version if rows else "",
            "samples": len(rows), "metrics": metrics,
            "blind_spots": sorted({b for r in rows for b in r.facts.get("blind_spots", [])}),
            "dropped_chars": sum(r.facts.get("dropped_chars", 0) for r in rows),
        }
    summary["samples"] = [r.to_dict() for r in results]
    return summary


def format_table(summary: dict) -> str:
    """人看的表。"""
    labels = {
        "heading_precision": "章节精确率", "heading_recall": "章节召回率",
        "non_body_excluded": "非正文排除率", "hierarchy": "层级准确率",
        "body_start": "正文起点", "paragraph_readback": "段落回读",
        "uncertainty_preserved": "不确定性保留", "model_parse_consistency": "模型/程序一致",
    }
    lines = [f"{'指标':<14}{'固定规则':>10}{'Profile':>10}"]
    fixed = summary["by_path"][PATH_FIXED]["metrics"]
    prof = summary["by_path"][PATH_PROFILE]["metrics"]

    def cell(v) -> str:
        return "   —" if v is None else f"{v * 100:8.1f}%"

    for name in METRIC_NAMES:
        lines.append(f"{labels[name]:<14}{cell(fixed[name]):>10}{cell(prof[name]):>10}")
    lines.append("")
    for path, label in ((PATH_FIXED, "固定规则"), (PATH_PROFILE, "Profile")):
        info = summary["by_path"][path]
        lines.append(f"{label}（{info['parser_version']}）：盲区 {len(info['blind_spots'])} 个，"
                     f"静默丢失正文 {info['dropped_chars']} 字")
    return "\n".join(lines)
