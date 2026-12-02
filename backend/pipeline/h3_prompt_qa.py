# -*- coding: utf-8 -*-
"""H3 提示词确定性 QA（2026-12-01，吸收官方 H3 契约 + T8 插件 QA 思路后原生实现）。

只做**规则可判定**的检查，不调 LLM、不复制插件代码（其 LICENSE 禁止复制）。
- severity=error：程序门接入（h3prompt.program_gate），当前项目数据必须能过；
- severity=warning/advisory：增强回环（prompt_enhance）用——改写后出现建议项
  触发一次修复重试，仍不过则诚实失败，不静默用原文顶替。

字段/规则来源：官方 MiniMax-H3 skill（h3-prompt-writing，T8 插件随包 NOTICE）
的 <Picture>/<Video>/<Audio> 标签、retention 四标记、说话人编号、时间码口径。
"""

from __future__ import annotations

import re

FIELDS = ("subject_definitions", "summary", "retention_analysis",
          "detailed_description", "overall_soundscape", "non_diegetic_music")
RETENTION_MARKERS = ("fully_preserved", "partially_preserved",
                     "attribute_transfer", "weak_reference")
SHOT_RE = re.compile(r"\[\s*Shot\s*(\d+)\s*\]")
TIME_RE = re.compile(r"\bAt\s+(\d{2}):(\d{2})\.(\d{3})\b")
LABEL_RE = re.compile(r"<(Picture|Video|Audio|Subject)\s+(\d+)\s*>")
SPEAKER_RE = re.compile(r"\(\s*S\d+(?:\s*,\s*S\d+)*\s*\)")


def _issue(code: str, severity: str, message: str) -> dict:
    return {"code": code, "severity": severity, "message": message}


def _sections(text: str) -> dict[str, str]:
    """六段字段 → 字段体（截取到下一个顶层字段或文本末）。"""
    hits = []
    for name in FIELDS:
        m = re.search(r"^[ \t]*" + name + r"\s*:[ \t]*", text, re.I | re.M)
        if m:
            hits.append((m.start(), m.end(), name))
    hits.sort()
    return {name: text[end: (hits[i + 1][0] if i + 1 < len(hits) else len(text))]
            for i, (_, end, name) in enumerate(hits)}


