# -*- coding: utf-8 -*-
"""受限规则编译器：模型提出的"规则类型" → 可执行的匹配器（P0-1E Step 2）。

**核心纪律：绝不执行模型返回的任意正则。**

模型返回的正则即使通过了"语法检查 + 无嵌套量词检查"，也无法保证没有
灾难性回溯——回溯风险来自语义组合，不只是量词嵌套。
因此本模块采取更靠前的做法：

> **模型只能选择受限的 ``rule_type``，并填写受限的字段；
> 匹配器由 Python 内置模板生成，模型无法注入任意正则源码。**

支持的 ``rule_type``（第一版六种）：

======================  ========================================================
rule_type               字段
======================  ========================================================
markdown_heading        ``markdown_level``（1..6）
numbered_heading        ``number_style`` / ``prefix`` / ``suffix`` /
                        ``optional_suffix``
exact_heading           ``text``
keyword_heading        ``keywords``（1..8 条）
scene_separator         ``marker``
known_special_section   ``keyword``（必须取自内置已知特殊章节词表）
======================  ========================================================

模型如果直接给出 ``pattern`` / ``regex`` 字段，
**一律拒绝**并转入 ``uncertain_patterns``（需人工复核），**不执行**。

编译流程（每条规则独立判定，未通过的绝不静默丢弃）：

1. **结构检查**——``rule_type`` 合法、字段合法、``node_type`` 在允许集合内；
2. **语法检查**——由模板生成的正则必须能编译；
3. **安全检查**——生成结果再做一次嵌套量词防御性扫描（模板本不该触发）；
4. **规模检查**——在全文候选标题上试跑：0 命中 → 不确定；命中过宽 → 不确定；
5. **误匹配抽检**——模型给的 ``examples`` 必须被本规则匹配。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, replace

# 编译器版本：规则语义变了必须升版本
COMPILER_VERSION = "format-rule-compiler-v1"

# ---- 受限 rule_type 白名单 ----
RULE_MARKDOWN_HEADING = "markdown_heading"
RULE_NUMBERED_HEADING = "numbered_heading"
RULE_EXACT_HEADING = "exact_heading"
RULE_KEYWORD_HEADING = "keyword_heading"
RULE_SCENE_SEPARATOR = "scene_separator"
RULE_KNOWN_SPECIAL_SECTION = "known_special_section"

RULE_TYPES = (
    RULE_MARKDOWN_HEADING,
    RULE_NUMBERED_HEADING,
    RULE_EXACT_HEADING,
    RULE_KEYWORD_HEADING,
    RULE_SCENE_SEPARATOR,
    RULE_KNOWN_SPECIAL_SECTION,
)

# ---- 规则状态 ----
STATUS_COMPILED = "compiled"
STATUS_UNCERTAIN = "uncertain"
STATUS_REJECTED = "rejected"

# ---- 规则种类 ----
KIND_HEADING = "heading"
KIND_SEPARATOR = "separator"

# ---- 规模与安全上限 ----
MAX_RULES = 64            # 单个 Profile 的规则条数上限
MAX_REGEX_LEN = 200       # 生成正则源码长度上限
MAX_TITLE_CHARS = 60      # exact/keyword 文本长度上限
MAX_KEYWORDS = 8
MAX_SUFFIX_CHARS = 4
MAX_PREFIX_CHARS = 8
TOO_BROAD_RATIO = 0.5     # 命中数 / **原文总行数** 超过此比例 → 过宽
SAMPLE_CHECK_SIZE = 5     # 误匹配抽检条数

# ---- 编号词表 ----
_CN_NUM_CLASS = "[零一二三四五六七八九十百千两]"
_ARABIC_NUM_CLASS = "[0-9]"
_MIXED_NUM_CLASS = "[零一二三四五六七八九十百千两0-9]"
_NUMBER_STYLES = ("chinese", "arabic", "mixed")

# ---- 分隔符标记白名单（整行重复符号）----
SEPARATOR_MARKERS = (
    "***", "---", "===", "___", "~~~", "＊＊＊", "———",
    "※", "·", "•", "* * *", "- - -",
)

# ---- 已知特殊章节词表（``known_special_section`` 只能用这些）----
KNOWN_SPECIAL_KEYWORDS = (
    "楔子", "序章", "序言", "序", "前言", "引子",
    "尾声", "终章", "后记", "番外", "外传",
    "附录", "附记", "参考资料", "作品相关", "作者的话", "完结感言",
    "人物表", "出场人物", "角色表", "主要人物", "登场人物",
    "人物介绍", "角色介绍", "目录",
)

# 模型若直接塞正则，命中这个键就拒绝
_FREE_REGEX_KEYS = ("pattern", "regex", "regexp", "match_pattern")

# 防御性：嵌套量词扫描（模板生成本不该触发，留作纵深防御）
_NESTED_QUANT_RE = re.compile(r"\([^()]*[*+][^()]*\)[*+{]")
# 防御性：重复的 .* 或 .+
_REPEAT_WILDCARD_RE = re.compile(r"\.\*.*\.\*|\.\+.*\.\+")


class RuleCompileError(Exception):
    """规则非法（结构性错误）。``code`` 是机器可读原因码。"""

    def __init__(self, code: str, detail: str):
        super().__init__(f"{code}: {detail}")
        self.code = code
        self.detail = detail


@dataclass(frozen=True)
class CompiledRule:
    """一条编译后的规则。

    ``status`` 不是 ``compiled`` 的规则**必须**出现在 Profile 的
    ``uncertain_patterns`` 里——未通过编译的规则不得静默丢弃。
    """

    rule_id: str
    node_type: str
    rule_type: str
    kind: str
    params: dict
    regex_source: str
    examples: tuple[str, ...] = ()
    confidence: float = 0.0
    status: str = STATUS_COMPILED
    reason: str = ""
    match_count: int = 0
    validation: dict | None = None

    @property
    def usable(self) -> bool:
        """是否可以真正用于解析（只有 ``compiled`` 可以）。"""
        return self.status == STATUS_COMPILED

    def to_dict(self) -> dict:
        return {
            "rule_id": self.rule_id,
            "node_type": self.node_type,
            "rule_type": self.rule_type,
            "kind": self.kind,
            "params": dict(self.params),
            "regex_source": self.regex_source,
            "examples": list(self.examples),
            "confidence": self.confidence,
            "status": self.status,
            "reason": self.reason,
            "match_count": self.match_count,
            "validation": dict(self.validation or {}),
        }

    @classmethod
    def from_dict(cls, data: dict) -> "CompiledRule":
        return cls(
            rule_id=str(data.get("rule_id") or ""),
            node_type=str(data.get("node_type") or ""),
            rule_type=str(data.get("rule_type") or ""),
            kind=str(data.get("kind") or KIND_HEADING),
            params=dict(data.get("params") or {}),
            regex_source=str(data.get("regex_source") or ""),
            examples=tuple(data.get("examples") or ()),
            confidence=float(data.get("confidence") or 0.0),
            status=str(data.get("status") or STATUS_COMPILED),
            reason=str(data.get("reason") or ""),
            match_count=int(data.get("match_count") or 0),
            validation=dict(data.get("validation") or {}),
        )


@dataclass(frozen=True)
class RuleSet:
    """一次编译的全部规则。"""

    compiler_version: str = COMPILER_VERSION
    compiled: tuple[CompiledRule, ...] = ()
    uncertain: tuple[CompiledRule, ...] = ()
    rejected: tuple[CompiledRule, ...] = ()

    @property
    def all_rules(self) -> tuple[CompiledRule, ...]:
        return self.compiled + self.uncertain + self.rejected

    def heading_rules(self) -> tuple[CompiledRule, ...]:
        """可用于解析的标题规则（只含 ``compiled``）。"""
        return tuple(r for r in self.compiled if r.kind == KIND_HEADING)

    def separator_rules(self) -> tuple[CompiledRule, ...]:
        return tuple(r for r in self.compiled if r.kind == KIND_SEPARATOR)

    def to_dict(self) -> dict:
        return {
            "compiler_version": self.compiler_version,
            "compiled": [r.to_dict() for r in self.compiled],
            "uncertain": [r.to_dict() for r in self.uncertain],
            "rejected": [r.to_dict() for r in self.rejected],
        }

    @classmethod
    def from_dict(cls, data: dict) -> "RuleSet":
        return cls(
            compiler_version=str(data.get("compiler_version") or COMPILER_VERSION),
            compiled=tuple(CompiledRule.from_dict(r) for r in (data.get("compiled") or [])),
            uncertain=tuple(CompiledRule.from_dict(r) for r in (data.get("uncertain") or [])),
            rejected=tuple(CompiledRule.from_dict(r) for r in (data.get("rejected") or [])),
        )


# ---------------------------------------------------------------- 参数校验

def _literal_ok(text: str, max_len: int) -> bool:
    """字面量是否安全：非空、长度受限、不含正则元字符与换行。"""
    if not text or len(text) > max_len:
        return False
    if any(ch in text for ch in "\\^$*+?()[]{}|/"):
        return False
    return "\n" not in text and "\r" not in text


def _number_class(number_style: str) -> str:
    if number_style == "chinese":
        return _CN_NUM_CLASS
    if number_style == "arabic":
        return _ARABIC_NUM_CLASS
    if number_style == "mixed":
        return _MIXED_NUM_CLASS
    raise RuleCompileError("unknown_number_style", f"number_style={number_style!r}")


def _build_regex(rule_type: str, params: dict) -> tuple[str, str]:
    """由受限字段生成正则源码。返回 ``(regex_source, kind)``。

    任何越界字段在这里抛 :class:`RuleCompileError`——**模型无法注入正则源码**。
    """
    if rule_type == RULE_MARKDOWN_HEADING:
        level = params.get("markdown_level")
        if not isinstance(level, int) or not 1 <= level <= 6:
            raise RuleCompileError("bad_markdown_level", f"markdown_level={level!r}")
        return rf"^#{{{level}}}\s+\S", KIND_HEADING

    if rule_type == RULE_NUMBERED_HEADING:
        style = str(params.get("number_style") or "chinese")
        num_class = _number_class(style)
        prefix = str(params.get("prefix", "第"))
        suffix = str(params.get("suffix", ""))
        optional_suffix = bool(params.get("optional_suffix", False))
        if prefix and not _literal_ok(prefix, MAX_PREFIX_CHARS):
            raise RuleCompileError("bad_prefix", f"prefix={prefix!r}")
        if suffix and not _literal_ok(suffix, MAX_SUFFIX_CHARS):
            raise RuleCompileError("bad_suffix", f"suffix={suffix!r}")
        body = rf"{re.escape(prefix)}\s*{num_class}{{1,8}}"
        if suffix:
            body += rf"(?:\s*{re.escape(suffix)})?" if optional_suffix else rf"\s*{re.escape(suffix)}"
        return rf"^{body}", KIND_HEADING

    if rule_type == RULE_EXACT_HEADING:
        text = str(params.get("text") or "").strip()
        if not _literal_ok(text, MAX_TITLE_CHARS):
            raise RuleCompileError("bad_exact_text", f"text={text!r}")
        return rf"^{re.escape(text)}$", KIND_HEADING

    if rule_type == RULE_KEYWORD_HEADING:
        kws = params.get("keywords") or []
        if not isinstance(kws, (list, tuple)) or not kws:
            raise RuleCompileError("bad_keywords", "keywords 必须是非空列表")
        if len(kws) > MAX_KEYWORDS:
            raise RuleCompileError("bad_keywords", f"keywords 超过 {MAX_KEYWORDS} 条")
        cleaned: list[str] = []
        for k in kws:
            k = str(k).strip()
            if not _literal_ok(k, MAX_TITLE_CHARS):
                raise RuleCompileError("bad_keywords", f"keyword={k!r}")
            cleaned.append(k)
        alt = "|".join(re.escape(k) for k in cleaned)
        return rf"^(?=.*(?:{alt}))", KIND_HEADING

    if rule_type == RULE_SCENE_SEPARATOR:
        marker = str(params.get("marker") or "").strip()
        if marker not in SEPARATOR_MARKERS:
            raise RuleCompileError("bad_separator_marker", f"marker={marker!r}")
        return rf"^{re.escape(marker)}$", KIND_SEPARATOR

    if rule_type == RULE_KNOWN_SPECIAL_SECTION:
        keyword = str(params.get("keyword") or "").strip()
        if keyword not in KNOWN_SPECIAL_KEYWORDS:
            raise RuleCompileError("unknown_special_keyword", f"keyword={keyword!r}")
        return rf"^{re.escape(keyword)}", KIND_HEADING

    raise RuleCompileError("unknown_rule_type", f"rule_type={rule_type!r}")


def _regex_is_safe(source: str) -> tuple[bool, str]:
    """防御性安全检查（模板生成本不该触发）。"""
    if len(source) > MAX_REGEX_LEN:
        return False, f"正则过长（{len(source)} > {MAX_REGEX_LEN}）"
    if _NESTED_QUANT_RE.search(source):
        return False, "疑似嵌套量词（可能灾难性回溯）"
    if _REPEAT_WILDCARD_RE.search(source):
        return False, "疑似重复通配（可能灾难性回溯）"
    return True, ""


# ---------------------------------------------------------------- 匹配

def rule_matches(rule: CompiledRule, candidate) -> bool:
    """判断候选标题是否命中规则。

    ``candidate`` 是 :class:`novel_context.format.scanner.CandidateHeading`
    （鸭子类型：需要 ``title`` / ``markdown_level`` / ``raw``）。
    """
    if rule.rule_type == RULE_MARKDOWN_HEADING:
        return candidate.markdown_level == rule.params.get("markdown_level")
    if rule.rule_type == RULE_SCENE_SEPARATOR:
        return candidate.raw.strip() == rule.params.get("marker")
    try:
        return re.match(rule.regex_source, candidate.title) is not None
    except re.error:
        return False


# ---------------------------------------------------------------- 编译主流程

def compile_rule(
    spec: dict,
    *,
    rule_id: str,
    allowed_node_types: frozenset[str] | None = None,
    candidates: tuple | list = (),
    total_lines: int = 0,
) -> CompiledRule:
    """编译一条模型提出的规则。

    返回的 ``CompiledRule.status`` 表示该规则**能不能用**：
    ``compiled`` / ``uncertain`` / ``rejected``。

    ``total_lines`` 是原文总行数——过宽判据的分母（命中数相对全文行数，
    而不是相对候选标题数，否则正常的分章规则会被误判）。
    """
    spec = dict(spec or {})

    # --- 结构检查 ---
    for key in _FREE_REGEX_KEYS:
        if key in spec:
            return _reject(
                rule_id, spec, "free_regex_not_supported",
                f"模型直接给出正则字段 {key!r}；任意正则一律不执行，需人工复核",
            )

    node_type = str(spec.get("node_type") or "").strip()
    rule_type = str(spec.get("rule_type") or "").strip()
    params = spec.get("params")
    if params is None:
        # 允许模型把字段平铺在 spec 顶层
        params = {k: v for k, v in spec.items()
                  if k not in ("node_type", "rule_type", "examples",
                               "confidence", "note")}
    if not isinstance(params, dict):
        return _reject(rule_id, spec, "bad_params", "params 必须是对象")
    params = dict(params)

    examples = tuple(str(e) for e in (spec.get("examples") or ()))
    confidence = spec.get("confidence", 0.0)
    try:
        confidence = float(confidence)
    except (TypeError, ValueError):
        confidence = 0.0
    confidence = max(0.0, min(1.0, confidence))

    if rule_type not in RULE_TYPES:
        return _reject(rule_id, spec, "unknown_rule_type", f"rule_type={rule_type!r}")
    if not node_type:
        return _reject(rule_id, spec, "missing_node_type", "缺少 node_type")
    if allowed_node_types is not None and node_type not in allowed_node_types:
        return _reject(rule_id, spec, "unknown_node_type", f"node_type={node_type!r}")

    # --- 生成 + 语法/安全检查 ---
    try:
        regex_source, kind = _build_regex(rule_type, params)
    except RuleCompileError as exc:
        return _reject(rule_id, spec, exc.code, exc.detail)

    try:
        re.compile(regex_source)
    except re.error as exc:
        return _reject(rule_id, spec, "regex_syntax_error", str(exc))

    safe, why = _regex_is_safe(regex_source)
    if not safe:
        return _reject(rule_id, spec, "regex_unsafe", why)

    base = CompiledRule(
        rule_id=rule_id,
        node_type=node_type,
        rule_type=rule_type,
        kind=kind,
        params=params,
        regex_source=regex_source,
        examples=examples,
        confidence=confidence,
        status=STATUS_COMPILED,
    )

    # --- 规模检查（在全文候选标题上试跑）---
    hits = [c for c in candidates if rule_matches(base, c)]
    match_count = len(hits)
    total = len(candidates)

    validation = {
        "syntax_ok": True,
        "safe": True,
        "match_count": match_count,
        "candidate_count": total,
        "total_lines": total_lines,
        "sample_checked": 0,
        "sample_matched": 0,
    }
    base = replace(base, match_count=match_count)

    # 没有候选集可比时**不判规模**——无法证伪不等于不可靠。
    # （生产路径总是带全文候选集，这里只是防御。）
    if not candidates and not examples:
        # 既无候选集也无示例可抽检——这条规则的可信度无从验证。
        # 不能默认判 compiled（等于用"没人证伪"冒充"已验证"），
        # 落到 uncertain 由人工/后续回灌确认。
        base = _uncertain(base, "unverifiable",
                          "无候选集且无示例，规则无法验证，待人工确认")
        return _with_validation(base, validation)
    if candidates:
        if match_count == 0:
            base = _uncertain(base, "no_match", "规则在全文候选标题上零命中")
            validation["sample_checked"] = 0
            return _with_validation(base, validation)

        # 过宽判据用**原文行数**做分母（契约 §4 口径）：
        # 一条规则命中 5 个标题而全文有 391 行，是正常的分章规则；
        # 拿"候选标题总数"当分母会把正常的分章规则误判成过宽。
        if total_lines and match_count > total_lines * TOO_BROAD_RATIO:
            base = _uncertain(base, "too_broad",
                              f"命中 {match_count}/{total_lines} 行超过 "
                              f"{TOO_BROAD_RATIO:.0%}，疑似过宽")
            validation["sample_checked"] = 0
            return _with_validation(base, validation)

        # 兜底判据：几乎命中所有候选标题（且候选标题不止两三个）→ 必然过宽
        if total >= 4 and match_count >= total * 0.9:
            base = _uncertain(base, "too_broad",
                              f"命中 {match_count}/{total} 个候选标题，接近全覆盖")
            validation["sample_checked"] = 0
            return _with_validation(base, validation)

    # --- 误匹配抽检：模型给的 examples 必须被本规则匹配 ---
    checked = examples[:SAMPLE_CHECK_SIZE]
    matched = sum(1 for e in checked
                  if re.match(regex_source, _example_probe(base, e)) is not None)
    validation["sample_checked"] = len(checked)
    validation["sample_matched"] = matched
    if checked and matched == 0:
        base = _uncertain(base, "examples_mismatch",
                          f"{len(checked)} 条示例与规则不符（匹配 {matched} 条）")
    elif checked and matched < len(checked):
        base = _uncertain(base, "examples_partial",
                          f"示例部分不符（{matched}/{len(checked)}）")

    return _with_validation(base, validation)


def _example_probe(rule: CompiledRule, example: str) -> str:
    """示例比对时应该拿去匹配正则的字符串。

    ``markdown_heading`` 的例子是**标题文字**，而规则匹配的是带 ``#`` 的整行——
    直接拿标题去比对会永远不匹配。
    """
    ex = example.strip()
    if rule.rule_type == RULE_MARKDOWN_HEADING:
        if ex.startswith("#"):
            return ex          # 示例本身已带 markdown 标记
        level = int(rule.params.get("markdown_level") or 1)
        return f"{'#' * level} {ex}"
    return ex


def _with_validation(rule: CompiledRule, validation: dict) -> CompiledRule:
    return CompiledRule(
        rule_id=rule.rule_id, node_type=rule.node_type, rule_type=rule.rule_type,
        kind=rule.kind, params=rule.params, regex_source=rule.regex_source,
        examples=rule.examples, confidence=rule.confidence, status=rule.status,
        reason=rule.reason, match_count=rule.match_count, validation=validation,
    )


def _uncertain(rule: CompiledRule, code: str, detail: str) -> CompiledRule:
    return CompiledRule(
        rule_id=rule.rule_id, node_type=rule.node_type, rule_type=rule.rule_type,
        kind=rule.kind, params=rule.params, regex_source=rule.regex_source,
        examples=rule.examples, confidence=rule.confidence,
        status=STATUS_UNCERTAIN, reason=f"{code}: {detail}",
        match_count=rule.match_count, validation=rule.validation,
    )


def _reject(rule_id: str, spec: dict, code: str, detail: str) -> CompiledRule:
    return CompiledRule(
        rule_id=rule_id,
        node_type=str(spec.get("node_type") or ""),
        rule_type=str(spec.get("rule_type") or ""),
        kind=KIND_HEADING,
        params={},
        regex_source="",
        examples=tuple(str(e) for e in (spec.get("examples") or ())),
        confidence=0.0,
        status=STATUS_REJECTED,
        reason=f"{code}: {detail}",
        match_count=0,
        validation={"syntax_ok": False, "safe": False,
                    "sample_checked": 0, "sample_matched": 0},
    )


def compile_rules(
    specs: list[dict],
    *,
    candidates: tuple | list = (),
    allowed_node_types: frozenset[str] | None = None,
    total_lines: int = 0,
) -> RuleSet:
    """批量编译规则。

    ``specs`` 是模型提出的规则列表。**未通过编译的规则不会静默丢弃**——
    它们分别进入 ``uncertain`` 或 ``rejected``，最终写进 Profile 的
    ``uncertain_patterns``。
    """
    compiled: list[CompiledRule] = []
    uncertain: list[CompiledRule] = []
    rejected: list[CompiledRule] = []

    for i, spec in enumerate(specs or []):
        if len(compiled) + len(uncertain) + len(rejected) >= MAX_RULES:
            rejected.append(_reject(
                f"RULE_{len(rejected) + len(uncertain) + len(compiled) + 1:03d}",
                spec, "too_many_rules", f"规则条数超过上限 {MAX_RULES}"))
            continue
        rule = compile_rule(
            spec,
            rule_id=f"RULE_{len(compiled) + len(uncertain) + len(rejected) + 1:03d}",
            allowed_node_types=allowed_node_types,
            candidates=candidates,
            total_lines=total_lines,
        )
        if rule.status == STATUS_COMPILED:
            compiled.append(rule)
        elif rule.status == STATUS_UNCERTAIN:
            uncertain.append(rule)
        else:
            rejected.append(rule)

    return RuleSet(compiled=tuple(compiled), uncertain=tuple(uncertain),
                   rejected=tuple(rejected))
