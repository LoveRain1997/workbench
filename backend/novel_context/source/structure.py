# -*- coding: utf-8 -*-
"""原文结构树：结构节点 + 自然段（Rev.1.0 §2.3 / P0-1B）。

**不再把每个标题都当"章"。** 审计实测：真实《原神穿越》的 9 个 markdown 标题里，
有书名、人物表、正文根、第一~五幕、附录——**没有一个是"第N章"**。
把幕当章精读，理解粒度会整体错位。

本模块把原文解析成**有层级的结构树**：

```
document
├── character_reference     出场人物表（前置资料，不是剧情）
├── body_root               正文根
│   ├── act                 第一幕
│   └── act                 第二幕
└── section                 附录 / 说明
```

三种职责必须分清：
- **结构节点（StructuralNode）**：标题层级——文档 / 章 / 幕 / 节 / 序 / 尾声 / 附录
- **自然段（Paragraph）**：原文定位与证据引用的基本单位（标题行单独标记）
- **检索块（Retrieval Chunk）**：检索层的载体，**不是**本章的产物

层级来源有两条，优先级明确：
1. **Markdown 标题级别**（`#` / `##` / `###`）——最强信号，直接决定父子关系
2. **中文编号词**（第N章 / 第N幕 / 第N卷 / 楔子 / 尾声 / 番外）——决定**语义类型**

无法归类的节点保留为 ``section`` / ``unknown_section``，**不强行归类为章**。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

# 结构解析器版本：解析规则变了必须升版本，否则历史 structure 无法解释。
#
# v2 → v3（固定规则路径）的变化只有一条：**目录条目不再被当成标题**——
#   「第一章 启程 …… 1」这种带引导点和页码的行是目录，不是章。
# Profile 驱动解析版本（P0-1E）：与固定规则**分开标记**——
# 否则"这次用了 Profile"和"这次用了固定规则"在历史 manifest 里无法区分。
#
# v3-profile 的三条要点（都是真样本上暴露出来的）：
#   1. 场景分隔符（已编译的 scene_separator 规则）在结构树里占节点；
#   2. ``body_start`` 只是**锚**，不再压过规则给出的类型——
#      把"第一卷"强行改成 body_root 会丢掉"卷"的类型；
#   3. 非 markdown 标题的层级取内置秩，**不取扁平的 hierarchy 列表**——
#      列表表达不了"楔子 / 第一章 / 番外是兄弟"，按位置排会把它们套成父子。
PARSER_VERSION = "structure-v3"
PROFILE_PARSER_VERSION = "structure-v3-profile"

# ---- 节点类型 ----
NODE_DOCUMENT = "document"
NODE_SECTION = "section"
NODE_BODY_ROOT = "body_root"
NODE_ACT = "act"
NODE_CHAPTER = "chapter"
NODE_VOLUME = "volume"
NODE_PROLOGUE = "prologue"
NODE_EPILOGUE = "epilogue"
NODE_EXTRA = "extra"
NODE_APPENDIX = "appendix"
NODE_CHARACTER_REF = "character_reference"
NODE_UNKNOWN = "unknown_section"
# 场景：由场景分隔符（如 ``***`` ）切出的正文片段，**只在 Profile 驱动路径产生**——
# 内置固定规则不认分隔符，行为保持不变。
NODE_SCENE = "scene"

NODE_TYPES = (
    NODE_DOCUMENT, NODE_SECTION, NODE_BODY_ROOT, NODE_ACT, NODE_CHAPTER,
    NODE_VOLUME, NODE_PROLOGUE, NODE_EPILOGUE, NODE_EXTRA, NODE_APPENDIX,
    NODE_CHARACTER_REF, NODE_UNKNOWN, NODE_SCENE,
)

# ---- 标题识别 ----
_MD_HEADING_RE = re.compile(r"^(#{1,6})\s*(.*)$")
_CN_NUM = r"[0-9零一二三四五六七八九十百千两]{1,8}"
# 中文编号：类型 → (正则, 命中标识)
_CN_RULES = (
    (NODE_ACT, re.compile(rf"^第{_CN_NUM}幕"), "cn_act"),
    (NODE_CHAPTER, re.compile(rf"^第{_CN_NUM}[章回节]"), "cn_chapter"),
    (NODE_VOLUME, re.compile(rf"^第{_CN_NUM}[卷部篇集]"), "cn_volume"),
    (NODE_PROLOGUE, re.compile(r"^(楔子|序章|序言|序|前言|引子)"), "cn_prologue"),
    (NODE_EPILOGUE, re.compile(r"^(尾声|终章|后记)"), "cn_epilogue"),
    (NODE_EXTRA, re.compile(r"^番外"), "cn_extra"),
    (NODE_CHAPTER, re.compile(r"^Chapter\s+\d+", re.IGNORECASE), "en_chapter"),
)
# 语义关键词（markdown 标题用）
_RE_CHARACTER_REF = re.compile(r"(人物|角色|出场|登场|名单|主要人物|登场人物)")
_RE_APPENDIX = re.compile(r"(附录|附记|参考资料|后记附)")
_RE_BODY_ROOT = re.compile(r"(正文|正章)")

# 标题行判定：太长的多半是对白或正文；句末标点收尾的也不是标题
_MAX_TITLE_LEN = 60
_TITLE_TAIL_PUNCT = "。！？!?…"
# 目录条目：标题后带引导点和页码（「第一章 启程 …… 1」）。它是目录的一行，不是标题——
# 不排除的话，一本书的目录会在结构树里变成一串空壳"章"。
_TOC_ENTRY_RE = re.compile(r"[…\.．·・]{2,}\s*\d{1,5}$")

# 非正文区域：人物表、附录等。它们**不能成为叙事节点的父节点**——
# 否则一本非 markdown 的书里，「附录」（秩 3）会把后面所有的章（秩 4）都吞成子节点，
# 而子节点又要被"非正文之下不算正文"的规则排除，整本书的后半就没了。
BARRIER_NODE_TYPES = frozenset({NODE_CHARACTER_REF, NODE_APPENDIX})
# 遇到这些类型，要"跳出"非正文节点再找父节点。场景不在其中：
# 分隔符紧跟在附录标题后面时，那个场景属于附录。
LEAVES_BARRIER_TYPES = frozenset({
    NODE_VOLUME, NODE_ACT, NODE_CHAPTER, NODE_PROLOGUE, NODE_EPILOGUE, NODE_EXTRA,
})

# 非 markdown 编号节点的层级秩（越小越靠上）
_TYPE_LEVEL = {
    NODE_DOCUMENT: 0,
    NODE_VOLUME: 2,
    NODE_BODY_ROOT: 2,
    NODE_SECTION: 3,
    NODE_ACT: 3,
    NODE_PROLOGUE: 4,
    NODE_CHAPTER: 4,
    NODE_EPILOGUE: 4,
    NODE_EXTRA: 4,
    NODE_APPENDIX: 3,
    NODE_CHARACTER_REF: 3,
    NODE_UNKNOWN: 3,
}

# 段落切分：行尾句末标点 = 段落结束
_TERMINAL_PUNCT = "。！？!?…；;"
_BLANK_LINE_RE = re.compile(r"^[ \t　]*$")


@dataclass(frozen=True)
class Paragraph:
    """自然段：原文定位与证据引用的基本单位。"""

    paragraph_id: str
    node_id: str
    index: int
    start_offset: int
    end_offset: int
    text: str
    is_heading: bool = False
    heading_level: int | None = None

    def to_dict(self) -> dict:
        """持久化形态：不含正文（正文唯一事实源是原文文件，不复制第二份）。"""
        return {
            "paragraph_id": self.paragraph_id,
            "node_id": self.node_id,
            "index": self.index,
            "start_offset": self.start_offset,
            "end_offset": self.end_offset,
            "is_heading": self.is_heading,
            "heading_level": self.heading_level,
        }

    @classmethod
    def from_dict(cls, data: dict) -> "Paragraph":
        return cls(
            paragraph_id=str(data.get("paragraph_id") or ""),
            node_id=str(data.get("node_id") or ""),
            index=int(data.get("index") or 0),
            start_offset=int(data.get("start_offset") or 0),
            end_offset=int(data.get("end_offset") or 0),
            text="",
            is_heading=bool(data.get("is_heading")),
            heading_level=data.get("heading_level"),
        )


@dataclass(frozen=True)
class StructuralNode:
    """结构节点：标题层级。区间互不重叠、完整覆盖原文。"""

    node_id: str
    node_type: str
    title: str
    level: int
    parent_id: str | None
    start_offset: int
    end_offset: int
    paragraph_ids: tuple[str, ...] = ()
    heading_pattern: str = ""
    heading_level: int | None = None

    def to_dict(self) -> dict:
        return {
            "node_id": self.node_id,
            "node_type": self.node_type,
            "title": self.title,
            "level": self.level,
            "parent_id": self.parent_id,
            "start_offset": self.start_offset,
            "end_offset": self.end_offset,
            "paragraph_ids": list(self.paragraph_ids),
            "heading_pattern": self.heading_pattern,
            "heading_level": self.heading_level,
        }

    @classmethod
    def from_dict(cls, data: dict) -> "StructuralNode":
        return cls(
            node_id=str(data.get("node_id") or ""),
            node_type=str(data.get("node_type") or NODE_UNKNOWN),
            title=str(data.get("title") or ""),
            level=int(data.get("level") or 0),
            parent_id=data.get("parent_id"),
            start_offset=int(data.get("start_offset") or 0),
            end_offset=int(data.get("end_offset") or 0),
            paragraph_ids=tuple(data.get("paragraph_ids") or ()),
            heading_pattern=str(data.get("heading_pattern") or ""),
            heading_level=data.get("heading_level"),
        )


@dataclass(frozen=True)
class NovelStructure:
    """一次索引的结构快照（绑定具体版本）。"""

    version_id: str
    nodes: tuple[StructuralNode, ...] = ()
    paragraphs: tuple[Paragraph, ...] = ()
    parser_version: str = PARSER_VERSION
    _node_by_id: dict = field(default_factory=dict, repr=False, compare=False)
    _paragraph_by_id: dict = field(default_factory=dict, repr=False, compare=False)

    # ---- 查询 ----
    def node_by_id(self, node_id: str) -> StructuralNode | None:
        return self._node_by_id.get(node_id)

    def paragraph_by_id(self, paragraph_id: str) -> Paragraph | None:
        return self._paragraph_by_id.get(paragraph_id)

    def nodes_of_type(self, node_type: str) -> list[StructuralNode]:
        return [n for n in self.nodes if n.node_type == node_type]

    def children_of(self, node_id: str) -> list[StructuralNode]:
        return [n for n in self.nodes if n.parent_id == node_id]

    def root_nodes(self) -> list[StructuralNode]:
        return [n for n in self.nodes if n.parent_id is None]

    def paragraphs_of(self, node_id: str) -> list[Paragraph]:
        return [p for p in self.paragraphs if p.node_id == node_id]

    @property
    def chapters(self) -> list[StructuralNode]:
        """真·章节节点（类型为 chapter）。**幕不是章**，别拿它当章节用。"""
        return self.nodes_of_type(NODE_CHAPTER)

    def to_dict(self) -> dict:
        return {
            "version_id": self.version_id,
            "parser_version": self.parser_version,
            "nodes": [n.to_dict() for n in self.nodes],
            "paragraphs": [p.to_dict() for p in self.paragraphs],
        }

    @classmethod
    def from_dict(cls, data: dict) -> "NovelStructure":
        nodes = tuple(StructuralNode.from_dict(n) for n in (data.get("nodes") or []))
        paragraphs = tuple(Paragraph.from_dict(p) for p in (data.get("paragraphs") or []))
        return cls(
            version_id=str(data.get("version_id") or ""),
            nodes=nodes,
            paragraphs=paragraphs,
            parser_version=str(data.get("parser_version") or PARSER_VERSION),
            _node_by_id={n.node_id: n for n in nodes},
            _paragraph_by_id={p.paragraph_id: p for p in paragraphs},
        )


# ---------------------------------------------------------------- 标题识别

def _line_spans(text: str) -> list[tuple[int, int, str]]:
    """逐行区间（含行内文本，不含换行符）。offset 为 code point。"""
    out: list[tuple[int, int, str]] = []
    pos = 0
    for raw in text.split("\n"):
        out.append((pos, pos + len(raw), raw))
        pos += len(raw) + 1
    return out


def _strip_markup(title: str) -> str:
    """去掉 markdown 强调号与首尾空白，保留可读标题。"""
    t = title.strip()
    t = re.sub(r"^#{1,6}\s*", "", t)
    t = t.strip("*_` \t　")
    return t.strip()


def _classify(title: str, level: int | None) -> tuple[str, str]:
    """判定节点类型与命中规则。返回 ``(node_type, heading_pattern)``。

    顺序敏感：编号词优先于级别（`### 第一幕` 是 act 不是 section）。

    **关键词分类只对 markdown 标题生效**：普通正文行里出现"角色""附录"等词
    并不代表它是标题（真实小说里就有含"角色"的表格行）。
    非 markdown 行只认中文编号词，认不出就不是标题。
    """
    for node_type, pattern, tag in _CN_RULES:
        if pattern.match(title):
            return node_type, tag
    if level is None:
        return NODE_UNKNOWN, "unclassified"
    if _RE_CHARACTER_REF.search(title):
        return NODE_CHARACTER_REF, "keyword_character_reference"
    if _RE_APPENDIX.search(title):
        return NODE_APPENDIX, "keyword_appendix"
    if _RE_BODY_ROOT.search(title):
        return NODE_BODY_ROOT, "keyword_body_root"
    if level == 1:
        return NODE_DOCUMENT, "markdown_h1"
    if level == 2:
        return NODE_SECTION, "markdown_h2"
    return NODE_SECTION, f"markdown_h{level}"


def detect_headings(text: str) -> list[dict]:
    """扫描候选标题行（轻量扫描，不认定章节）。

    返回 ``[{start, end, level, title, node_type, pattern}]``，
    ``level=None`` 表示非 markdown 的中文编号标题。
    """
    heads: list[dict] = []
    for start, end, raw in _line_spans(text):
        line = raw.strip()
        if not line:
            continue
        md = _MD_HEADING_RE.match(raw.strip())
        if md:
            level = len(md.group(1))
            title = _strip_markup(md.group(2))
            if not title or len(title) > _MAX_TITLE_LEN:
                continue
            node_type, pattern = _classify(title, level)
            heads.append({"start": start, "end": end, "level": level, "title": title,
                          "node_type": node_type, "pattern": pattern})
            continue
        if _TOC_ENTRY_RE.search(line) or len(line) > _MAX_TITLE_LEN or line[-1] in _TITLE_TAIL_PUNCT:
            continue
        node_type, pattern = _classify(line, None)
        if node_type == NODE_UNKNOWN:
            continue
        heads.append({"start": start, "end": end, "level": None, "title": line,
                      "node_type": node_type, "pattern": pattern})
    return heads


# ---------------------------------------------------------------- 段落切分

def segment_paragraphs(text: str, node_id: str, start: int, end: int,
                       *, heading_span: tuple[int, int] | None = None,
                       heading_level: int | None = None,
                       start_index: int = 1) -> list[Paragraph]:
    """切自然段。

    启发式：空行是硬边界；行尾出现句末标点视为段落收束。
    这样"一行一段"的中文排布会逐行成段，而硬换行的长段落会被合并成一段。

    ``heading_span`` 是该节点自己的标题行区间——它会作为 ``is_heading=True``
    的段落单独保留并排在最前（审计 F-05：标题与正文必须区分，否则"第 N 段"
    引用会取到标题）。

    **编号全局连续**：``start_index`` 是本节点之前已产出的段落数，
    保证 ``PAR_xxx`` 在整本书里唯一（不能每节点从 1 重新开始）。

    **逐字不变式**：``text[p.start_offset:p.end_offset] == p.text`` 对所有段落成立
    （含标题段落——标题段落取的是行内去空白后的精确区间）。
    """
    blocks: list[tuple[int, int, bool, int | None]] = []
    cur_start: int | None = None
    cur_end = 0

    def flush() -> None:
        nonlocal cur_start, cur_end
        if cur_start is None:
            return
        if text[cur_start:cur_end].strip():
            blocks.append((cur_start, cur_end, False, None))
        cur_start = None

    # 标题行单独作为 heading 段落 → 正文扫描必须从标题行之后开始，
    # 否则同一段文字会被标题段与正文段重复覆盖
    scan_start = (heading_span[1] + 1) if heading_span else start
    pos = scan_start
    while pos < end:
        nl = text.find("\n", pos, end)
        line_end = end if nl == -1 else nl
        line = text[pos:line_end]
        if _BLANK_LINE_RE.match(line):
            flush()
        else:
            if cur_start is None:
                # 段首缩进（中文常见全角空格）不算正文，偏移要落在真实文字上
                cur_start = pos + (len(line) - len(line.lstrip()))
            cur_end = line_end
            stripped_tail = line.rstrip()
            if stripped_tail[-1:] in _TERMINAL_PUNCT:
                cur_end = pos + len(stripped_tail)
                flush()
        pos = line_end + 1
    flush()

    if heading_span:
        h_start, h_end = heading_span
        # 标题段取行内去空白后的精确区间，保证逐字不变式
        raw = text[h_start:h_end]
        lead = len(raw) - len(raw.lstrip())
        trail = len(raw.rstrip())
        blocks.insert(0, (h_start + lead, h_start + trail, True, heading_level))

    paras: list[Paragraph] = []
    idx = start_index
    for s, e, is_head, hlevel in blocks:
        idx += 1
        paras.append(Paragraph(
            paragraph_id=f"PAR_{idx:03d}",
            node_id=node_id,
            index=idx,
            start_offset=s,
            end_offset=e,
            text=text[s:e],
            is_heading=is_head,
            heading_level=hlevel,
        ))
    return paras


# ---------------------------------------------------------------- 结构构建

def build_structure(text: str, version_id: str, *, format_profile=None) -> NovelStructure:
    """构建结构树：节点 + 自然段，全部带 code point 区间。

    ``format_profile`` 给了就**按 Profile 解析**（Profile 优先）；
    Profile 缺失、或 Profile 里既没有可用的标题规则也没有可用的分隔符规则时，
    退回内置固定规则。回落时 ``parser_version`` 仍是固定规则的版本——
    **不冒充用了 Profile**。

    分隔符规则也算数：一本没有任何标题、只靠 ``***`` 切场景的小说，
    它的 Profile 里可能只有一条分隔符规则——不能因此把整份 Profile 无视掉。
    """
    rules = _profile_rules(format_profile)
    separators = _profile_separator_rules(format_profile)
    if rules or separators:
        raw_nodes = _profile_raw_nodes(text, rules, format_profile)
        if raw_nodes:
            return _assemble_structure(
                text, version_id, raw_nodes, PROFILE_PARSER_VERSION)
    return _assemble_structure(
        text, version_id, _default_raw_nodes(text), PARSER_VERSION)


def _profile_rules(format_profile) -> tuple:
    """取 Profile 里可用的标题规则。

    用鸭子类型取值，避免 :mod:`novel_context.source.structure` 与
    :mod:`novel_context.format.profile` 形成循环依赖。

    **自由正则不在这里执行**：传入的若是带 ``pattern`` 的裸字典（旧契约的写法），
    它没有 ``usable_rules``，直接当作"没有可用规则"退回兜底解析器。
    """
    if format_profile is None:
        return ()
    getter = getattr(format_profile, "usable_rules", None)
    if getter is None:
        return ()
    return tuple(getter() or ())


def _profile_separator_rules(format_profile) -> tuple:
    """取 Profile 里已编译的**场景分隔符**规则。

    分隔符规则既可能落在 ``special_sections``（Discovery 的默认归置），
    也可能被直接放进 ``heading_rules``；两处都认，**但只认 ``compiled`` 的**——
    ``uncertain`` / ``rejected`` 的分隔符规则不得参与解析。
    """
    if format_profile is None:
        return ()
    out = []
    for attr in ("heading_rules", "special_sections"):
        for rule in (getattr(format_profile, attr, None) or ()):
            if (getattr(rule, "status", None) == "compiled"
                    and getattr(rule, "rule_type", None) == "scene_separator"):
                out.append(rule)
    return tuple(out)


class _CandidateView:
    """给 :func:`rule_matches` 用的最小候选视图。"""

    __slots__ = ("title", "markdown_level", "raw")

    def __init__(self, title: str, markdown_level: int | None, raw: str):
        self.title = title
        self.markdown_level = markdown_level
        self.raw = raw


def _profile_raw_nodes(text: str, rules: tuple, format_profile) -> list[dict]:
    """按 Profile 规则扫描全文，产出节点区间。

    **规则适用范围按精度分档**：

    - ``markdown_heading`` / ``numbered_heading`` —— 形状足够精确，
      **全篇每行都试**；
    - ``exact_heading`` / ``keyword_heading`` / ``known_special_section``
      —— 靠关键词辨认，**只在扫描器认定的候选标题行上试**
      （否则正文里出现"人物""正文"等词就会被误判成标题）。

    层级：有 markdown 级别就用它（最强信号）；没有就用**内置秩**。
    模型给的 ``hierarchy`` 是个扁平列表，表达不了"人物表和正文根是兄弟、
    幕挂在正文根下面"这种分支结构，也表达不了"楔子 / 第一章 / 番外是兄弟"——
    按它们在列表里的位置排，会把兄弟套成父子。所以它只作为元数据保留，不参与定级。

    ``body_start`` 同理只是**锚**：它指向的标题是什么类型，由规则说了算。
    把"第一卷"强行改成 body_root，会丢掉"卷"这个类型。

    **场景分隔符**（已编译的 ``scene_separator`` 规则）整行恰为标记时占一个节点：
    级别 = 最近一个标题的级别 + 1，于是场景挂在它所在的章 / 幕下面；
    连续多个分隔符只算一个（不造零长度节点）。
    """
    from novel_context.format.compiler import (
        RULE_MARKDOWN_HEADING,
        RULE_NUMBERED_HEADING,
        RULE_SCENE_SEPARATOR,
        rule_matches,
    )
    from novel_context.format.scanner import (
        line_spans,
        scan_document,
        shape_ok,
        strip_markup,
    )

    scan = scan_document(text, "")
    candidate_by_start = {h.start_offset: h for h in scan.headings}

    precise = [r for r in rules
                if r.rule_type in (RULE_MARKDOWN_HEADING, RULE_NUMBERED_HEADING)]
    loose = [r for r in rules
             if r.rule_type not in (RULE_MARKDOWN_HEADING, RULE_NUMBERED_HEADING,
                                    RULE_SCENE_SEPARATOR)]
    separators = _profile_separator_rules(format_profile)

    raw_nodes: list[dict] = []
    last_heading_level = 0
    # 连续分隔符的判据：**上一个非空行**就是上一个分隔符行（中间只有空行）。
    # 不能看"上一个节点是不是场景"——两个分隔符之间隔着正文时，
    # 上一个节点依然是场景，但它们并不是连续的。
    last_scene_sep_end = -2
    last_nonblank_end = -1
    for start, end, raw in line_spans(text):
        stripped = raw.strip()
        if not stripped:
            continue
        repeats_previous_sep = (last_nonblank_end == last_scene_sep_end)
        last_nonblank_end = end

        sep = next((r for r in separators
                    if stripped == str(r.params.get("marker") or "")), None)
        if sep is not None:
            if repeats_previous_sep:
                continue
            raw_nodes.append({
                "node_type": sep.node_type,
                "title": stripped,
                "level": last_heading_level + 1,
                "start_offset": start,
                "end_offset": end,
                "heading_pattern": f"profile:{sep.rule_id}",
                "heading_level": None,
                "heading_span": (start, end),
                "scene": True,
            })
            last_scene_sep_end = end
            continue

        md = _MD_HEADING_RE.match(stripped)
        markdown_level = len(md.group(1)) if md else None
        title = strip_markup(md.group(2) if md else stripped)

        matched = None
        for rule in precise:
            if rule.rule_type == RULE_MARKDOWN_HEADING:
                ok = markdown_level == rule.params.get("markdown_level")
            else:
                ok = (rule_matches(rule, _CandidateView(title, markdown_level, stripped))
                      and shape_ok(stripped, title, markdown_level))
            if ok:
                matched = rule
                break
        if matched is None and start in candidate_by_start:
            for rule in loose:
                if rule_matches(rule, _CandidateView(title, markdown_level, stripped)):
                    matched = rule
                    break
        if matched is None:
            continue

        node_type = matched.node_type

        # 层级：**markdown 级别是最强信号**；没有 markdown 就用内置秩
        if markdown_level is not None:
            level = markdown_level
        else:
            level = _TYPE_LEVEL.get(node_type, 3)

        last_heading_level = level
        raw_nodes.append({
            "node_type": node_type,
            "title": title,
            "level": level,
            "start_offset": start,
            "end_offset": end,
            "heading_pattern": f"profile:{matched.rule_id}",
            "heading_level": markdown_level,
            "heading_span": (start, end),
        })

    # 节点区间：标题行起点 → 下一个标题行起点
    for i, node in enumerate(raw_nodes):
        node["end_offset"] = (raw_nodes[i + 1]["start_offset"]
                              if i + 1 < len(raw_nodes) else len(text))
    return raw_nodes


def _default_raw_nodes(text: str) -> list[dict]:
    """内置固定规则产出的节点区间（兜底路径）。"""
    heads = detect_headings(text)
    if not heads:
        return [{
            "node_type": NODE_DOCUMENT,
            "title": "（全文）",
            "level": 0,
            "start_offset": 0,
            "end_offset": len(text),
            "heading_pattern": "none",
            "heading_level": None,
            "heading_span": None,
        }]

    raw_nodes: list[dict] = []
    for i, h in enumerate(heads):
        end = heads[i + 1]["start"] if i + 1 < len(heads) else len(text)
        raw_nodes.append({
            "node_type": h["node_type"],
            "title": h["title"],
            "level": h["level"] if h["level"] is not None else _TYPE_LEVEL.get(h["node_type"], 3),
            "start_offset": h["start"],
            "end_offset": end,
            "heading_pattern": h["pattern"],
            "heading_level": h["level"],
            "heading_span": (h["start"], h["end"]),
        })
    return raw_nodes


def _assemble_structure(text: str, version_id: str, raw_nodes: list[dict],
                         parser_version: str) -> NovelStructure:
    """把节点区间装配成结构树（隐式根 + 栈式父子 + 段落切分）。"""
    if not raw_nodes:
        return NovelStructure(
            version_id=version_id,
            nodes=(),
            paragraphs=(),
            parser_version=parser_version,
        )

    # 首个标题之前有正文 → 补一个隐式 document 根（覆盖前置区域）。
    # 没有前置区域就不补——不造零长度节点。
    if raw_nodes[0]["start_offset"] > 0:
        root = {
            "node_type": NODE_DOCUMENT,
            "title": "（开篇）",
            "level": 0,
            "start_offset": 0,
            "end_offset": raw_nodes[0]["start_offset"],
            "heading_pattern": "implicit_document",
            "heading_level": None,
            "heading_span": None,
        }
        raw_nodes.insert(0, root)

    # --- 层级：栈式找父节点 ---
    # 两条规则：级别不高于栈顶 → 弹出；叙事节点不允许挂在非正文节点（人物表 / 附录）下面 →
    # 无论级别如何都要先跳出它。
    stack: list[tuple[int, int]] = []   # (level, index)
    parents: list[str | None] = [None] * len(raw_nodes)
    for i, node in enumerate(raw_nodes):
        while stack and (
                stack[-1][0] >= node["level"]
                or (node["node_type"] in LEAVES_BARRIER_TYPES
                    and raw_nodes[stack[-1][1]]["node_type"] in BARRIER_NODE_TYPES)):
            stack.pop()
        parents[i] = f"NODE_{stack[-1][1] + 1:03d}" if stack else None
        stack.append((node["level"], i))

    # --- 生成节点 + 段落 ---
    nodes: list[StructuralNode] = []
    paragraphs: list[Paragraph] = []
    par_index = 0
    for i, raw in enumerate(raw_nodes):
        node_id = f"NODE_{i + 1:03d}"
        paras = segment_paragraphs(
            text, node_id, raw["start_offset"], raw["end_offset"],
            heading_span=raw["heading_span"], heading_level=raw["heading_level"],
            start_index=par_index,
        )
        par_index += len(paras)
        paragraphs.extend(paras)
        nodes.append(StructuralNode(
            node_id=node_id,
            node_type=raw["node_type"],
            title=raw["title"],
            level=raw["level"],
            parent_id=parents[i],
            start_offset=raw["start_offset"],
            end_offset=raw["end_offset"],
            paragraph_ids=tuple(p.paragraph_id for p in paras),
            heading_pattern=raw["heading_pattern"],
            heading_level=raw["heading_level"],
        ))

    return NovelStructure(
        version_id=version_id,
        nodes=tuple(nodes),
        paragraphs=tuple(paragraphs),
        parser_version=parser_version,
        _node_by_id={n.node_id: n for n in nodes},
        _paragraph_by_id={p.paragraph_id: p for p in paragraphs},
    )


def segment_chapters(text: str) -> list[tuple[str, int, int, str]]:
    """兼容入口：只返回**真·章节**节点 ``[(node_id, start, end, title)]``。

    注意：幕（act）不是章。用这个函数拿"章节"会漏掉无章节小说——
    需要完整结构请用 :func:`build_structure`。
    """
    structure = build_structure(text, "compat")
    return [(n.node_id, n.start_offset, n.end_offset, n.title) for n in structure.chapters]