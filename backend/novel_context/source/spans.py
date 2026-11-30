# -*- coding: utf-8 -*-
"""证据片段：原文区间 + 指纹 + 锚点（Rev.1.0 §2.2 / §4）。

一个 Span 回答三个问题：
1. **引了哪段**——``[start_offset, end_offset)``（code point）
2. **引的是不是那段的原文**——``quote_hash`` 指纹，位置漂移也不影响判定
3. **原文改了以后这段还在不在**——``prefix_anchor`` / ``suffix_anchor`` 前后锚点

核心纪律：*检索命中 ≠ 事实正确*。检索只负责给出候选 Span，
"这段到底是不是原文"必须由本模块的程序校验回答，不允许靠模型自述。
"""

from __future__ import annotations

from dataclasses import dataclass

from novel_context.positions import quote_hash, sha256_hex

# 前后锚点长度（code point）——够短能定位，够长能抗相邻文本变动
ANCHOR_LEN = 16


@dataclass(frozen=True)
class EvidenceSpan:
    """指向原文某个区间的可校验引用。"""

    span_id: str
    node_id: str
    start_offset: int
    end_offset: int
    quote: str
    quote_hash: str
    prefix_anchor: str
    suffix_anchor: str
    source_version_id: str

    def to_dict(self) -> dict:
        return {
            "span_id": self.span_id,
            "node_id": self.node_id,
            "start_offset": self.start_offset,
            "end_offset": self.end_offset,
            "quote": self.quote,
            "quote_hash": self.quote_hash,
            "prefix_anchor": self.prefix_anchor,
            "suffix_anchor": self.suffix_anchor,
            "source_version_id": self.source_version_id,
        }

    @classmethod
    def from_dict(cls, data: dict) -> "EvidenceSpan":
        return cls(
            span_id=str(data.get("span_id") or ""),
            node_id=str(data.get("node_id") or ""),
            start_offset=int(data.get("start_offset") or 0),
            end_offset=int(data.get("end_offset") or 0),
            quote=str(data.get("quote") or ""),
            quote_hash=str(data.get("quote_hash") or ""),
            prefix_anchor=str(data.get("prefix_anchor") or ""),
            suffix_anchor=str(data.get("suffix_anchor") or ""),
            source_version_id=str(data.get("source_version_id") or ""),
        )


@dataclass(frozen=True)
class SpanCheck:
    """校验结果。``ok=False`` 时 ``status`` 给出机器可读的失败码。"""

    ok: bool
    status: str
    actual_text: str = ""
    detail: str = ""

    @property
    def failure_code(self) -> str | None:
        return None if self.ok else self.status


@dataclass(frozen=True)
class RelocationResult:
    """原文改动后的重新定位结果。"""

    status: str  # unchanged | relocated | ambiguous | drifted | not_found
    start_offset: int | None = None
    end_offset: int | None = None
    span: EvidenceSpan | None = None
    candidates: int = 0
    detail: str = ""


def make_span(
    text: str,
    start: int,
    end: int,
    *,
    node_id: str,
    source_version_id: str,
    anchor_len: int = ANCHOR_LEN,
) -> EvidenceSpan:
    """从原文区间构造 Span（含指纹与锚点）。"""
    if start < 0 or end <= start or end > len(text):
        raise ValueError(f"非法区间 [{start}, {end})，文本长度 {len(text)}")
    quote = text[start:end]
    prefix = text[max(0, start - anchor_len):start]
    suffix = text[end:end + anchor_len]
    span_id = f"SPAN_{sha256_hex(f'{source_version_id}|{node_id}|{start}|{end}|{quote}')[:12]}"
    return EvidenceSpan(
        span_id=span_id,
        node_id=node_id,
        start_offset=start,
        end_offset=end,
        quote=quote,
        quote_hash=quote_hash(quote),
        prefix_anchor=prefix,
        suffix_anchor=suffix,
        source_version_id=source_version_id,
    )


def rebind_span(span: EvidenceSpan, source_version_id: str, text: str | None = None) -> EvidenceSpan:
    """把 Span 重绑定到另一个原文版本（坐标与内容不变，版本身份变）。

    用于"语义分析复用、原文证据重新绑定"：V1 的理解结论在 V2 里继续成立，
    但它引用的 Span 必须指向 V2 的原文。
    """
    if source_version_id == span.source_version_id:
        return span
    fingerprint = "|".join([
        source_version_id, span.node_id,
        str(span.start_offset), str(span.end_offset), span.quote,
    ])
    return EvidenceSpan(
        span_id=f"SPAN_{sha256_hex(fingerprint)[:12]}",
        node_id=span.node_id,
        start_offset=span.start_offset,
        end_offset=span.end_offset,
        quote=span.quote,
        quote_hash=span.quote_hash,
        prefix_anchor=span.prefix_anchor,
        suffix_anchor=span.suffix_anchor,
        source_version_id=source_version_id,
    )


