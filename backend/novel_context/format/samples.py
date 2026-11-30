# -*- coding: utf-8 -*-
"""五种文档格式的评测样本（P0-1E-6 / 审计 F-14）——**样本与标准答案一起编写**。

每个样本是一段合成小说 + 它的结构真值（哪些是真标题、各是什么类型、谁是谁的父节点、
正文从哪开始、有几个场景分隔符）。真值由样本的作者随样本一起给出：
**这些是合成样本上的编写真值，不是独立的人工标注**——
真实长篇 + 独立人工标注（P1-0）仍然缺，不能拿这里的高分冒充那一项。

``judgment`` 是"模型的格式判断"：对一个**正确的**格式侦察模型应当给出的回答的脚本化表达。
它让评测可以不调模型地回答"程序有没有忠实地执行模型的格式判断"（7 项指标里的第 7 项），
并给出 Profile 驱动路径在理想判断下的上限。

``blind_spots`` 如实登记**扫描器的已知盲区**——扫描器根本没报成候选的标题，
后面的格式侦察与解析无论多正确都看不到它。不计入召回，但单独上报，不藏着。
"""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(frozen=True)
class FormatSample:
    sample_id: str
    title: str
    verifies: str                                    # 这个样本要验证的能力
    text: str
    # 真标题及其类型：(标题, node_type)。不含书名、人物表、附录等非正文区域
    narrative_headings: tuple[tuple[str, str], ...]
    # 非正文区域的标题行（书名、简介、人物表、目录、附录……）
    non_body_titles: tuple[str, ...] = ()
    # 正文从哪个标题开始；None = 原文开头就是正文
    body_start_title: str | None = None
    # 父子关系：(子标题, 父标题或 None)。None 表示它上面没有正文类的父节点
    parents: tuple[tuple[str, str | None], ...] = ()
    # 场景分隔符的个数（真值）
    separators: int = 0
    # 扫描器盲区：形似标题、但扫描器不会报成候选的行
    blind_spots: tuple[str, ...] = ()
    # "模型的格式判断"：(候选标题原文, proposed_type, rule)。rule 不带 node_type
    judgment: tuple[tuple[str, str, dict], ...] = ()
    notes: tuple[str, ...] = field(default=())


def _numbered(suffix: str, example: str, style: str = "chinese", prefix: str = "第") -> dict:
    return {"rule_type": "numbered_heading",
            "params": {"number_style": style, "prefix": prefix, "suffix": suffix},
            "examples": [example]}


def _exact(text: str) -> dict:
    return {"rule_type": "exact_heading", "params": {"text": text}, "examples": [text]}


def _known(keyword: str) -> dict:
    return {"rule_type": "known_special_section", "params": {"keyword": keyword},
            "examples": [keyword]}


def _markdown(level: int, example: str) -> dict:
    return {"rule_type": "markdown_heading", "params": {"markdown_level": level},
            "examples": [example]}


_SEPARATOR_RULE = {"rule_type": "scene_separator", "params": {"marker": "***"},
                   "examples": ["***"]}


