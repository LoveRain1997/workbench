# -*- coding: utf-8 -*-
"""命令行入口：``python -m novel_context <命令>``

命令：
- ``index <book.txt>``  索引原文（版本 + 结构树），默认落盘到小说同级 ``novel_context/``
- ``span <book.txt> --paragraph PAR_001``  取一个自然段生成证据 Span 并做程序校验
- ``verify <book.txt> --span <span.json>``  用当前原文校验已有 Span（位置漂移则尝试重定位）
- ``versions <dir>``    列出某个 store 下的全部版本（按创建时间）
- ``map-volumes <book.txt> --volumes <dir>``  Node 分卷（vol-NN.txt）↔ 结构节点映射
- ``format-scan <book.txt>``        文档格式侦察第 0 步：候选标题 / 候选内容单元
- ``format-discover <book.txt>``    文档格式侦察第 1~2 步：LLM 发现 + 受限规则编译 → Profile
- ``format-validate <book.txt> --profile <p.json>``  按 Profile 解析全书并做结构校验
- ``format-benchmark``            五种文档格式 × 7 项指标：固定规则 vs Profile 驱动（不调模型）
- ``units <book.txt>``              看分析单元怎么切：哪些结构节点成了单元、哪些正文没被覆盖
- ``understand <book.txt>``        把小说读成完整理解（逐单元 → 跨单元 → 全书 → 校准）
- ``show <book.txt> --what <名字>``  查看已落盘的理解产物
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from novel_context.format.compiler import KNOWN_SPECIAL_KEYWORDS
from novel_context.format.discovery import (
    discover_format,
    refine_with_feedback,
    validate_structure,
)
from novel_context.format.profile import DocumentFormatProfile
from novel_context.format.scanner import scan_document
from novel_context.service import index_novel, load_indexed, parse_with_profile
from novel_context.source.spans import EvidenceSpan, make_span, relocate_span, verify_span
from novel_context.source.store import NovelContextStore, store_for_book
from novel_context.source.structure import (
    NODE_TYPES,
    PROFILE_PARSER_VERSION,
    build_structure,
)
from novel_context.understanding.model import ModelGateway
from novel_context.understanding.units import UnitPolicy, build_analysis_units


def _print_json(data: dict) -> None:
    print(json.dumps(data, ensure_ascii=False, indent=1))


def cmd_index(args: argparse.Namespace) -> int:
    book = Path(args.book)
    if not book.is_file():
        print(f"找不到小说文件：{book}", file=sys.stderr)
        return 2
    profile = None
    if args.profile:
        profile_path = Path(args.profile)
        if not profile_path.is_file():
            print(f"找不到 Profile 文件：{profile_path}", file=sys.stderr)
            return 2
        profile = DocumentFormatProfile.from_dict(
            json.loads(profile_path.read_text(encoding="utf-8")))
    store = NovelContextStore(Path(args.out)) if args.out else store_for_book(book)
    result = index_novel(book, novel_id=args.novel_id, store=store,
                         persist=not args.no_persist, format_profile=profile)
    v = result.version
    s = result.structure
    payload = {
        "novel_id": result.novel_id,
        "version_id": v.version_id,
        "display_id": v.display_id,
        "raw_source_hash": v.raw_source_hash,
        "decoded_text_hash": v.decoded_text_hash,
        "canonical_text_hash": v.canonical_text_hash,
        "normalization_version": v.normalization_version,
        "char_count": v.char_count,
        "node_count": len(s.nodes),
        "paragraph_count": len(s.paragraphs),
        "parser_version": s.parser_version,
        "store": str(store.root) if not args.no_persist else None,
        "nodes": [
            {"node_id": n.node_id, "node_type": n.node_type, "title": n.title,
             "level": n.level, "parent_id": n.parent_id,
             "start_offset": n.start_offset, "end_offset": n.end_offset,
             "paragraphs": len(n.paragraph_ids)}
            for n in s.nodes
        ],
    }
    _print_json(payload)
    return 0


def cmd_span(args: argparse.Namespace) -> int:
    book = Path(args.book)
    if not book.is_file():
        print(f"找不到小说文件：{book}", file=sys.stderr)
        return 2
    result = index_novel(book, novel_id=args.novel_id, persist=False)
    para = result.structure.paragraph_by_id(args.paragraph)
    if para is None:
        print(f"没有这个自然段：{args.paragraph}", file=sys.stderr)
        return 2
    node = result.structure.node_by_id(para.node_id)
    span = make_span(
        result.canonical_text, para.start_offset, para.end_offset,
        node_id=para.node_id,
        source_version_id=result.version.version_id,
    )
    check = verify_span(result.canonical_text, span,
                        source_version_id=result.version.version_id)
    payload = {
        "span": span.to_dict(),
        "node": node.to_dict() if node else None,
        "verification": {"ok": check.ok, "status": check.status, "detail": check.detail},
    }
    if args.save:
        store = store_for_book(book)
        store.save_span(result.version.version_id, span)
        payload["saved_to"] = str(
            store.version_dir(result.version.version_id) / "spans" / f"{span.span_id}.json")
    _print_json(payload)
    return 0 if check.ok else 1


def cmd_verify(args: argparse.Namespace) -> int:
    book = Path(args.book)
    if not book.is_file():
        print(f"找不到小说文件：{book}", file=sys.stderr)
        return 2
    span_data = json.loads(Path(args.span).read_text(encoding="utf-8"))
    span = EvidenceSpan.from_dict(span_data)
    result = index_novel(book, novel_id=args.novel_id, persist=False)
    check = verify_span(result.canonical_text, span,
                        source_version_id=result.version.version_id)
    payload = {
        "version_id": result.version.version_id,
        "display_id": result.version.display_id,
        "span_id": span.span_id,
        "verification": {"ok": check.ok, "status": check.status, "detail": check.detail},
    }
    if not check.ok:
        reloc = relocate_span(result.canonical_text, span,
                              source_version_id=result.version.version_id)
        payload["relocation"] = {
            "status": reloc.status,
            "candidates": reloc.candidates,
            "detail": reloc.detail,
            "start_offset": reloc.start_offset,
            "end_offset": reloc.end_offset,
        }
    _print_json(payload)
    return 0 if check.ok else 1


def cmd_format_scan(args: argparse.Namespace) -> int:
    """第 0 步：扫描候选标题与候选内容单元（**不做语义分类**）。"""
    book = Path(args.book)
    if not book.is_file():
        print(f"找不到小说文件：{book}", file=sys.stderr)
        return 2
    result = index_novel(book, novel_id=args.novel_id, persist=False)
    scan = scan_document(result.canonical_text, result.version.version_id)
    payload = {
        "version_id": result.version.version_id,
        "canonical_text_hash": result.version.canonical_text_hash,
        "scanner_version": scan.scanner_version,
        "candidate_headings": [h.to_dict() for h in scan.headings],
        "candidate_units": [u.to_dict() for u in scan.units],
        "stats": dict(scan.stats or {}),
    }
    _print_json(payload)
    return 0


def _resolve_provider(provider_id: str | None) -> dict | None:
    """取 LLM 档案（惰性导入，避免 CLI 顶层依赖 backend.llm）。"""
    try:
        from config import settings
    except Exception:                                    # pragma: no cover - 环境兜底
        return None
    if provider_id:
        return settings.get_provider(provider_id)
    return settings.get_active()


def _make_llm_caller(provider: dict):
    """构造真实模型调用器。"""
    from llm.client import complete_json

    def caller(system: str, user: str) -> dict:
        return complete_json(provider, system, user, operation="nce_understand")

    return caller


def _profile_cache_path(cache_dir: Path, cache_key: str) -> Path:
    return Path(cache_dir) / f"format_profile_{cache_key[:16]}.json"


def _need_provider(provider_id: str | None):
    provider = _resolve_provider(provider_id)
    if provider is None:
        print("找不到可用的 LLM 档案（config/llm.yaml）——可用 --provider-id 指定",
              file=sys.stderr)
    return provider


def _load_or_index(args: argparse.Namespace):
    """读当前生效版本（已索引过就复用磁盘上的结构与理解产物）。"""
    book = Path(args.book)
    if not book.is_file():
        print(f"找不到小说文件：{book}", file=sys.stderr)
        raise SystemExit(2)
    store = NovelContextStore(Path(args.out)) if args.out else None
    return load_indexed(book, novel_id=args.novel_id, store=store)


def _unit_policy(args: argparse.Namespace) -> UnitPolicy:
    return UnitPolicy(target_unit_chars=args.target_chars,
                      merge_small_siblings=bool(args.merge_small))


# ---------------------------------------------------------------- 理解层

def cmd_units(args: argparse.Namespace) -> int:
    """看分析单元怎么切（**不调模型**）：哪些结构节点成了单元、哪些正文没被覆盖。"""
    result = _load_or_index(args)
    manifest = build_analysis_units(result.structure, result.canonical_text,
                                    policy=_unit_policy(args))
    _print_json({
        "version_id": result.version_id,
        "display_id": result.version.display_id,
        "parser_version": result.structure.parser_version,
        "synthetic": manifest.synthetic,
        "policy": manifest.policy.to_dict(),
        "coverage": manifest.coverage(len(result.canonical_text)),
        "units": [{"unit_id": u.unit_id, "unit_type": u.unit_type, "title": u.title,
                   "ordinal": u.ordinal, "part": u.part, "char_count": u.char_count,
                   "paragraphs": len(u.paragraph_ids), "unit_hash": u.unit_hash[:19] + "…"}
                  for u in manifest.units],
        "uncovered": [dict(x) for x in manifest.uncovered],
        "oversized": [dict(x) for x in manifest.oversized],
    })
    return 0


def cmd_understand(args: argparse.Namespace) -> int:
    """把一部小说读成完整理解：单元 → 实体消歧 → 跨单元关系 → 人物状态 → 全书 → 校准。"""
    from novel_context.understanding import (
        ReadingPolicy,
        UnitPolicy,
        understand,
    )
    from novel_context.understanding.global_reader import ContextBudgetExceeded

    novel = _load_or_index(args)
    store = novel.store

    if args.discover:
        # 先做格式侦察，再按 Profile 重新解析结构（只在内存里，不改已发布版本）
        provider = _need_provider(args.provider_id)
        if provider is None:
            return 2
        discovery = discover_format(
            novel.canonical_text, novel.version_id, caller=_make_llm_caller(provider),
            canonical_text_hash=novel.version.canonical_text_hash,
            model_id=f"{provider.get('id')}/{provider.get('model')}",
            generation_config={"temperature": provider.get("temperature"),
                               "max_tokens": provider.get("max_tokens")},
            allowed_node_types=frozenset(NODE_TYPES),
            known_special_keywords=KNOWN_SPECIAL_KEYWORDS)
        profile = discovery.profile
        if not args.no_refine:
            structure = build_structure(novel.canonical_text, novel.version_id,
                                        format_profile=profile)
            report = validate_structure(novel.canonical_text, structure, scan=discovery.scan)
            profile, _, _ = refine_with_feedback(
                novel.canonical_text, novel.version_id, profile, report,
                caller=_make_llm_caller(provider), scan=discovery.scan,
                canonical_text_hash=novel.version.canonical_text_hash,
                model_id=f"{provider.get('id')}/{provider.get('model')}",
                allowed_node_types=frozenset(NODE_TYPES))
        novel = parse_with_profile(novel, profile)
        if store is not None:
            store.save_format_profile(profile)          # 留档：这次理解用的是哪份格式理解

    provider = _need_provider(args.provider_id)
    if provider is None:
        return 2
    steps = [s.strip() for s in args.steps.split(",") if s.strip()] or None
    try:
        report = understand(
            novel, provider=ModelGateway.for_provider(provider), steps=steps,
            strategy=args.strategy, force=args.force,
            policy=ReadingPolicy(units=UnitPolicy(
                target_unit_chars=args.target_chars,
                merge_small_siblings=bool(args.merge_small))))
    except ContextBudgetExceeded as exc:
        print(f"上下文放不下：{exc}", file=sys.stderr)
        return 3
    _print_json({
        "book": str(Path(args.book)),
        "novel_id": novel.novel_id,
        "display_id": novel.version.display_id,
        "parser_version": novel.structure.parser_version,
        "profile_applied": novel.profile_applied,
        "provider": {"id": provider.get("id"), "model": provider.get("model")},
        "store": str(store.root) if store else None,
        "report": report,
    })
    return 0


def cmd_show(args: argparse.Namespace) -> int:
    """查看已经落盘的理解产物。"""
    novel = _load_or_index(args)
    store = novel.store
    root = store.root / "understanding" / novel.version_id
    simple = {"units": "units.json", "entities": "entities.json",
              "relations": "relations.json", "states": "states.json",
              "global": "global.json", "evidence": "evidence_refs.json",
              "cache": "cache_index.json", "reconciliation": "reconciliation.json"}
    if args.what == "analyses":
        if args.unit:
            data = store.read_json(root / "units" / f"{args.unit}.json")
            _print_json(data or {"error": f"没有单元 {args.unit} 的分析"})
        else:
            data = store.read_json(root / "cache_index.json") or {}
            _print_json({"unit_states": data.get("units") or {},
                         "artifacts": data.get("artifacts") or {}})
        return 0
    data = store.read_json(root / simple[args.what])
    _print_json(data or {"error": f"还没有 {args.what}——先跑 understand",
                         "looked_at": str(root / simple[args.what])})
    return 0


def cmd_format_discover(args: argparse.Namespace) -> int:
    """第 1~2 步：LLM 格式发现 + 受限规则编译 → DocumentFormatProfile。"""
    book = Path(args.book)
    if not book.is_file():
        print(f"找不到小说文件：{book}", file=sys.stderr)
        return 2
    result = index_novel(book, novel_id=args.novel_id, persist=False)

    provider = _resolve_provider(args.provider_id)
    if provider is None:
        print("找不到可用的 LLM 档案（config/llm.yaml）——"
              "可用 --provider-id 指定，或先跑 format-scan 看扫描结果",
              file=sys.stderr)
        return 2

    gen_cfg = {
        "temperature": provider.get("temperature"),
        "max_tokens": provider.get("max_tokens"),
    }
    discovery = discover_format(
        result.canonical_text, result.version.version_id,
        caller=_make_llm_caller(provider),
        canonical_text_hash=result.version.canonical_text_hash,
        model_id=str(provider.get("id") or ""),
        generation_config=gen_cfg,
        allowed_node_types=frozenset(NODE_TYPES),
        known_special_keywords=KNOWN_SPECIAL_KEYWORDS,
    )

    profile = discovery.profile
    report_payload = None
    refine_payload = None
    if args.refine:
        structure = build_structure(
            result.canonical_text, result.version.version_id, format_profile=profile)
        report = validate_structure(result.canonical_text, structure, scan=discovery.scan)
        report_payload = report.to_dict()
        new_profile, new_report, refine_warnings = refine_with_feedback(
            result.canonical_text, result.version.version_id, profile, report,
            caller=_make_llm_caller(provider),
            scan=discovery.scan,
            canonical_text_hash=result.version.canonical_text_hash,
            model_id=str(provider.get("id") or ""),
            generation_config=gen_cfg,
            allowed_node_types=frozenset(NODE_TYPES),
        )
        profile = new_profile
        refine_payload = {
            "warnings": list(refine_warnings),
            "report": new_report.to_dict(),
            "profile_id": new_profile.profile_id,
            "cache_key": new_profile.cache_key,
        }

    saved_to = None
    if args.cache_dir:
        path = _profile_cache_path(Path(args.cache_dir), profile.cache_key)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            json.dumps(profile.to_dict(), ensure_ascii=False, indent=1, sort_keys=True),
            encoding="utf-8")
        saved_to = str(path)

    payload = {
        "version_id": result.version.version_id,
        "canonical_text_hash": result.version.canonical_text_hash,
        "provider_id": provider.get("id"),
        "model": provider.get("model"),
        "profile": profile.to_dict(),
        "story_profile": (discovery.story_profile.to_dict()
                          if discovery.story_profile else None),
        "warnings": list(discovery.warnings),
        "report": report_payload,
        "refine": refine_payload,
        "cache_key": profile.cache_key,
        "saved_to": saved_to,
    }
    _print_json(payload)
    return 0


def cmd_format_validate(args: argparse.Namespace) -> int:
    """按 Profile 解析全书，并做程序结构校验（**不调用模型**）。"""
    book = Path(args.book)
    if not book.is_file():
        print(f"找不到小说文件：{book}", file=sys.stderr)
        return 2
    profile_path = Path(args.profile)
    if not profile_path.is_file():
        print(f"找不到 Profile 文件：{profile_path}", file=sys.stderr)
        return 2
    profile = DocumentFormatProfile.from_dict(
        json.loads(profile_path.read_text(encoding="utf-8")))

    result = index_novel(book, novel_id=args.novel_id, persist=False)
    structure = build_structure(
        result.canonical_text, result.version.version_id, format_profile=profile)
    scan = scan_document(result.canonical_text, result.version.version_id)
    report = validate_structure(result.canonical_text, structure, scan=scan)

    payload = {
        "version_id": result.version.version_id,
        "profile_id": profile.profile_id,
        "parser_version": structure.parser_version,
        "profile_applied": structure.parser_version == PROFILE_PARSER_VERSION,
        "node_count": len(structure.nodes),
        "paragraph_count": len(structure.paragraphs),
        "nodes": [
            {"node_id": n.node_id, "node_type": n.node_type, "title": n.title,
             "level": n.level, "parent_id": n.parent_id,
             "start_offset": n.start_offset, "end_offset": n.end_offset,
             "paragraphs": len(n.paragraph_ids)}
            for n in structure.nodes
        ],
        "report": report.to_dict(),
    }
    _print_json(payload)
    return 0


def cmd_format_benchmark(args: argparse.Namespace) -> int:
    """五种文档格式 × 7 项指标：固定规则 vs Profile 驱动（**不调模型**）。"""
    from novel_context.format import format_table, run_benchmark, summarize

    wanted = [s.strip() for s in args.samples.split(",") if s.strip()] if args.samples else None
    results = run_benchmark(wanted)
    summary = summarize(results)
    if args.json:
        _print_json(summary)
        return 0
    print(format_table(summary))
    print()
    print("样本：")
    for sample_id in dict.fromkeys(r.sample_id for r in results):
        rows = [r for r in results if r.sample_id == sample_id]
        print(f"  {sample_id}（{rows[0].title}）")
        for r in rows:
            print(f"    {r.path:8} 单元 {len(r.facts['units'])} 个｜"
                  f"场景 {r.facts['scene_nodes']}/{r.facts['separators_expected']}｜"
                  f"丢失正文 {r.facts['dropped_chars']} 字"
                  + (f"｜非正文误识别 {r.facts['non_body_misrecognized']}"
                     if r.facts["non_body_misrecognized"] else ""))
    return 0


def cmd_map_volumes(args: argparse.Namespace) -> int:
    """Node 分卷（vol-NN.txt）↔ Python 结构节点映射（P0-1D，**不调模型**）。"""
    from novel_context.source.volume_mapping import map_volumes_from_dir, summarize_coverage

    novel = _load_or_index(args)
    volumes_dir = Path(args.volumes)
    if not volumes_dir.is_dir():
        print(f"找不到分卷目录：{volumes_dir}", file=sys.stderr)
        return 2
    mappings = map_volumes_from_dir(novel.canonical_text, novel.structure, volumes_dir)
    if not mappings:
        print(f"{volumes_dir} 里没有 vol-NN.txt", file=sys.stderr)
        return 2
    coverage = summarize_coverage(novel.structure, mappings)
    if novel.store is not None:
        novel.store.save_volume_mapping(novel.version_id, {
            "volumes_dir": str(volumes_dir), "coverage": coverage,
            "mappings": [m.to_dict(structure=novel.structure) for m in mappings]})
    _print_json({
        "version_id": novel.version_id,
        "display_id": novel.version.display_id,
        "volumes_dir": str(volumes_dir),
        "parser_version": novel.structure.parser_version,
        "coverage": coverage,
        "mappings": [m.to_dict(structure=novel.structure) for m in mappings],
    })
    # 有任何一卷定不准就不是完整映射：用退出码告诉调用方，而不是只在 JSON 里写一笔
    return 0 if coverage["volumes_located"] == len(mappings) else 1


def cmd_versions(args: argparse.Namespace) -> int:
    store = NovelContextStore(Path(args.dir))
    rows = []
    for v in store.list_versions():
        rows.append({
            "version_id": v.version_id,
            "display_id": v.display_id,
            "created_at": v.created_at,
            "char_count": v.char_count,
            "node_count": v.node_count,
            "canonical_text_hash": v.canonical_text_hash,
            "raw_source_hash": v.raw_source_hash,
        })
    _print_json({"store": str(store.root), "versions": rows,
                 "current": store.current_version_id()})
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="novel_context", description="Novel Context Engine 原文层工具")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p_index = sub.add_parser("index", help="索引原文：版本 + 结构树")
    p_index.add_argument("book", help="小说文件路径（book.txt）")
    p_index.add_argument("--out", help="存储目录（默认：小说同级 novel_context/）")
    p_index.add_argument("--novel-id", help="小说 ID（默认取上级目录名）")
    p_index.add_argument("--no-persist", action="store_true", help="只建结构不落盘")
    p_index.add_argument("--profile", help="格式 Profile JSON：首次发布时按它解析结构树")
    p_index.set_defaults(func=cmd_index)

    p_span = sub.add_parser("span", help="取自然段生成证据 Span 并校验")
    p_span.add_argument("book")
    p_span.add_argument("--paragraph", required=True, help="自然段 ID，如 PAR_003")
    p_span.add_argument("--novel-id")
    p_span.add_argument("--save", action="store_true", help="同时把 Span 落盘")
    p_span.set_defaults(func=cmd_span)

    p_verify = sub.add_parser("verify", help="用当前原文校验已有 Span")
    p_verify.add_argument("book")
    p_verify.add_argument("--span", required=True, help="Span JSON 文件路径")
    p_verify.add_argument("--novel-id")
    p_verify.set_defaults(func=cmd_verify)

    p_versions = sub.add_parser("versions", help="列出 store 下的全部版本")
    p_versions.add_argument("dir", help="store 目录（通常是小说同级 novel_context/）")
    p_versions.set_defaults(func=cmd_versions)

    p_map = sub.add_parser("map-volumes", help="Node 分卷（vol-NN.txt）↔ 结构节点映射（不调模型）")
    p_map.add_argument("book", help="小说文件路径（book.txt）")
    p_map.add_argument("--volumes", required=True, help="Node stage_chunk 写出 vol-NN.txt 的目录")
    p_map.add_argument("--novel-id")
    p_map.add_argument("--out", help="存储目录（默认：小说同级 novel_context/）")
    p_map.set_defaults(func=cmd_map_volumes)

    p_scan = sub.add_parser("format-scan", help="扫描候选标题与候选内容单元")
    p_scan.add_argument("book", help="小说文件路径（book.txt）")
    p_scan.add_argument("--novel-id")
    p_scan.set_defaults(func=cmd_format_scan)

    p_discover = sub.add_parser("format-discover", help="LLM 格式发现 → DocumentFormatProfile")
    p_discover.add_argument("book", help="小说文件路径（book.txt）")
    p_discover.add_argument("--novel-id")
    p_discover.add_argument("--provider-id", help="LLM 档案 ID（默认取 active）")
    p_discover.add_argument("--cache-dir", help="Profile 缓存目录（按 cache_key 落盘）")
    p_discover.add_argument("--refine", action="store_true",
                            help="解析全书 → 结构校验 → 只把异常区域回灌模型再修一轮")
    p_discover.set_defaults(func=cmd_format_discover)

    p_validate = sub.add_parser("format-validate", help="按 Profile 解析全书并做结构校验")
    p_validate.add_argument("book", help="小说文件路径（book.txt）")
    p_validate.add_argument("--profile", required=True, help="Profile JSON 文件路径")
    p_validate.add_argument("--novel-id")
    p_validate.set_defaults(func=cmd_format_validate)

    p_bench = sub.add_parser("format-benchmark", help="五种文档格式 × 7 项指标（不调模型）")
    p_bench.add_argument("--samples", help="只跑某些样本，逗号分隔（默认全部五个）")
    p_bench.add_argument("--json", action="store_true", help="输出完整 JSON 而不是表格")
    p_bench.set_defaults(func=cmd_format_benchmark)

    understanding_flags = [
        (["--novel-id"], {"help": "小说 ID（默认取上级目录名）"}),
        (["--out"], {"help": "存储目录（默认：小说同级 novel_context/）"}),
        (["--target-chars"], {"type": int, "default": UnitPolicy().target_unit_chars,
                              "help": "单元正文超过多少字按段落边界切块"}),
        (["--merge-small"], {"action": "store_true",
                             "help": "把同一父节点下相邻的小单元合并（默认按契约不合并）"}),
    ]

    p_units = sub.add_parser("units", help="看分析单元怎么切（不调模型）")
    p_units.add_argument("book", help="小说文件路径（book.txt）")
    for flags, kw in understanding_flags:
        p_units.add_argument(*flags, **kw)
    p_units.set_defaults(func=cmd_units)

    p_understand = sub.add_parser("understand", help="把小说读成完整理解（逐单元→跨单元→全书）")
    p_understand.add_argument("book", help="小说文件路径（book.txt）")
    for flags, kw in understanding_flags:
        p_understand.add_argument(*flags, **kw)
    p_understand.add_argument("--provider-id", help="LLM 档案 ID（默认取 active）")
    p_understand.add_argument("--steps", default="units,entities,relations,states,global,reconcile",
                              help="逗号分隔：units,entities,relations,states,global,reconcile")
    p_understand.add_argument("--strategy", default="auto",
                              help="全书理解策略：auto / full_context / unit_rolling")
    p_understand.add_argument("--discover", action="store_true",
                              help="先做 LLM 格式侦察，再按 Profile 解析结构")
    p_understand.add_argument("--no-refine", action="store_true",
                              help="格式侦察后不做异常回灌那一轮")
    p_understand.add_argument("--force", action="store_true", help="忽略语义缓存，全部重算")
    p_understand.set_defaults(func=cmd_understand)

    p_show = sub.add_parser("show", help="查看已落盘的理解产物")
    p_show.add_argument("book", help="小说文件路径（book.txt）")
    p_show.add_argument("--what", required=True,
                       help="units / analyses / entities / relations / states / global / "
                            "evidence / cache / reconciliation")
    p_show.add_argument("--unit", help="配合 --what analyses：只看某个单元")
    p_show.add_argument("--novel-id")
    p_show.add_argument("--out")
    p_show.set_defaults(func=cmd_show)

    args = ap.parse_args(argv)
    return int(args.func(args) or 0)


if __name__ == "__main__":
    raise SystemExit(main())