def check_prompt(text: str, *, duration: float | None = None,
                 shot_count: int | None = None) -> list[dict]:
    """H3 提示词 QA。返回 [{code,severity,message}]，无问题返回 []。"""
    text = str(text or "")
    out: list[dict] = []
    if not text.strip():
        return [_issue("empty_prompt", "error", "提示词为空")]
    sec = _sections(text)

    # 1) 六段字段存在与顺序（error，增强回环也要守）
    idx = [text.find(f + ":") for f in FIELDS]
    if min(idx) < 0:
        out.append(_issue("h3_missing_core_fields", "error",
                          "H3 六段字段缺失（subject_definitions → … → non_diegetic_music）"))
    elif idx != sorted(idx):
        out.append(_issue("h3_field_order", "error", "H3 六段顺序错乱"))

    shots = [int(m.group(1)) for m in SHOT_RE.finditer(text)]
    if not shots:
        out.append(_issue("h3_missing_first_shot", "error", "detailed_description 没有 [Shot 1] 段落"))
    elif shots[0] != 1:
        out.append(_issue("h3_shot_sequence", "error", f"[Shot] 编号从 {shots[0]} 起，应从 1 起"))
    if shot_count and shots and len(set(shots)) != shot_count:
        out.append(_issue("shot_count_mismatch", "error",
                          f"[Shot] 段数 {len(set(shots))} ≠ 分镜切数 {shot_count}"))

    # 2) 时间码：递增 + 时长预算（error）。首镜无时间码是本仓既定格式，不强制补。
    cuts = [(int(m.group(1)) * 60 + int(m.group(2)) + int(m.group(3)) / 1000.0,
             m.start())
            for m in TIME_RE.finditer(text)]
    times = [t for t, _ in cuts]
    if any(b <= a for a, b in zip(times, times[1:])):
        out.append(_issue("non_monotonic_timecodes", "error", "切镜时间码非严格递增"))
    if duration and any(t >= float(duration) for t in times):
        out.append(_issue("duration_budget", "error",
                          f"切镜时间码到达/超过成片终点 {float(duration):.3f}s"))

    # 3) 参考标签：定义唯一性（error）；正文引用未定义（advisory——声明行用标签不在此列）
    subj = sec.get("subject_definitions", "")
    defs: dict[tuple[str, str], int] = {}
    for m in LABEL_RE.finditer(subj):
        key = (m.group(1), m.group(2))
        defs[key] = defs.get(key, 0) + 1
    dup = [f"<{k[0]} {k[1]}>" for k, n in defs.items() if n > 1]
    if dup:
        out.append(_issue("h3_duplicate_definition", "error",
                          f"subject_definitions 重复定义：{', '.join(dup[:5])}"))
    body = sec.get("detailed_description", "")
    used = {(m.group(1), m.group(2)) for m in LABEL_RE.finditer(body)}
    undef = [f"<{k[0]} {k[1]}>" for k in sorted(used) if k not in defs]
    if undef:
        out.append(_issue("h3_undefined_reference", "advisory",
                          f"detailed_description 引用未在 subject_definitions 定义的标签："
                          f"{', '.join(undef[:5])}"))

    # 4) retention_analysis：四标记 + 不写说话人号（error）——官方硬规则
    ret = sec.get("retention_analysis", "")
    for line in ret.splitlines():
        ls = line.strip()
        if not ls.startswith("<"):
            continue
        if SPEAKER_RE.search(ls):
            out.append(_issue("h3_speaker_in_retention", "error",
                              "retention_analysis 不得出现说话人编号 (Sx)：" + ls[:60]))
            break
        if not any(mk in ls for mk in RETENTION_MARKERS):
            out.append(_issue("h3_retention_marker", "error",
                              "retention 标记须为 four official values 之一："
                              + ls[:60]))
            break

    # 5) <cutoff> 只在成片结尾（error）；<scenetrans> 跨切提示（advisory）
    last_shot = max((m.start() for m in SHOT_RE.finditer(text)), default=-1)
    for m in re.finditer(r"<cutoff\s*>", text, re.I):
        if m.start() < last_shot:
            out.append(_issue("h3_cutoff_misplaced", "error", "<cutoff> 出现在末镜之前（仅结尾截断可用）"))
            break
    if "<scenetrans>" in body and body.count("<scenetrans>") % 2:
        out.append(_issue("h3_scenetrans_pair", "advisory",
                          "<scenetrans> 应成对包住跨切对白的两侧"))

    # 6) 时长对齐句 / 描述密度（advisory——不阻断生成）
    if duration and sec.get("detailed_description") \
            and not re.search(r"aligns?\s+with\s+the\s+[\d.]+\s*(?:-second\s+)?mark", text, re.I):
        out.append(_issue("h3_alignment", "advisory",
                          f"末参考/末镜未显式对齐 {float(duration):.2f}s 时点"))
    if re.search(r"\b(?:cinematic|beautiful|stunning|gorgeous)\b", body, re.I):
        out.append(_issue("h3_descriptive_language", "advisory",
                          "出现抽象赞美词——优先写可见/可听的具体细节"))
    return out


# 程序门只接错误级；建议项交给增强回环，避免既有项目被建议卡住
GATE_ERROR_CODES = {
    "empty_prompt", "h3_missing_core_fields", "h3_field_order",
    "h3_missing_first_shot", "h3_shot_sequence", "shot_count_mismatch",
    "non_monotonic_timecodes", "duration_budget", "h3_duplicate_definition",
    "h3_speaker_in_retention", "h3_retention_marker", "h3_cutoff_misplaced",
}


def gate_issues(text: str, *, duration: float | None = None,
                shot_count: int | None = None) -> list[str]:
    """供 h3prompt.program_gate 使用：只回错误级问题描述。"""
    return [f"{i['code']}：{i['message']}" for i in check_prompt(
        text, duration=duration, shot_count=shot_count)
        if i["severity"] == "error" and i["code"] in GATE_ERROR_CODES]