WEB_NOVEL = FormatSample(
    sample_id="web_novel",
    title="传统网文",
    verifies="第 N 卷 / 第 N 章；作品相关不算正文；卷 > 章的层级",
    text=(
        "作品相关\n\n"
        "本书设定：修真世界，共三卷。\n\n"
        "第一卷 风起云涌\n\n"
        "卷首语：少年出山。\n\n"
        "第一章 渡口\n\n"
        "　　清晨的渡口起了雾，雾里什么也看不清。\n\n"
        "　　少年背着一柄旧剑，站在渡口等船。\n\n"
        "第二章 断桥\n\n"
        "　　断桥上的雪很厚，桥那头没有人。\n\n"
        "第二卷 潮生\n\n"
        "第三章 归途\n\n"
        "　　潮水漫过了石阶，他终于回来了。\n"
    ),
    narrative_headings=(
        ("第一卷 风起云涌", "volume"), ("第一章 渡口", "chapter"),
        ("第二章 断桥", "chapter"), ("第二卷 潮生", "volume"), ("第三章 归途", "chapter"),
    ),
    non_body_titles=("作品相关",),
    body_start_title="第一卷 风起云涌",
    parents=(("第一章 渡口", "第一卷 风起云涌"), ("第二章 断桥", "第一卷 风起云涌"),
             ("第一卷 风起云涌", None), ("第二卷 潮生", None), ("第三章 归途", "第二卷 潮生")),
    judgment=(
        ("作品相关", "appendix", _exact("作品相关")),
        ("第一卷 风起云涌", "volume", _numbered("卷", "第一卷 风起云涌")),
        ("第二卷 潮生", "volume", _numbered("卷", "第二卷 潮生")),
        ("第一章 渡口", "chapter", _numbered("章", "第一章 渡口")),
        ("第二章 断桥", "chapter", _numbered("章", "第二章 断桥")),
        ("第三章 归途", "chapter", _numbered("章", "第三章 归途")),
    ),
    notes=("卷首语只有一句，太短，不成单元——如实进 uncovered。",),
)

MARKDOWN_NOVEL = FormatSample(
    sample_id="markdown_novel",
    title="Markdown 小说",
    verifies="标题层级、幕、场景分隔符、人物表 / 附录不算正文",
    text=(
        "# **《山雨》**\n\n"
        "**类型：** 短篇\n\n"
        "## **出场人物**\n\n"
        "阿禾，樵夫。\n\n"
        "## **故事正文**\n\n"
        "### **第一幕：上山的路**\n\n"
        "　　阿禾背着柴刀上山，露水打湿了裤脚。\n\n"
        "***\n\n"
        "　　半山腰下起了雨，他躲进一座破庙。\n\n"
        "### **第二幕：雨停之后**\n\n"
        "　　雨停了，他继续往上走。\n\n"
        "## **附录**\n\n"
        "　　一些设定说明。\n"
    ),
    narrative_headings=(("第一幕：上山的路", "act"), ("第二幕：雨停之后", "act")),
    non_body_titles=("《山雨》", "出场人物", "附录"),
    body_start_title="故事正文",
    parents=(("第一幕：上山的路", "故事正文"), ("第二幕：雨停之后", "故事正文")),
    separators=1,
    judgment=(
        ("《山雨》", "document", _markdown(1, "《山雨》")),
        ("出场人物", "character_reference", _exact("出场人物")),
        ("故事正文", "body_root", _exact("故事正文")),
        ("第一幕：上山的路", "act", _numbered("幕", "第一幕：上山的路")),
        ("第二幕：雨停之后", "act", _numbered("幕", "第二幕：雨停之后")),
        ("***", "scene", dict(_SEPARATOR_RULE)),
        ("附录", "appendix", _exact("附录")),
    ),
    notes=("第一幕里有一个 ***：Profile 路径应切出一个 scene 节点。",),
)

HEADING_LESS = FormatSample(
    sample_id="heading_less",
    title="无标题小说",
    verifies="没有任何标题：靠场景分隔符 / 连续文本块确定分析单元，正文一字不丢",
    text=(
        "　　渡船在雾里慢慢靠岸，船头的老船工一句话也没说。\n\n"
        "　　岸上的灯笼一盏一盏亮起来。\n\n"
        "***\n\n"
        "　　有人举着灯笼走进雾里。\n\n"
        "　　脚步声很轻，像是怕惊动什么。\n\n"
        "***\n\n"
        "　　灯笼灭了，雾里只剩下水声。\n"
    ),
    narrative_headings=(),
    body_start_title=None,
    separators=2,
    judgment=(("***", "scene", dict(_SEPARATOR_RULE)),),
    notes=("第一个分隔符之前的开篇没有标题，但同样是正文，不能丢。",),
)

