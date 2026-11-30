# -*- coding: utf-8 -*-
"""NCE P2~P5 全链冒烟（模拟 LLM，2 章最小样本）。

链路：索引 → 理解（假模型）→ 证据入库（严格 Span 校验 + 编造引文拦截）
→ 检索（BM25/实体/RRF）→ Context Builder（retrieve 模式）→ Source Gate
→ runner 收口点（context_policy 声明驱动，未声明行为逐字节不变）。

按「Feature First / Test Later」策略：本文件是 P2~P5 的**阶段验收**测试，
不是每步开发的回归网——集中验证真实模型评测仍留 P6。
"""
from pathlib import Path

import pytest

from novel_context.service import index_novel
from novel_context.understanding.service import read_units
from novel_context.understanding.store import UnderstandingStore
from novel_context.evidence import EvidenceRepository, load_ledger
from novel_context.retrieval import (EvidenceRetrievalService, build_index,
                                     load_index, plan_query)
from novel_context.context import build_context
from novel_context.context.policies import ContextPolicy

import test_novel_context_understanding as U     # 复用同一份假模型与 2 章 fixture

BOOK = U.BOOK                                    # 两幕样本（≥2 章/幕，标准格式）


def _index(tmp_path: Path, text: str = BOOK):
    folder = tmp_path / "proj"
    folder.mkdir(parents=True, exist_ok=True)
    book = folder / "book.txt"
    book.write_text(text, encoding="utf-8", newline="")
    return index_novel(book, novel_id="proj")


def _fabricated_quote() -> str:
    """一条必然不在原文里的引文（测试内固定，不依赖随机）。"""
    return "白素贞在一千米高空用火箭助推器飞过了雷峰塔"


def test_p2_p5_fullchain_with_mock_llm(tmp_path):
    novel = _index(tmp_path)

    # ---- P1（复用）：假模型读单元，产物引用可回溯 ----
    analyses = read_units(novel, provider=U.FakeModel().gateway)
    assert len(analyses) == 2
    assert all(a.evidence_refs for a in analyses)

    # ---- P2 证据入库：逐字 verified，Span 落盘；编造进 pending（不许静默通过）----
    ustore = UnderstandingStore(novel.store)
    repo = EvidenceRepository(novel, ustore)
    for a in analyses:
        repo.ingest_analysis(a)
    ledger = repo.finalize()
    repo.save()
    assert ledger.stats["integrity"].get("verified", 0) >= 1
    assert ledger.evidence, "真实引文应入库为 Evidence 实体"
    for ev in ledger.evidence:
        assert ev.source_integrity["status"] in ("verified", "loose_aligned")
        assert ev.claim_support.get("status")
    # 回读
    ledger2 = load_ledger(novel, ustore)
    assert ledger2 is not None and len(ledger2.evidence) == len(ledger.evidence)

    # ---- P3 检索：BM25 命中 + RRF 融合 + 索引落盘回读；dense 诚实缺席 ----
    idx = build_index(novel)
    novel.store.save_retrieval_index(novel.version_id, idx.to_dict())
    svc = EvidenceRetrievalService(idx)
    res = svc.retrieve(plan_query("白素贞 断桥 等待", top_k=5))
    assert res.hits and res.hits[0].rank == 1
    assert res.channels["dense"] == 0            # 未启用 dense → 0（未参与）
    idx2 = load_index(novel)
    res2 = EvidenceRetrievalService(idx2).retrieve(plan_query("断桥", top_k=3))
    assert res2.hits

    # ---- P4 Context Builder：retrieve 模式产出片段 + manifest；预算内不不足 ----
    pol = ContextPolicy.from_dict({"program": "nce", "mode": "retrieve", "top_k": 4})
    pkg = build_context({"stage": "script_scenes", "unit_key": "E01-S01",
                         "query": "白素贞 断桥 等待", "context_from": []},
                        novel=novel, upstream={}, policy=pol,
                        budget_chars=4000, authority={"episodes": 1})
    assert not pkg.insufficient
    frags = pkg.data["小说上下文"]["片段"]
    assert frags and all("原文" in f and "位置" in f for f in frags)
    assert pkg.manifest["mode"] == "retrieve" and pkg.manifest["fragments"]

    # ---- Source Gate：编造引文被拦，逐字引文通过；缺原文 = CONFIG 违规 ----
    from pipeline.submissions.deterministic_gates import run_program_gate
    real_quote = ledger.evidence[0].source_integrity  # 逐字引文（verified 的 quote）
    real = novel.store.load_span(novel.version_id,
                                 ledger.evidence[0].source_integrity["span_id"]).quote
    doc = {"rows": [{"evidence": real}, {"evidence": _fabricated_quote()}]}
    r = run_program_gate("source", doc, decl={"deterministic_gate": {"program": "source"}},
                         docs={"_book": novel.canonical_text}, authority={}, strict=True)
    assert len(r["issues"]) == 1 and "源核验不过" in r["issues"][0]
    r0 = run_program_gate("source", {"rows": [{"evidence": real}]},
                          decl={"deterministic_gate": {"program": "source"}},
                          docs={"_book": novel.canonical_text}, authority={}, strict=True)
    assert r0["issues"] == []
    r1 = run_program_gate("source", {}, decl={"deterministic_gate": {"program": "source"}},
                          docs={}, authority={}, strict=True)
    assert r1["issues"] and "缺原文" in r1["issues"][0]


def test_runner_context_policy_hook_legacy_unchanged(tmp_path):
    """未声明 context_policy 的提交走旧路径——输出与旧 _context_json 完全一致。"""
    from pipeline.submissions import runner

    root = tmp_path / "proj"
    root.mkdir()
    (root / "book.txt").write_text("第一段。第二段。", encoding="utf-8")
    decl = {"id": "cast", "inputs": {"a": 1}}
    unit = {"_key": "whole"}
    old = runner._context_json(decl, root, {}, 500, authority={"episodes": 2})
    new = runner._context_json_with_policy(decl, root, {}, unit, 500,
                                           authority={"episodes": 2}, ctx_tokens=1000)
    assert old == new


def test_runner_context_policy_hook_retrieve_mode(tmp_path):
    """声明 context_policy 的提交走 Builder——retrieve 片段代替全本，manifest 完整。"""
    from pipeline.submissions import runner

    root = tmp_path / "proj"
    root.mkdir()
    (root / "book.txt").write_text(BOOK, encoding="utf-8", newline="")
    decl = {"id": "script_scenes",
            "context_policy": {"program": "nce", "mode": "retrieve", "top_k": 4}}
    unit = {"_key": "E01-S01", "sceneName": "断桥相会",
            "_episode": {"synopsis": "白素贞断桥等待许仙"}}
    out = runner._context_json_with_policy(decl, root, {}, unit, 4000,
                                           authority={"episodes": 1}, ctx_tokens=131072)
    import json
    data = json.loads(out)
    assert "小说上下文" in data and data["小说上下文"]["片段"]
    assert any("断桥" in f["原文"] or "白素贞" in f["原文"]
               for f in data["小说上下文"]["片段"])