def verify_span(text: str, span: EvidenceSpan, *,
                source_version_id: str | None = None) -> SpanCheck:
    """程序校验：这段引用是不是原文。

    两个层次（审计 F-07 / P2 契约 §Source Integrity）：
    1. **版本一致**——传入 ``source_version_id`` 时先比对版本，不一致直接失败；
       不一致就继续往下比，迟早会因为文本不同而失败，但失败原因会指向
       "版本错配"而不是"内容对不上"。
    2. **内容一致**——区间取出的文本 == 引用内容，且指纹相符。

    失败码与设计 §11.1 的 Source Gate 对齐：
    ``SOURCE_VERSION_MISMATCH`` / ``SPAN_OUT_OF_RANGE`` /
    ``SPAN_TEXT_MISMATCH`` / ``SPAN_HASH_MISMATCH``。
    """
    if source_version_id is not None and source_version_id != span.source_version_id:
        return SpanCheck(
            False, "SOURCE_VERSION_MISMATCH",
            detail=(f"Span 绑定版本 {span.source_version_id}，"
                    f"当前原文版本 {source_version_id}"))
    if span.start_offset < 0 or span.end_offset <= span.start_offset:
        return SpanCheck(False, "SPAN_OUT_OF_RANGE", detail="span 区间非法")
    if span.end_offset > len(text):
        return SpanCheck(
            False, "SPAN_OUT_OF_RANGE",
            detail=f"span 终点 {span.end_offset} 超出原文长度 {len(text)}")
    actual = text[span.start_offset:span.end_offset]
    if actual != span.quote:
        return SpanCheck(
            False, "SPAN_TEXT_MISMATCH", actual_text=actual,
            detail="区间取出的文本与引用内容不一致")
    if quote_hash(actual) != span.quote_hash:
        return SpanCheck(
            False, "SPAN_HASH_MISMATCH", actual_text=actual,
            detail="引用指纹与文本不一致")
    return SpanCheck(True, "verified", actual_text=actual)


def _find_all(haystack: str, needle: str) -> list[int]:
    """全部出现位置（允许重叠）。"""
    if not needle:
        return []
    out: list[int] = []
    idx = haystack.find(needle)
    while idx != -1:
        out.append(idx)
        idx = haystack.find(needle, idx + 1)
    return out


def _anchor_score(text: str, start: int, end: int, span: EvidenceSpan) -> int:
    """候选位置的锚点贴合度（越大越像原来那一处）。"""
    score = 0
    prefix = span.prefix_anchor
    if prefix:
        before = text[max(0, start - len(prefix)):start]
        # 从右往左比（越靠近引用点越可信）
        for i in range(1, min(len(prefix), len(before)) + 1):
            if prefix[-i] != before[-i]:
                break
            score += 1
    suffix = span.suffix_anchor
    if suffix:
        after = text[end:end + len(suffix)]
        for i in range(min(len(suffix), len(after))):
            if suffix[i] != after[i]:
                break
            score += 1
    return score


def relocate_span(
    new_text: str,
    span: EvidenceSpan,
    *,
    source_version_id: str | None = None,
    anchor_len: int = ANCHOR_LEN,
) -> RelocationResult:
    """原文改动后重新定位。

    顺序：原坐标直读 → 全文唯一命中 → 多命中用锚点消歧 → 只剩锚点（内容已变）
    → 找不到。**任何一步都不接受"看起来差不多"的定位**——必须重新核验指纹。

    **版本绑定规则**（审计 F-06）：重定位得到的新坐标属于**新原文**，
    因此必须显式传入 ``source_version_id`` 才会产出 Span。
    不传时返回 ``span=None`` 并说明原因——**禁止静默沿用旧版本 id**
    （那会造成"新坐标 + 旧版本身份"的自相矛盾，污染历史证据）。
    """
    check = verify_span(new_text, span)
    if check.ok:
        if source_version_id and source_version_id != span.source_version_id:
            return RelocationResult(
                "unchanged", span.start_offset, span.end_offset,
                rebind_span(span, source_version_id), 1,
                detail="原坐标仍有效，已重绑定到目标版本")
        return RelocationResult("unchanged", span.start_offset, span.end_offset, span, 1)

    occurrences = _find_all(new_text, span.quote)
    if len(occurrences) == 1:
        s = occurrences[0]
        e = s + len(span.quote)
        if not source_version_id:
            return RelocationResult(
                "relocated", s, e, None, 1,
                detail="位置已确定，但未指定目标版本——不产出 Span（避免新坐标挂旧版本）")
        moved = make_span(
            new_text, s, e,
            node_id=span.node_id,
            source_version_id=source_version_id,
            anchor_len=anchor_len,
        )
        if verify_span(new_text, moved).ok:
            return RelocationResult("relocated", s, e, moved, 1, detail="唯一命中，已重新核验指纹")
        return RelocationResult("not_found", None, None, None, 1, detail="命中后指纹核验失败")

    if len(occurrences) > 1:
        scored = sorted(
            ((_anchor_score(new_text, s, s + len(span.quote), span), s) for s in occurrences),
            key=lambda x: (-x[0], x[1]),
        )
        best_score, best_start = scored[0]
        runner_up = scored[1][0] if len(scored) > 1 else -1
        if best_score > runner_up and best_score > 0:
            s = best_start
            e = s + len(span.quote)
            if not source_version_id:
                return RelocationResult(
                    "relocated", s, e, None, len(occurrences),
                    detail="多命中，已按锚点消歧，但未指定目标版本——不产出 Span")
            moved = make_span(
                new_text, s, e,
                node_id=span.node_id,
                source_version_id=source_version_id,
                anchor_len=anchor_len,
            )
            if verify_span(new_text, moved).ok:
                return RelocationResult(
                    "relocated", s, e, moved, len(occurrences),
                    detail=f"多命中，按锚点消歧（贴合度 {best_score}）")
        return RelocationResult(
            "ambiguous", None, None, None, len(occurrences),
            detail="多命中且锚点无法区分，需人工确认")

    # 引用内容本身已不在原文里——锚点还在说明周边存活，但内容被改
    if span.prefix_anchor and _find_all(new_text, span.prefix_anchor):
        return RelocationResult(
            "drifted", None, None, None, 0,
            detail="锚点仍在但引用内容已改变，需重新分析该事实")

    return RelocationResult("not_found", None, None, None, 0, detail="引用在当前原文版本中找不到")