MIXED = FormatSample(
    sample_id="mixed",
    title="混合格式小说",
    verifies="书名 / 简介 / 楔子 / 番外 / 附录；楔子、章、番外是兄弟而不是嵌套",
    text=(
        "《雾城》\n\n"
        "简介：一座常年起雾的城，和城里的人。\n\n"
        "楔子 雾起\n\n"
        "　　那年的雾来得特别早，九月就封了城门。\n\n"
        "第一章 入城\n\n"
        "　　沈砚第一次走进雾城，在城门口站了很久。\n\n"
        "第二章 旧宅\n\n"
        "　　旧宅的门没有锁，一推就开。\n\n"
        "番外 灯会\n\n"
        "　　灯会上人很多，沈砚没有去。\n\n"
        "附录\n\n"
        "一、人物小传\n\n"
        "　　沈砚，二十三岁。\n\n"
        "二、地名考\n\n"
        "　　雾城即临安。\n"
    ),
    narrative_headings=(("楔子 雾起", "prologue"), ("第一章 入城", "chapter"),
                        ("第二章 旧宅", "chapter"), ("番外 灯会", "extra")),
    non_body_titles=("《雾城》", "附录"),
    body_start_title="楔子 雾起",
    parents=(("楔子 雾起", None), ("第一章 入城", None), ("第二章 旧宅", None),
             ("番外 灯会", None)),
    judgment=(
        ("《雾城》", "document", _exact("《雾城》")),
        ("楔子 雾起", "prologue", _known("楔子")),
        ("第一章 入城", "chapter", _numbered("章", "第一章 入城")),
        ("第二章 旧宅", "chapter", _numbered("章", "第二章 旧宅")),
        ("番外 灯会", "extra", _known("番外")),
        ("附录", "appendix", _known("附录")),
    ),
    notes=("没有 markdown 级别：层级只能靠内置秩，楔子 / 章 / 番外必须排成兄弟。",),
)

IRREGULAR = FormatSample(
    sample_id="irregular",
    title="格式不规范小说",
    verifies="目录条目不是章、编号跳号、中英数字混用、标题无空格、错别字标题",
    text=(
        "第一章 启程\n\n"
        "　　天还没亮他就收拾好了行李，把仅有的几件衣服塞进包袱。\n\n"
        "　　出门的时候，院子里那棵老槐树上落着一只灰色的鸟。\n\n"
        "目录\n\n"
        "第一章 启程 …… 1\n\n"
        "第三章 山道 …… 9\n\n"
        "第4章 渡口 …… 15\n\n"
        "第三章 山道\n\n"
        "　　山道很陡。\n\n"
        "第4章 渡口\n\n"
        "　　渡口没有船。\n\n"
        "弟五章 迷路\n\n"
        "　　他走错了路。\n\n"
        "第五章终点\n\n"
        "　　终于到了。\n"
    ),
    narrative_headings=(("第一章 启程", "chapter"), ("第三章 山道", "chapter"),
                        ("第4章 渡口", "chapter"), ("第五章终点", "chapter")),
    non_body_titles=("目录",),
    body_start_title="第一章 启程",
    parents=(("第一章 启程", None), ("第三章 山道", None), ("第4章 渡口", None),
             ("第五章终点", None)),
    # "弟五章"是错别字：扫描器的中文编号正则只认"第"，根本不会把它报成候选——
    # 这是扫描器的盲区，格式侦察再准也看不见它
    blind_spots=("弟五章 迷路",),
    judgment=(
        ("第一章 启程", "chapter", _numbered("章", "第一章 启程", style="mixed")),
        ("第三章 山道", "chapter", _numbered("章", "第三章 山道", style="mixed")),
        ("第4章 渡口", "chapter", _numbered("章", "第4章 渡口", style="mixed")),
        ("第五章终点", "chapter", _numbered("章", "第五章终点", style="mixed")),
        ("目录", "appendix", _exact("目录")),
    ),
    notes=("目录夹在第一章后面：带页码的目录条目不是章，目录区域本身也不是正文。",),
)

SAMPLES: tuple[FormatSample, ...] = (WEB_NOVEL, MARKDOWN_NOVEL, HEADING_LESS, MIXED, IRREGULAR)

SAMPLES_BY_ID = {s.sample_id: s for s in SAMPLES}
