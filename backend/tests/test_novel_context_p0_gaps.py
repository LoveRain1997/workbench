# -*- coding: utf-8 -*-
"""已知缺口的 strict-xfail 登记册——**当前为空**。

它的用法（从 P0 审计沿用至今）：

- 每个尚未实现的缺口写成 **strict xfail**：今天失败（XPASS 不算通过）。
  修好后如果没人来改标记，pytest 会以 XPASS(strict) 报错提醒——
  避免"文档说要做、代码悄悄变了也没人知道"。
- 修复之后，占位测试转为正式断言，并从这里移出。

截至 2026-11-27，**F-01 ~ F-15 全部关闭**，登记册里没有任何 xfail。
下面的守卫测试保证这一点：以后要新增 xfail，必须回到这里登记并同步文档。

各缺口最终落在哪里
------------------

======  ==========================================================  ================================
编号    内容                                                        落点
======  ==========================================================  ================================
F-01~09 版本快照 / 三 Hash / 层级 / 标题分离 / 重绑定 / 原子发布 …  ``test_novel_context.py``
F-10    Node 分卷 ↔ Python 结构节点映射（P0-1D）                  ``test_novel_context_volume_mapping.py``
F-11    结构层级由格式侦察驱动（P0-1E）                            ``test_novel_context_format.py`` E / I 节
F-12    Analysis Unit 选择策略（P1-1）                             ``test_novel_context_understanding.py`` A 节
F-13    场景分隔符进结构树                                         ``test_novel_context_format.py`` E 节
F-14    五种文档格式 × 7 项指标评测                                 ``test_novel_context_format.py`` J 节
F-15    真实 LLM 通道实测（opt-in，默认不跑）                      ``test_novel_context_format.py`` K 节
======  ==========================================================  ================================

两点与最初占位测试不同的地方（占位测试断言的是当时的设想，实现时发现有更好的落点）：

- **F-11**：实现比原契约更严——模型**不能给正则**，只能选受限 ``rule_type``，
  匹配器由程序模板生成；原占位测试断言的是"模型直接给 pattern"的旧写法，已作废。
- **F-10 / F-12**：没有挂在 ``NovelStructure`` 上（``structure.volume_mapping`` /
  ``structure.analysis_units``），而是独立函数。结构树自己不携带正文、
  也不知道外部的分卷文件，这些东西挂不上去。
"""
import re
import sys
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

_TESTS = Path(__file__).resolve().parent


def test_the_gap_registry_is_empty():
    """novel_context 的测试里不允许有未登记的 xfail。

    要新增 xfail：先在本文件登记缺口编号与原因，并同步
    docs/NOVEL_CONTEXT_ENGINE_P0_AUDIT.md——不要悄悄加回来。
    """
    unregistered = []
    for path in sorted(_TESTS.glob("test_novel_context*.py")):
        for no, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
            if re.search(r"pytest\.mark\.xfail|pytest\.xfail", line):
                unregistered.append(f"{path.name}:{no}: {line.strip()}")
    assert unregistered == [], "存在未登记的 xfail：\n" + "\n".join(unregistered)
