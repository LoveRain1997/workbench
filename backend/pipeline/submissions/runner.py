# -*- coding: utf-8 -*-
"""通用提交执行器：注册表声明驱动的唯一管线引擎（用户定稿架构公式的固化实现）。

架构公式：每次提交四件套 = 全本小说 + 该细项规则原文（skill pass 文档）+ 该细项 JSON schema
+ 系统提示词 → LLM（SDK 流式，模型由人主动选）→ 标准 JSON → 本地质量门（skill 原版门）
→ 不过：违规+原 JSON 回传修复 ≤2 轮 → 过门落盘。

分工（沿 shuohao.py 定调，本模块不复制它的职责）：
- registry.json：声明式提交注册表（unit/rules/schema/gates/context_from/units_from/assemble/output_file）
- skill .mjs 脚本：结构/语法/质量门说了算（shuohao.read_pass 读规则原文、shuohao.validate 跑原版门）
- llm/client.py：SDK 流式调用 + JSON 全保障（本模块只拼 prompt，不碰协议）
- 本模块：按声明派生单元、拼四件套、逐单元断点续跑、组装、声明式门校验 + 违规回传修复、
  提交记录落盘（projects/<pid>/submissions/<unit_id>.json）、拆分树查询

与旧 stages.py 的关系：旧版保留不删（对照/回滚用）；本模块为唯一推荐路径。
"""

import hashlib
import json
import logging
import re
import time
from contextlib import contextmanager
from pathlib import Path

from llm import client as llm_client          # 兼容引用（实际调用已走 glue.gateway，§10.3）
from glue import gateway                      # LLM 调用统一入口（校验+快照+Adapter）
from pipeline import novel                          # PROJECTS_DIR 权威源（动态读——测试可 monkeypatch）
from pipeline import shuohao
from pipeline.submissions import deterministic_gates as det_gates
from robust import errors as wb_errors
from robust import jobs

log = logging.getLogger("workbench.submissions.runner")

REGISTRY_PATH = Path(__file__).parent / "registry.json"
BACKEND = Path(__file__).resolve().parents[2]          # backend/（rules_dir 相对根）
# PROJECTS_DIR 以 novel.PROJECTS_DIR 为权威源（调用点动态读 novel.PROJECTS_DIR——
# 保持与 novel.py 单一定义；本地快照常量会脱离测试 monkeypatch 与运行期改指）

# 项目内目录约定
RECORDS_DIR = "submissions"            # projects/<pid>/submissions/<unit_id>.json 提交记录
UNIT_DIR = "work/submissions"          # projects/<pid>/work/submissions/<sub_id>/<unit_key>.json 单元缓存

_UNSAFE = re.compile(r'[\\/:*?"<>|#]+')
_GATE_PH = re.compile(r"^\{([a-z_]+)\}$")

_registry_cache: dict | None = None


# ---------------------------------------------------------------- 注册表

def load_registry(force: bool = False) -> dict:
    """读注册表（缓存；force 重读）。结构不合法直接 CONFIG 报错，不让坏声明流到运行期。"""
    global _registry_cache
    if _registry_cache is None or force:
        reg = json.loads(REGISTRY_PATH.read_text(encoding="utf-8"))
        subs = reg.get("submissions")
        if not isinstance(subs, list) or not subs:
            raise wb_errors.WorkbenchError("CONFIG", "registry.json 缺 submissions 声明")
        ids = [s.get("id") for s in subs]
        if not all(ids) or len(ids) != len(set(ids)):
            raise wb_errors.WorkbenchError("CONFIG", "registry.json 提交 id 缺失或重复")
        _validate_dep_contract(reg)
        _registry_cache = reg
    return _registry_cache


# ---------------------------------------------------------------- 依赖契约（P2）

def _declared_deps(decl: dict) -> list[dict]:
    return [d for d in (decl.get("upstream_deps") or []) if isinstance(d, dict)]


def _validate_dep_contract(reg: dict) -> None:
    """依赖契约一致性校验（加载即锁死三方认知，P2 目标）。

    真值来源（代码事实）：gates args 占位文件（.mjs 门要跑就必须有）+ units_from
    派生源 + 程序门 docs 消费（outline/script_merged）。任一真实消费的上游
    未被 upstream_deps 声明为 hard → CONFIG 报错——杜绝 Driver、Registry、
    质量门各自持有不同的依赖认知。book 由主流程强制检查，不进本契约。
    """
    known = {s.get("id") for s in reg["submissions"]}
    for s in reg["submissions"]:
        declared = _declared_deps(s)
        bad = [d.get("id") for d in declared if d.get("id") not in known]
        if bad:
            raise wb_errors.WorkbenchError(
                "CONFIG", f"提交 {s['id']} 的 upstream_deps 指向不存在的提交：{bad}")
        hard = {d.get("id") for d in declared if d.get("kind") == "hard"}
        uf = s.get("units_from") or {}
        truth = set(_gate_file_deps(s, reg, Path("."))) - {"book"}
        if uf.get("submission"):
            truth.add(uf["submission"])
        undeclared = sorted(truth - hard)
        if undeclared:
            raise wb_errors.WorkbenchError(
                "CONFIG", f"提交 {s['id']} 依赖契约不一致：{undeclared} 被质量门/单元派生"
                          f"真实消费，但 upstream_deps 未声明为 hard——补声明或修门")
        for d in declared:
            if d.get("kind") not in ("hard", "soft", "enhance"):
                raise wb_errors.WorkbenchError(
                    "CONFIG", f"提交 {s['id']} 的 upstream_deps kind 非法：{d.get('kind')}"
                              f"（只允许 hard/soft/enhance）")


def read_rules_text(decl: dict, rule: str) -> str:
    """规则原文解析：`skill:前缀` → skill references 原文；声明 rules_dir → 本仓规则文档；
    缺省 → skill references（既有行为不变）。"""
    if rule.startswith("skill:"):
        # skill:<skill_name>/<filename> 路由到对应 skill 的 references
        parts = rule.split("skill:", 1)[1].split("/", 1)
        if len(parts) == 2 and parts[0] in shuohao.SKILL_SCRIPTS:
            return (shuohao.SKILLS_ROOT / parts[0] / "references" / parts[1]).read_text(encoding="utf-8")
        return shuohao.read_pass(decl["skill"], rule.split("skill:", 1)[1])
    rules_dir = decl.get("rules_dir")
    if rules_dir:
        return (BACKEND / rules_dir / rule).read_text(encoding="utf-8")
    return shuohao.read_pass(decl["skill"], rule)


def h3prompt_program_gate(doc: dict, *, root, docs: dict, strict: bool = True) -> list[str]:
    """程序门转发（registry gates 的 {"program": "h3_prompt"} 形态）。"""
    from pipeline import h3prompt
    return h3prompt.program_gate(doc, root=root, docs=docs, strict=strict)


def get_submission(reg: dict, sub_id: str) -> dict:
    for s in reg["submissions"]:
        if s["id"] == sub_id:
            return s
    known = "、".join(s["id"] for s in reg["submissions"])
    raise wb_errors.WorkbenchError("CONFIG", f"未知提交 {sub_id}（可选：{known}）")


# ---------------------------------------------------------------- 项目路径 / 记录

def _root(pid: str) -> Path:
    return novel.PROJECTS_DIR / pid


def _load_json(p: Path):
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as e:
        log.warning("读取 %s 失败：%s", p, e)
        return None


def _record_path(root: Path, unit_id: str) -> Path:
    return root / RECORDS_DIR / f"{_UNSAFE.sub('_', unit_id)}.json"


def read_record(root: Path, unit_id: str) -> dict:
    """读提交记录（缺/坏 → {}）。"""
    rec = _load_json(_record_path(root, unit_id))
    return rec if isinstance(rec, dict) else {}


def _write_record(root: Path, rec: dict) -> None:
    d = root / RECORDS_DIR
    d.mkdir(parents=True, exist_ok=True)
    rec = {**rec, "updated_at": time.strftime("%Y-%m-%d %H:%M:%S")}
    p = _record_path(root, rec["unit_id"])
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(rec, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(p)


def _all_unit_ids(decl: dict, units: list[dict]) -> list[str]:
    if decl["unit"] == "whole":
        return [decl["id"]]
    return [f"{decl['id']}--{_UNSAFE.sub('_', str(u.get('_key')))}" for u in units]


def _mark_records(root: Path, decl: dict, units: list[dict], *, status: str,
                  gate_issues: list[str] | None = None, artifact_file: str | None = None,
                  last_error: str | None = None, extra: dict | None = None) -> None:
    for uid in _all_unit_ids(decl, units):
        rec = read_record(root, uid)
        if not rec:
            continue
        rec["status"] = status
        if gate_issues is not None:
            rec["gate_issues"] = gate_issues
        if artifact_file is not None:
            rec["artifact_file"] = artifact_file
        if last_error is not None:
            rec["last_error"] = last_error
        if extra:
            rec.update(extra)
        _write_record(root, rec)


# ---------------------------------------------------------------- 单元派生（声明驱动）

def _flatten(doc: dict, paths: list[str]) -> list[dict]:
    out = []
    for path in paths:
        cur: object = doc
        for part in str(path).split("."):
            cur = cur.get(part) if isinstance(cur, dict) else None
        if isinstance(cur, list):
            out.extend(x for x in cur if isinstance(x, dict))
    return out


def _compact_art_scene(sc: dict | None) -> dict:
    if not isinstance(sc, dict):
        return {}
    return {"id": sc.get("id"), "name": sc.get("name", ""),
            "anchors": [{"name": a.get("name"), "desc": a.get("desc")}
                        for a in (sc.get("anchors") or []) if isinstance(a, dict)][:5],
            "lighting": [{"state": l.get("state"), "prompt": l.get("prompt")}
                         for l in (sc.get("lighting") or []) if isinstance(l, dict)]}


def _derive_episode_scenes(outline: dict, art: dict | None) -> list[dict]:
    """剧本单元：大纲分集 × 该集 sceneIds（确定性派生，不让 LLM 现场发明场次）。

    每单元带所属集上下文（batch_context=episode 注入）+ 该场美术登记（光照白名单）
    + 可选角色/登记道具白名单 + 单场目标秒数（集目标 ÷ 场次数）。
    """
    scene_name = {s.get("id"): s.get("name", "") for s in outline.get("scenes", []) if isinstance(s, dict)}
    char_name = {c.get("id"): c.get("name", "") for c in outline.get("characters", []) if isinstance(c, dict)}
    props_src = (art or outline) or {}
    props_all = [{"id": p.get("id"), "name": p.get("name", "")}
                 for p in props_src.get("props", []) if isinstance(p, dict)]
    art_scenes = {s.get("id"): s for s in (art or {}).get("scenes", []) if isinstance(s, dict)}
    params = outline.get("params") or {}
    target = int(params.get("minutesPerEpisode", 2) * 60)
    beats_by_ep: dict = {}
    for b in outline.get("beats", []):
        if isinstance(b, dict):
            beats_by_ep.setdefault(b.get("episode"), []).append(
                {"type": b.get("type"), "setup": b.get("setup", ""), "payoff": b.get("payoff", "")})
    units = []
    eps = sorted((e for e in outline.get("episodes", []) if isinstance(e, dict)),
                 key=lambda e: e.get("ep") or 0)
    for e in eps:
        ep = e.get("ep")
        scene_ids = [s for s in (e.get("sceneIds") or []) if s in scene_name] or \
                    [s.get("id") for s in outline.get("scenes", []) if isinstance(s, dict)][:1]
        n = max(1, len(scene_ids))
        ep_target = int(e.get("targetSeconds") or target)
        ep_chars = [{"id": cid, "name": char_name.get(cid, cid)}
                    for cid in (e.get("characterIds") or []) if cid in char_name] or \
                   [{"id": cid, "name": char_name.get(cid, cid)} for cid in char_name]
        seen: dict = {}
        for sid in scene_ids:
            seen[sid] = seen.get(sid, 0) + 1
            units.append({
                "ep": ep, "sceneId": sid, "sceneName": scene_name.get(sid, ""),
                "sceneTargetSeconds": round(ep_target / n),
                "可选角色": ep_chars, "登记道具": props_all,
                "sceneArt": _compact_art_scene(art_scenes.get(sid)),
                "_episode": {"ep": ep, "targetSeconds": ep_target,
                             "hook": e.get("hook", ""), "cliff": e.get("suspense", ""),
                             "synopsis": e.get("synopsis", ""), "crowdPlan": e.get("crowdPlan", ""),
                             "characterIds": e.get("characterIds") or [],
                             "beats": beats_by_ep.get(ep, [])},
                "_key": f"E{int(ep or 0):02d}-{sid}" + (f"#{seen[sid]}" if seen[sid] > 1 else ""),
            })
    return units


def _script_scene_of(script: dict, ep, scene_index) -> dict:
    for e in script.get("episodes", []):
        if e.get("ep") == ep:
            scenes = e.get("scenes") or []
            return scenes[scene_index - 1] if 1 <= scene_index <= len(scenes) else {}
    return {}


def _derive_storyboard_seed(root: Path, script: dict, outline: dict | None) -> list[dict]:
    """分镜单元：剧本每场一个填充单元（段不跨场次；节拍秒数由 skill seed 脚本算，Python 不复算）。"""
    eps = [int(e.get("ep")) for e in script.get("episodes", []) if e.get("ep") is not None]
    if not eps:
        return []
    seed = json.loads(shuohao.node_call("storyboard", "seed", root / "script.json",
                                        "--eps", f"{min(eps)}-{max(eps)}"))
    outline_eps = {e.get("ep"): e for e in (outline or {}).get("episodes", []) if isinstance(e, dict)}
    units = []
    for ep_seed in seed.get("episodes", []):
        ep = ep_seed.get("ep")
        for sc in ep_seed.get("seedScenes", []):
            if not isinstance(sc, dict):
                continue
            idx = int(sc.get("sceneIndex") or 0)
            units.append({**sc, "ep": ep,
                          "scriptScene": _script_scene_of(script, ep, idx),
                          "outlineEpisode": outline_eps.get(ep, {}),
                          "_key": f"E{int(ep or 0):02d}-S{idx:02d}"})
    return units


def _load_context_docs(reg: dict, root: Path) -> dict:
    """读全部已存在的提交产物（prompt 注入只用 context_from 声明的；派生/组装按需取）。"""
    docs = {}
    for s in reg["submissions"]:
        doc = _load_json(root / s["output_file"])
        if doc is not None:
            docs[s["id"]] = doc
    return docs


# --------------------------------------------------------------- 输入指纹（Authority-aware 缓存失效）
# Round 3 验收发现（runs/20261127_155930）：project.json episodes 1→2 后旧大纲仍命中断点缓存
# ——输入变化而缓存不失效。修复：每次运行计算输入指纹落侧车文件，命中前先比对；
# 权威值/上游产物/预算阈值/模型任一变化 → 旧单元缓存与产物跳过全部按失效处理。
# 注意与「断点恢复能力」区分：无参数变化时指纹稳定，断点续跑照常命中（Round 3 已验证的
# 恢复机制不受影响）。temperature 等纯风格参数不进指纹（改参数重跑不构成数据失效）。

def _submission_fp_path(root: Path, sub_id: str) -> Path:
    return root / UNIT_DIR / _UNSAFE.sub("_", sub_id) / "_inputs_fp.json"


def _unit_fp_path(root: Path, sub_id: str, unit_key: str) -> Path:
    return root / UNIT_DIR / _UNSAFE.sub("_", sub_id) / f"{_UNSAFE.sub('_', unit_key)}.fp"


def _submission_input_fp(decl: dict, docs: dict, authority: dict | None,
                         novel_max_chars: int, run_provider: dict) -> str:
    """断点缓存的输入指纹：authority + 上游产物 + 小说截断阈值 + 模型。

    docs 取全部已存在产物但**排除本提交自身**（否则首次落盘后指纹必然漂移，
    断点能力被自我污染）；上游任何一个再生成都会让下游缓存失效——同时覆盖
    验收基线风险 4「断点恢复必须保护上游版本」的下游失效方向。
    """
    payload = {
        "authority": dict(authority or {}),
        "novel_max_chars": int(novel_max_chars or 0),
        "model": (run_provider or {}).get("model"),
        "reasoning": {                               # 推理策略进指纹（Rev.1.0 §8.3）
            "op": _submission_operation(decl["id"]),
            "adapter": ((run_provider or {}).get("reasoning") or {}).get("adapter")
            if isinstance((run_provider or {}).get("reasoning"), dict) else None,
            "legacy_disable": bool((run_provider or {}).get("disable_thinking")),
        },
        "docs": {k: docs[k] for k in sorted(docs) if k != decl["id"]},
    }
    blob = json.dumps(payload, ensure_ascii=False, sort_keys=True, default=str)
    return "sha256:" + hashlib.sha256(blob.encode("utf-8")).hexdigest()


def _derive_h3_shots(root: Path, board: dict, script: dict | None, style: str) -> list[dict]:
    """H3 提示词单元：分镜每段（segment=镜）一个单元——结构 + 参考声明 + Subject 槽位映射 +
    台词三元组（含 delivery 表演提示）+ voiceLines 声线一致性行 + sizePhrase（cut.size 复活）+
    续接承接上下文（prevSegment）+ 项目现存参考集。storyboard 只出结构，正式提示词按需生成。"""
    from pipeline import storyboard_fix as sbf
    from pipeline import h3prompt
    from pipeline import h3plan as _h3plan
    refs = h3prompt.shot_ref_set(root)
    cast_doc = _load_json(root / "cast.json") or {}
    cast_by_name = {c.get("name"): c for c in cast_doc.get("characters", []) if isinstance(c, dict)}
    op = _load_json(root / "outline.json")
    name_by_id = ({c.get("id"): c.get("name") for c in op.get("characters", []) if c.get("id")}
                  if op else {})
    units: list[dict] = []
    prev: dict | None = None
    for ep in board.get("episodes", []):
        try:
            ep_no = int(ep.get("ep"))
        except (TypeError, ValueError):
            continue
        beats_by_scene = sbf._script_beats(script or {}, ep_no)
        for i_seg, seg in enumerate(ep.get("segments", []), 1):   # 序号口径与 _rebuild_h3_prompts 一致
            if not isinstance(seg, dict) or not seg.get("cuts"):
                continue
            cuts = seg["cuts"]
            sid = str(seg.get("id") or f"E{ep_no:02d}-{len(units) + 1:02d}")
            scene_beats = beats_by_scene.get(int(seg.get("sceneIndex") or 0), [])
            dialogues: list[tuple[str, str, str]] = []
            for c in cuts:
                dialogues += sbf._cut_dialogues(c, scene_beats)
            scene_names, char_names, _, _ = _h3plan.seg_ref_plan(root, seg)
            # Rev.3.1：speakers 显示名解析 + voice.prompt 修复 + _speakerIds 双键（含 cast 卡缺失的 unresolved）
            sbf._attach_speakers(seg, cast_by_name, beats_by_scene, name_by_id=name_by_id)
            sp_ids = []
            for sp, _t, _d in dialogues:
                if sp and sp != "VO" and sp not in sp_ids:
                    sp_ids.append(sp)
            slots_doc = _h3plan.seg_subject_slots(root, seg, speakers=sp_ids, name_by_id=name_by_id)
            # 参考归类同源（与程序拼装/门一致）：attribute_transfer 追加槽位；
            # extraction_only 不注入，note 作文字约束进任务（LLM 只写进 detailed_description）
            from pipeline import ref_roles as _rr
            slots_doc = _rr.attach_style_slots(slots_doc, root)
            style_names = _rr.style_names_of(slots_doc)
            extract_notes = _rr.extract_notes(root)
            voice_lines = [f"{s['name']}: {s['voicePrompt']}"
                           for s in (seg.get("_speakers") or []) if (s.get("voicePrompt") or "").strip()]
            unit = {
                "shotId": sid, "ep": ep_no,
                "sceneIndex": int(seg.get("sceneIndex") or 0),
                "seconds": round(sum(float(c.get("seconds") or 0) for c in cuts), 2),
                "cutStarts": sbf.cut_starts(cuts),
                "cuts": [dict({k: v for k, v in c.items() if not str(k).startswith("_")},
                              **{"sizePhrase": sbf.SHOT_SIZE_EN.get(str(c.get("size") or "").strip(), "")})
                         for c in cuts],
                "blocking": str(seg.get("blocking") or ""),
                "soundscape": str(seg.get("soundscape") or ""),
                "music": str(seg.get("music") or ""),
                # Rev.3.1：参考声明行 + Subject 槽位（roster ∪ 说话人；Picture=现存文件注入位次）
                "referenceLine": sbf.h3_reference_line(scene_names, char_names, style_names,
                                                       grid_name=sbf.grid_ref_name(root, seg)),
                "subjects": slots_doc["slots"],
                # 参考归类（通用）：构图/动作截图只抽文字约束——禁止为其建 Subject/Picture
                "referenceNotes": [
                    ("Composition/action reference constraints (extraction-only — do NOT create "
                     "a Subject or Picture for these; translate into direct text constraints in "
                     "detailed_description; identity/wardrobe/environment come only from the "
                     "uploaded character and scene references): " + n) for n in extract_notes],
                "referenceNotesText": "\n".join(extract_notes),
                "dialogue": [[sp, t, d] for sp, t, d in dialogues],
                "speakerIds": seg.get("_speakerIds") or {},
                "voiceLines": voice_lines,
                "continuation": i_seg > 1,      # 第 2..N 段 = 续接段（summary 注入官方块）
                "characters": refs.get("characters", []),
                "scenes": refs.get("scenes", []),
                "style": style,
                "prevSegment": ({"shotId": prev["shotId"], "endingShot": prev["_endingShot"],
                                 "soundscape": prev["soundscape"]} if prev else None),
            }
            unit["_endingShot"] = str((cuts[-1] or {}).get("shot") or "")
            unit["_key"] = sid
            units.append(unit)
            prev = unit
    return units


def _derive_units(decl: dict, reg: dict, root: Path, docs: dict, *, light: bool = False,
                  params: dict | None = None) -> list[dict]:
    """按声明派生单元列表（whole → 单单元）。light=True 供树查询用，不做 node 调用。"""
    uf = decl.get("units_from")
    if not uf:
        return [{"_key": "whole"}]
    src = uf.get("submission")
    doc = docs.get(src)
    if doc is None:
        raise wb_errors.WorkbenchError(
            "FILE", f"上游产物不存在：先跑 {src} 提交（{decl['id']} 的 units_from 依赖它）")
    if uf.get("paths"):
        units = _flatten(doc, uf["paths"])
        key_field = uf.get("key") or "id"
        for i, u in enumerate(units, 1):
            u.setdefault("_key", str(u.get(key_field) or u.get("name") or f"u{i:02d}"))
        return units
    derive = uf.get("derive")
    if derive == "episode_scenes":
        return _derive_episode_scenes(doc, docs.get("art"))
    if derive == "storyboard_seed":
        if light:   # 树查询不调 node：按剧本场次直接数（与 seed 的场次口径一致）
            return [{"_key": f"E{int(e.get('ep')):02d}-S{i:02d}"}
                    for e in doc.get("episodes", []) if isinstance(e, dict)
                    for i in range(1, len(e.get("scenes") or []) + 1)]
        return _derive_storyboard_seed(root, doc, docs.get("outline"))
    if derive == "h3_shot":
        from pipeline import h3prompt
        style = h3prompt.resolve_style(root, params)
        return _derive_h3_shots(root, doc, docs.get("script_scenes"), style)
    raise wb_errors.WorkbenchError("CONFIG", f"未知 units_from.derive：{derive}")


# ---------------------------------------------------------------- 四件套拼装

def _book_text(root: Path, max_chars: int) -> str:
    text = (root / "book.txt").read_text(encoding="utf-8")
    if max_chars and len(text) > max_chars:
        head, tail = int(max_chars * 0.6), max_chars - int(max_chars * 0.6)
        log.warning("book.txt %d 字符超 novel_max_chars=%d，头尾截断", len(text), max_chars)
        text = text[:head] + "\n\n【……中略……】\n\n" + text[-tail:]
    return text


def _strip_private(unit: dict) -> dict:
    return {k: v for k, v in unit.items() if not str(k).startswith("_")}


def _batch_context(decl: dict, unit: dict, siblings: list[dict]) -> dict:
    """内聚约束由声明决定：episode=所属集上下文；其余值=兄弟单元数据注入。"""
    out: dict = {}
    for key in decl.get("batch_context") or []:
        if key == "episode":
            if unit.get("_episode"):
                out["所属集"] = unit["_episode"]
        elif siblings:
            out["兄弟单元"] = siblings
    return out


# storyboard 注入前的产物剥离键：这些是拼装/运行期字段（产物，不是原料），
# 进上下文纯属噪音——曾把 h3_prompt 的 user prompt 撑到 612k 字（209k tokens）爆掉 131k 窗口。
_STORYBOARD_PRODUCT_KEYS = ("h3Prompt", "_continuation", "_speakers", "_desc", "_edited", "_view")


def _strip_storyboard_products(doc: dict) -> dict:
    """深拷贝 storyboard doc 并剥离段级/切级拼装产物字段（对非 dict 输入原样返回）。"""
    if not isinstance(doc, dict):
        return doc
    import copy as _copy
    doc = _copy.deepcopy(doc)
    for ep in doc.get("episodes", []):
        for seg in ep.get("segments", []):
            if not isinstance(seg, dict):
                continue
            for k in _STORYBOARD_PRODUCT_KEYS:
                seg.pop(k, None)
            for cut in seg.get("cuts", []):
                if isinstance(cut, dict):
                    for k in _STORYBOARD_PRODUCT_KEYS:
                        cut.pop(k, None)
    return doc


def _slice_rows_to_units(doc: dict, run_keys: set) -> dict:
    """per-shot 修复轮裁剪：候选 JSON 只保留本次运行单元的行。

    修复轮把「整篇候选」喂回 LLM——_merge_existing 会把其他镜的已落盘行
    （程序拼装 ~6k 字/镜 × 50 镜 ≈ 300KB）全部带上，修复提示词曾爆到 176k tokens。
    违规只可能来自本次运行的单元，其他行是纯噪音（2026-11-28 E01-01 实测）。"""
    if not isinstance(doc, dict) or not isinstance(doc.get("shots"), list):
        return doc
    out = dict(doc)
    out["shots"] = [r for r in doc["shots"]
                    if isinstance(r, dict) and str(r.get("shotId")) in run_keys]
    return out


def _slice_storyboard_for_shot(doc: dict, shot_key: str) -> dict | None:
    """per-shot 上下文裁剪：只留目标段（剥离产物字段）+ 所属集号。

    转写一个镜只需要该段原料（cuts/摄影/秒数）——整本分镜注入曾致
    INPUT_LIMIT（60 倍冗余）。找不到目标段返回 None（调用方回退剥产物全文）。"""
    for ep in doc.get("episodes", []):
        segs = [s for s in ep.get("segments", []) if str(s.get("id")) == str(shot_key)]
        if segs:
            return {"episodes": [{"ep": ep.get("ep"), "segments": segs}]}
    return None


def _context_json(decl: dict, root: Path, docs: dict, novel_max_chars: int,
                  authority: dict | None = None, unit: dict | None = None) -> str:
    """事实来源块（全本小说 + 运行参数 + 上游产物）：填充与修复轮共用同一份原始上下文。

    authority：出生设定权威值（decl.inputs 默认 + UI 运行参数同键覆盖）——
    有权威值时运行参数块展示合并后的权威值（修复轮同样看得到，不得与之矛盾）。
    unit：per-shot 提交（decl.context_slice == "shot"）时按镜裁剪 storyboard 上下文
    ——只注入目标段（剥离拼装产物），60 倍减量修复 INPUT_LIMIT（2026-11-28）。
    """
    data: dict = {"全本小说": _book_text(root, novel_max_chars)}
    if authority:
        data["运行参数"] = {"params": authority}
    elif decl.get("inputs"):
        data["运行参数"] = decl["inputs"]
    shot_key = str((unit or {}).get("_key") or "")
    slice_on = decl.get("context_slice") == "shot" and shot_key
    injected = {}
    for sid in (decl.get("context_from") or []):
        d = docs.get(sid)
        if d is None:
            continue
        if sid == "storyboard" and isinstance(d, dict):
            if slice_on:
                sliced = _slice_storyboard_for_shot(d, shot_key)
                d = _strip_storyboard_products(sliced) if sliced else _strip_storyboard_products(d)
            else:
                d = _strip_storyboard_products(d)
        injected[sid] = d
    if injected:
        data["上游数据"] = injected
    return json.dumps(data, ensure_ascii=False)


_NCE_NOVEL_CACHE: dict[str, object] = {}   # 项目根 → IndexedNovel（本次进程内复用）
_NCE_LAST_MANIFEST: dict[tuple, dict] = {}  # (sub_id, unit_key) → 最近一次 Context Manifest（留痕）


def _context_json_with_policy(decl: dict, root: Path, docs: dict, unit: dict,
                              novel_max_chars: int, authority: dict | None,
                              ctx_tokens: int) -> str:
    """P4 收口点：decl.context_policy 声明 NCE 时走 Context Builder，否则旧行为。

    - 旧调用方（未声明 context_policy）形状与行为**逐字节不变**；
    - retrieve 模式：检索片段代替全本；装不进预算 → INSUFFICIENT_CONTEXT
      （不硬塞，IMPL_PLAN P4 验收）——用确定的错误码暴露，不静默截碎。
    """
    from novel_context.context.policies import ContextPolicy
    policy = ContextPolicy.from_dict(decl.get("context_policy"))
    if policy is None:
        return _context_json(decl, root, docs, novel_max_chars, authority=authority, unit=unit)
    try:
        from novel_context.service import index_novel
    except Exception as e:      # noqa: BLE001 —— NCE 依赖异常要暴露，不许静默回退
        raise wb_errors.WorkbenchError("CONFIG", f"Context Builder 初始化失败：{e}") from e
    key = str(root)
    novel = _NCE_NOVEL_CACHE.get(key)
    if novel is None:
        novel = index_novel(root / "book.txt", novel_id=root.name)
        _NCE_NOVEL_CACHE[key] = novel
    from novel_context.context.builder import build_context
    budget = policy.budget_tokens and int(policy.budget_tokens * 0.54) or novel_max_chars
    # 检索 query：场次名 + 所属集梗概/钩子 + 角色名（确定性来自单元数据，不让 LLM 发明）
    _ep = unit.get("_episode") or {}
    _query = "，".join(x for x in (
        str(unit.get("sceneName") or ""), str(_ep.get("synopsis") or ""),
        str(_ep.get("hook") or ""),
        " ".join(c.get("name", "") for c in unit.get("可选角色") or []),
        str(unit.get("_brief") or unit.get("_key") or ""),
    ) if x)
    package = build_context(
        {"stage": decl.get("id"), "unit_key": str(unit.get("_key") or ""),
         "query": _query,
         "context_from": decl.get("context_from") or []},
        novel=novel, upstream=docs or {}, policy=policy,
        budget_chars=budget, authority=authority)
    if package.insufficient:
        raise wb_errors.WorkbenchError(
            "INSUFFICIENT_CONTEXT",
            f"单元 {unit.get('_key')} 的相关原文装不进预算 {budget} 字"
            f"（manifest: {json.dumps(package.manifest, ensure_ascii=False)[:300]}）")
    # Round 3 留痕：manifest 挂到单元记录（_run_unit 组装 prompt 后取走塞 rec）
    _NCE_LAST_MANIFEST[(decl.get("id"), str(unit.get("_key") or ""))] = package.manifest
    return package.to_json()


def _build_prompt(decl: dict, reg: dict, root: Path, docs: dict, unit: dict,
                  siblings: list[dict], novel_max_chars: int, *,
                  rules_enabled: bool = True, authority: dict | None = None,
                  rules_block: str | None = None, ctx_tokens: int = 0,
                  plan_doc: dict | None = None) -> str:
    """四件套：规则原文 + JSON 契约(+schema 原文) + 全本小说/上游数据/单元数据 + 风格块。

    rules_enabled=False：params.system_prompt 覆盖运行——规则原文让位给用户指令
    （只改本次运行），JSON 契约与事实来源仍保留（否则解析不了输出）。
    authority：出生设定权威值——声明 deterministic_gate.authority_inputs 的提交
    在 prompt 里明示「输出 params 同名键必须原样等于权威值，不得改写」。
    plan_doc：两阶段 Phase 1 的导演分析产物（已过 validate_plan）——作为独立块
    注入（None=旧行为，块顺序与其余内容逐字节不变）。
    """
    blocks = []
    if rules_enabled:
        # rules_block：Rule Planning 组装好的规则块（固定 + 选中全文 + 档位切片）；
        # None = 既有行为（decl.rules 全量），其他阶段与既有测试不受影响。
        rules = rules_block if rules_block is not None else \
            "\n\n---\n\n".join(read_rules_text(decl, r) for r in decl["rules"])
        blocks.append(f"【规则（必须逐条遵守，来自 skill 原文）】\n{rules}")
    schema = decl["schema"]
    # 契约秒数模板化（2026-11-29）：单段上限自由值后，契约里的硬编码 ≤15 跟随 project.json
    contract_txt = schema["contract"]
    try:
        _cfg = _load_json(root / "project.json") or {}
        _max_s = int(_cfg.get("maxShotSeconds") or 15)
        contract_txt = re.sub(r"Σseconds≤\d+", f"Σseconds≤{_max_s}", contract_txt)
    except Exception:  # noqa: BLE001 —— 配置缺失沿用契约原值
        pass
    blocks.append(f"【输出 JSON 契约】\n{contract_txt}")
    doc_path = shuohao.SKILLS_ROOT / schema["doc"]
    if doc_path.is_file():
        blocks.append(f"【契约 schema 原文（字段语义以它为准）】\n{doc_path.read_text(encoding='utf-8')}")
    if plan_doc is not None:
        blocks.append(
            "【导演分析（Phase 1 已验证产物，本阶段直接落实，不重新分析）】\n"
            "镜头切分、节拍归属、秒数分配、景别策略以本分析为准；正式产物需符合"
            "上方 JSON 契约与本分析一致的结构化分镜，不得发明分析之外的节拍或台词归属。\n"
            + json.dumps(plan_doc, ensure_ascii=False))
    if authority and (decl.get("deterministic_gate") or {}).get("authority_inputs"):
        fixed = "\n".join(f"params.{k} 固定为 {v}——输出 JSON 里 params.{k} 必须原样等于 {v}，不得改写、不得增删"
                          for k, v in authority.items())
        blocks.append(f"【出生设定权威（程序对账，改写必被确定性门拦下）】\n"
                      f"以下参数来自本次提交的出生设定输入，是唯一权威（以本块为准，上游数据里同名键若与此矛盾也以本块为准）：\n{fixed}")
    # 项目制作约束块（2026-11-29 定案）：画幅/单段上限/画风锚 全阶段传入 LLM——
    # 后续分析（构图/运镜/切段/画面语言一致性）都基于这三项出生约束。
    try:
        _cfgc = _load_json(root / "project.json") or {}
    except Exception:  # noqa: BLE001
        _cfgc = {}
    _cons = []
    _ar = str(_cfgc.get("aspect") or "").strip()
    if _ar:
        _cons.append(f"画幅比例 {_ar}（{'竖屏' if _ar == '9:16' else '横屏'}）——关键帧构图、"
                     f"镜头取景、运镜方向分析一律以此为画框基准")
    _ms = _cfgc.get("maxShotSeconds")
    if _ms:
        _cons.append(f"单段视频生成上限 {_ms} 秒——分镜切段、每段 Σseconds、跨段连续性判断"
                     f"全部以此为硬边界")
    _sa = str((_cfgc.get("style") or {}).get("anchor") or "").strip()
    if _sa:
        _cons.append(f"项目统一画风锁（全链视觉基调，保持画面语言一致；输出文本仍禁画风句——"
                     f"画风由程序统一注入成片提示词）：{_sa}")
    if _cons:
        blocks.append("【项目制作约束（出生设定，全链生效）】\n" + "\n".join(f"- {c}" for c in _cons))
    blocks.append("【上游数据（唯一事实来源，缺什么按规则标注缺失，禁止编造）】\n"
                  + _context_json_with_policy(decl, root, docs, unit, novel_max_chars,
                                              authority, ctx_tokens))
    if decl["unit"] != "whole":
        blocks.append("【本单元】只生成本单元的产物：\n"
                      + json.dumps(_strip_private(unit), ensure_ascii=False))
    style_block = (decl.get("style_instructions") or {}).get(str(unit.get("style") or ""))
    if style_block:
        blocks.append("【提示词风格（按摄影机档案选择；风格冲突时以本块为准）】\n" + style_block)
    batch = _batch_context(decl, unit, siblings)
    if "所属集" in batch:
        blocks.append("【所属集】本单元的内聚上下文：\n" + json.dumps(batch["所属集"], ensure_ascii=False))
    if "兄弟单元" in batch:
        blocks.append("【兄弟单元】内聚约束由声明决定——同批要能区分开，别套同一个模板：\n"
                      + json.dumps(batch["兄弟单元"], ensure_ascii=False))
    blocks.append("只输出一个 JSON 对象。")
    return "\n\n".join(blocks)


# ---------------------------------------------------------------- 参数

def _effective_params(reg: dict, decl: dict, provider: dict, params: dict | None,
                      root: Path | None = None) -> dict:
    """声明=默认值，UI 微调=运行时覆盖；返回本次运行实际生效值（落 params_used）。"""
    eff = {k: v for k, v in (reg.get("defaults") or {}).items() if k != "novel_note"}
    eff.update(decl.get("params") or {})
    eff.update(params or {})
    eff.setdefault("max_tokens", provider.get("max_tokens"))
    # 输出预算：档案 max_tokens 是唯一权威（2026-11-26 用户定调）。
    # 移除提交级写死值覆盖与 25% 静默收敛——档案填多少就传多少给服务端。
    # 档案「上下文」与服务方实际窗口不一致、或输出预算不够时，
    # 由 LLM 客户端明确报错（列档案配置 vs 服务端窗口），让用户自己调，绝不偷偷改值。
    # 视觉档位从 project.json 读取（3dcg/三渲二/真人）
    proj_cfg_path = root / "project.json" if root is not None else None
    if proj_cfg_path and proj_cfg_path.is_file():
        try:
            proj_cfg = json.loads(proj_cfg_path.read_text(encoding="utf-8"))
            eff.setdefault("visual_tier", proj_cfg.get("visual_tier", "3dcg"))
        except Exception:
            eff.setdefault("visual_tier", "3dcg")
    eff["temperature"] = eff.get("temperature", provider.get("temperature"))
    eff["model"] = provider.get("model")
    eff["provider"] = provider.get("id")
    return eff


@contextmanager
def _llm_ctx(effective: dict):
    """声明级 LLM 运行环境（storyboard 关思考防超时——沿用 storyboard_fix 的阶段作用域开关）。"""
    if effective.get("thinking_disabled"):
        from pipeline import storyboard_fix as sbf
        with sbf.thinking_disabled():
            yield
    else:
        yield


# ---------------------------------------------------------------- 质量门（声明式）

def _gate_file_deps(decl: dict, reg: dict, root: Path) -> dict[str, Path]:
    """gates args 里 {file} 以外的占位 → 项目内路径（占位名 = book 或上游提交 id）。"""
    deps: dict[str, Path] = {}
    for g in decl.get("gates") or []:
        for a in g.get("args") or []:
            m = _GATE_PH.match(str(a))
            if not m or m.group(1) == "file":
                continue
            name = m.group(1)
            deps[name] = root / "book.txt" if name == "book" else \
                root / get_submission(reg, name)["output_file"]
    return deps


def _check_gate_prereqs(decl: dict, reg: dict, root: Path) -> None:
    missing = {k: p for k, p in _gate_file_deps(decl, reg, root).items() if not p.is_file()}
    if missing:
        detail = "、".join(f"{k}({p.name})" for k, p in missing.items())
        raise wb_errors.WorkbenchError(
            "FILE", f"提交 {decl['id']} 的质量门缺上游产物：{detail}"
                    "——先跑对应提交（断点续跑，已过部分不重算）")


def _check_upstream_deps(decl: dict, reg: dict, root: Path, pid: str, provider: dict,
                         _chain: frozenset = frozenset()) -> bool:
    """依赖契约执行（P2）：按 upstream_deps 声明分级处理缺失。

    hard：缺失 → 自动补齐（递归跑上游提交，各自走断点语义——已有产物且输入指纹
          一致即跳过）→ 补齐后复查仍缺则明确阻断（如实报，不静默继续）。
          上游运行失败时其真实错误原样上抛（错误已落上游提交记录，不吞不掩盖）。
    soft：缺失 → 降级继续，明确记日志（不阻断）。
    enhance：缺失 → 仅记日志（不告警级别）。
    实际依赖、缺失项、自动补齐过程全部落日志。
    返回是否发生过补齐（调用方需重载 docs / 重算输入指纹）。
    """
    sub_id = decl["id"]
    missing: dict[str, list[str]] = {"hard": [], "soft": [], "enhance": []}
    for d in _declared_deps(decl):
        path = root / get_submission(reg, d.get("id"))["output_file"]
        if not path.is_file():
            missing.setdefault(d.get("kind") or "hard", []).append(d.get("id"))
    if missing["soft"]:
        jobs.logline(f"[{sub_id}] 软依赖缺失（降级继续）：{'、'.join(missing['soft'])}")
        jobs.note(f"{sub_id} 软依赖缺失：{'、'.join(missing['soft'])}（降级）")
    if missing["enhance"]:
        jobs.logline(f"[{sub_id}] 上下文增强依赖缺失（不影响启动）：{'、'.join(missing['enhance'])}")
    if not missing["hard"]:
        return False
    for dep in missing["hard"]:                       # registry 顺序无环；_chain 兜底防环
        if dep in _chain:
            raise wb_errors.WorkbenchError(
                "CONFIG", f"上游依赖成环：{' → '.join([*_chain, dep, sub_id])}")
        jobs.logline(f"[{sub_id}] 硬依赖缺失：{dep} → 自动补齐（跑上游提交，断点续跑语义接管）")
        jobs.note(f"自动补齐上游提交：{dep}")
        run_submission(pid, dep, provider, _chain=_chain | {sub_id})
    still = [d.get("id") for d in _declared_deps(decl)
             if d.get("kind") == "hard"
             and not (root / get_submission(reg, d.get("id"))["output_file"]).is_file()]
    if still:
        raise wb_errors.WorkbenchError(
            "FILE", f"提交 {sub_id} 的硬依赖自动补齐后仍缺失：{'、'.join(still)}"
                    "——检查上游提交的失败原因（错误已落对应提交记录）")
    return True


def _resolve_gate_args(gate: dict, root: Path, candidate: Path, reg: dict) -> list[str]:
    out = []
    for a in gate.get("args") or []:
        s = str(a)
        if s == "{file}":
            out.append(str(candidate))
        elif _GATE_PH.match(s):
            name = _GATE_PH.match(s).group(1)
            out.append(str(root / "book.txt") if name == "book"
                       else str(root / get_submission(reg, name)["output_file"]))
        else:
            out.append(s)
    return out


def _gate_check(decl: dict, reg: dict, root: Path, candidate: Path, docs: dict | None = None,
                strict: bool = True, authority: dict | None = None) -> tuple[list[str], dict]:
    """跑全部声明门，返回 (违规列表, 确定性违规的场次范围)。

    门三种形态：
    - {"skill", "args"}：skill 原版 validate（.mjs）
    - {"program": "h3_prompt"}：程序门（Python 对账，读候选 JSON + 上游产物）
    - decl.deterministic_gate：确定性对账门（deterministic_gates.py，出生设定权威 + 合并后整集对账），
      违规文本由程序生成；声明 repair_scope 时回传违规场次范围供修复轮回传
    strict=False：params.system_prompt 覆盖运行——规则原文已让位，程序门只查基本形状
    （确定性对账门的权威/闭合类检查仍跑，阈值类检查让位）。
    """
    issues: list[str] = []
    for g in decl.get("gates") or []:
        if g.get("program"):
            issues += h3prompt_program_gate(
                json.loads(Path(candidate).read_text(encoding="utf-8")),
                root=root, docs=docs or {}, strict=strict)
            continue
        jobs.note(f"质量门：{g['skill']} {' '.join(str(a) for a in g.get('args') or [])}")
        issues += shuohao.validate(g["skill"], *_resolve_gate_args(g, root, candidate, reg))
    scope: dict = {}
    dg = decl.get("deterministic_gate") or {}
    if dg.get("program"):
        try:
            cand_doc = json.loads(Path(candidate).read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as e:
            issues.append(f"{det_gates.PREFIX}候选 JSON 不可解析：{e}")
            cand_doc = {}
        # Source Gate（P2）：核验产物引文需要原文——按需注入，其他门不带全本
        gate_docs = dict(docs or {})
        if dg["program"] == "source" and "_book" not in gate_docs:
            gate_docs["_book"] = _book_text(root, 0)
        det = det_gates.run_program_gate(dg["program"], cand_doc, decl=decl,
                                         docs=gate_docs,
                                         authority=authority or {}, strict=strict)
        issues += det["issues"]
        if dg.get("repair_scope"):
            scope = {"scene_scope": det.get("scene_scope") or []}
    return issues, scope


def _gate_issues(decl: dict, reg: dict, root: Path, candidate: Path, docs: dict | None = None,
                 strict: bool = True, authority: dict | None = None) -> list[str]:
    """跑全部声明门，汇总违规（_gate_check 的纯文本视图，落盘复核用）。"""
    return _gate_check(decl, reg, root, candidate, docs=docs, strict=strict,
                       authority=authority)[0]


def _merge_existing(decl: dict, doc: dict, out_path: Path) -> dict:
    """assemble.merge_by：按镜按钮的增量落盘——新行覆盖旧行（同 key），其余旧行保留。"""
    mb = (decl.get("assemble") or {}).get("merge_by")
    if not mb or not out_path.is_file():
        return doc
    old = _load_json(out_path)
    if not isinstance(old, dict):
        return doc
    for k, v in old.items():
        if isinstance(v, list) and isinstance(doc.get(k), list):
            seen = {row.get(mb) for row in doc[k] if isinstance(row, dict)}
            doc[k] = [row for row in v
                      if not (isinstance(row, dict) and row.get(mb) in seen)] + doc[k]
        elif k not in doc:
            doc[k] = v
    return doc


# ---------------------------------------------------------------- 组装（声明式）

def _project_aspect(root: Path) -> str:
    cfgp = root / "project.json"
    if cfgp.is_file():
        try:
            return json.loads(cfgp.read_text(encoding="utf-8")).get("aspect", "16:9")
        except (OSError, json.JSONDecodeError):
            pass
    return "16:9"


def _resolve_system(reg: dict, decl: dict, root: Path, params: dict | None) -> tuple[str, bool]:
    """系统提示词三层组装（2026-11-26 P0 修复）：

    1. Global System：全局身份/基本行为/共同约束 = registry 顶层 system_prompt（33 字兜底句），
       可由 project.json 的 system_prompt 项目级替换（项目默认仍生效）。
    2. Submission System：当前提交专属任务方法论 = decl.params.system_prompt（六段任务指令）
       或 decl.system（老声明位兼容）。**追加在 Global 之后**——两者职责不同，不互相覆盖。
    3. Runtime Override：params.system_prompt（本次专家覆盖）——**独占整个 system**，
       并令规则原文一并让位（run_override=True → strict 放宽、修复轮不带规则）。
       这是既有约定，保持原样不动。

    返回 (system, run_override)。第二项只在 Runtime Override 时为 True。
    """
    # 输出语言指令（2026-11-29 定案「只有提示词是英语」）：人读内容字段一律简体中文，
    # 仅机器提示词字段跟随 promptLang（默认 en）。规则文档原文不动，追加指令注入。
    pj = _load_json(root / "project.json") or {}
    lang = str(pj.get("promptLang") or "en").lower()
    lang_directive = {
        "en": ("\n\n【Language Split】Human-readable fields (names, aliases, summaries, one-liners, "
               "descriptions, persona, voice timbre/pitch/pace/accent/emotion/referenceHint, dialogue "
               "and action lines, titles — any text a human will read) must be written in Simplified "
               "Chinese. Only machine-consumed prompt fields (image.prompt, negativePrompt, tags, sheet, "
               "voice.prompt, frame/shot video prompts — the strings fed to image/video/TTS engines) "
               "must be written in English. Never output bilingual pairs or translations; verbatim "
               "quotations from the source novel stay in the original language."),
        "zh": ("\n\n【输出语言】你生成的所有文本内容（人读内容与提示词字段）一律只使用简体中文，"
               "禁止双语对照或翻译重复。原文逐字引用保持原文语言。"),
    }.get(lang)
    if not lang_directive:
        lang_directive = ""

    # ③ Runtime Override：独占 + 规则让位（既有专家覆盖语义，不变）——语言指令仍追加
    p = str((params or {}).get("system_prompt") or "").strip()
    if p:
        return p + lang_directive, True

    # ① Global：项目默认可替换 registry 顶层兜底句
    global_sys = str(reg.get("system_prompt") or "").strip() or \
        "你是这条固化流水线的内容引擎。严格遵守规则文档。只输出 JSON。"
    psys = str(pj.get("system_prompt") or "").strip()
    if psys:
        global_sys = psys

    # ② Submission：提交专属任务指令，追加（不替换 Global）
    submission = str((decl.get("params") or {}).get("system_prompt") or "").strip() or \
        str(decl.get("system") or "").strip()
    if submission:
        return f"{global_sys}{lang_directive}\n\n{submission}", False
    return global_sys + lang_directive, False


def _resolve_base(base: dict, root: Path, pid: str, docs: dict, results: list[dict],
                  params: dict | None = None) -> dict:
    out = {}
    book_stem = (root / "book.txt").stem
    for k, v in (base or {}).items():
        if isinstance(v, str):
            if v == "{book_stem}":
                v = book_stem
            elif v == "{project}":
                v = pid
            elif v == "{aspect}":
                v = _project_aspect(root)
            elif v == "{script_source}":
                v = (docs.get("script_scenes") or {}).get("source") or book_stem
            elif v == "{first_dynasty}":
                v = next((u.get("dynasty") for u in results
                          if isinstance(u, dict) and u.get("dynasty")), "")
            elif v == "{prompt_style}":
                from pipeline import h3prompt
                v = h3prompt.resolve_style(root, params)
            elif v == "{outline_synopses}":
                # 故事摘要自动拼装：outline 每集 synopsis 串接（cast 顶层 summary 的权威来源，
                # per-character 单元不产出 summary——留空会让质量门每轮必报缺 summary）
                o = docs.get("outline") or {}
                v = "；".join(str(e.get("synopsis") or "").strip()
                              for e in o.get("episodes", []) if isinstance(e, dict) and e.get("synopsis"))
        out[k] = v
    return out


def _first_row(result):
    """单元产物 → 行：dict 原样；items 列表取首行（单场契约可能包一层）。"""
    if isinstance(result, dict):
        items = result.get("items")
        if isinstance(items, list) and items and isinstance(items[0], dict):
            return items[0]
        return result
    if isinstance(result, list) and result and isinstance(result[0], dict):
        return result[0]
    return {}


def _assemble(decl: dict, reg: dict, root: Path, pid: str, docs: dict,
              units: list[dict], results: list[dict], params: dict | None = None) -> dict:
    a = decl.get("assemble") or {}
    kind = a.get("kind")
    if kind == "passthrough":            # LLM 产物即整篇（outline）
        doc = _resolve_base(a.get("base"), root, pid, docs, results, params)
        if results and isinstance(results[0], dict):
            doc.update(results[0])
        return doc
    if kind == "collect":                # 单元产物平铺进一个数组（cast）
        doc = _resolve_base(a.get("base"), root, pid, docs, results, params)
        items = []
        for r in results:
            if isinstance(r, list):
                items.extend(x for x in r if isinstance(x, dict))
            elif isinstance(r, dict) and isinstance(r.get("items"), list):
                items.extend(x for x in r["items"] if isinstance(x, dict))
            elif isinstance(r, dict):
                items.append(r)
        # 提交级内容 healing 不在此处——统一走声明式 deterministic_fix（_gate_repair_loop 内）
        doc[a.get("into", "items")] = items
        return doc
    if kind == "collect_by_kind":        # 按单元 kind 分桶（art：scenes/props）
        doc = _resolve_base(a.get("base"), root, pid, docs, results, params)
        for u, r in zip(units, results):
            seed = _strip_private(u)
            rows = r if isinstance(r, list) else [r]
            for row in rows:
                if not isinstance(row, dict):
                    continue
                # seed 权威字段（id/kind/name 以大纲为准），设计字段以产出为准
                merged = {**seed, **{k: v for k, v in row.items() if k not in ("id", a["key"], "name")}}
                merged["id"] = seed.get("id") or row.get("id")
                merged[a["key"]] = seed.get(a["key"]) or row.get(a["key"])
                target = (a.get("into") or {}).get(str(merged.get(a["key"])))
                if target:
                    doc.setdefault(target, []).append(merged)
        return doc
    if kind == "group_episodes":         # 单元按集分组（script_scenes）
        doc = _resolve_base(a.get("base"), root, pid, docs, results, params)
        meta_doc = docs.get(a.get("meta_from") or "") or {}
        eps_meta = {e.get("ep"): e for e in meta_doc.get("episodes", []) if isinstance(e, dict)}
        beats_by_ep: dict = {}
        for b in meta_doc.get("beats", []):
            if isinstance(b, dict):
                beats_by_ep.setdefault(b.get("episode"), []).append(b.get("type"))
        target_default = int((meta_doc.get("params") or {}).get("minutesPerEpisode", 2) * 60)
        groups: dict = {}
        for u, r in zip(units, results):
            groups.setdefault(u.get("ep"), []).append(_first_row(r))
        episodes = []
        for ep in sorted(groups, key=lambda x: (x is None, x)):
            e = eps_meta.get(ep, {})
            episodes.append({"ep": ep,
                             "targetSeconds": int(e.get("targetSeconds") or target_default),
                             "hook": e.get("hook", ""), "cliff": e.get("suspense", ""),
                             "beatsClaimed": beats_by_ep.get(ep, []),
                             "hookBeat": [1, 1],
                             a.get("scene_key", "scenes"): groups[ep]})
        doc[a.get("into", "episodes")] = episodes
        return doc
    if kind == "storyboard":             # 段结构归一 + 程序拼 h3Prompt（结构说了算，不让 LLM 写提示词）
        from pipeline import storyboard_fix as sbf
        doc = _resolve_base(a.get("base"), root, pid, docs, results, params)
        script = docs.get("script_scenes") or {}
        ep_segs: dict = {}
        for u, r in zip(units, results):
            raw = r if isinstance(r, list) else (r or {}).get("segments") or (r or {}).get("items") or []
            ep_segs.setdefault(u.get("ep"), []).extend(x for x in raw if isinstance(x, dict))
        episodes = []
        # G4-1：从 fill 单元重建 seed 场表（units 即 seedScenes 展开——节拍秒数权威源），
        # 传给 _normalize_fill 做逐切秒数权威重算（提交路径此前传 {}，权威化不生效）
        seed_eps: dict[int, list[dict]] = {}
        for u in units:
            if isinstance(u, dict) and u.get("ep") is not None and u.get("sceneIndex") is not None \
                    and isinstance(u.get("beats"), list):
                seed_eps.setdefault(int(u["ep"]), []).append(
                    {"sceneIndex": int(u["sceneIndex"]), "sceneId": u.get("sceneId"),
                     "beats": u["beats"]})
        for ep in sorted(ep_segs, key=lambda x: (x is None, x)):
            seed_ep = {"ep": ep, "seedScenes": seed_eps.get(int(ep) if ep is not None else -1, [])}
            segs = sbf._normalize_fill(int(ep), {"segments": ep_segs[ep]}, seed_ep)
            # 批次①前置修复：段补 sceneId（seed 权威映射）。提交路径此前 sceneId 恒 None——
            # fill 契约无此字段、normalize 不补 → 场景参考声明/图片在提交台恒降级（即使 art.json
            # 有图）。按 sceneIndex 回填后，场景 Picture 断言（批次①验收）与场景参考全链生效。
            sid_by_idx = {int(s["sceneIndex"]): s.get("sceneId")
                          for s in seed_ep["seedScenes"] if s.get("sceneIndex")}
            for seg in segs:
                sid = sid_by_idx.get(int(seg.get("sceneIndex") or 0))
                if sid and not seg.get("sceneId"):
                    seg["sceneId"] = sid
                # 批次①前置修复②：段级 characters = 该段 cuts[].characters 并集（保序去重）。
                # fill 契约的 characters 是切级字段、段级恒缺 → seg_ref_plan 人物参考集恒空
                # （人物恒不进参考声明/张量——与 sceneId 同性质的静默缺口）。
                if not seg.get("characters"):
                    merged = []
                    for c in seg.get("cuts", []):
                        for ch in (c.get("characters") or []):
                            if ch not in merged:
                                merged.append(ch)
                    if merged:
                        seg["characters"] = merged
            beats_by_scene = sbf._script_beats(script, int(ep))
            for seg in segs:
                sbf._build_h3_prompt(seg, beats_by_scene, root=root)
            episodes.append({"ep": ep, "segments": segs})
        doc["episodes"] = episodes
        return doc
    raise wb_errors.WorkbenchError("CONFIG", f"未知 assemble.kind：{kind}")


def _apply_post(decl: dict, doc: dict, docs: dict, root: Path | None = None) -> dict:
    """组装后 post 钩子（rebuild_h3 等）。root：项目目录——rebuild_h3 的参考声明/Subject
    槽位需要项目真实参考集（Rev.3.1 批次①修复：此前函数内引用 root 未定义 → storyboard
    提交必崩）；缺省 None = 旧调用兼容（参考声明走无图降级，不伪造参考图）。"""
    for hook in (decl.get("assemble") or {}).get("post") or []:
        if hook == "rebuild_h3":
            from pipeline import storyboard_fix as sbf
            cast_by_name = {}
            cast = docs.get("cast") or {}
            for c in (cast.get("characters") or []):
                if c.get("name"):
                    cast_by_name[c["name"]] = c
            doc = sbf._rebuild_h3_prompts(doc, docs.get("script_scenes") or {}, cast_by_name=cast_by_name,
                                          root=root)
            if root is not None:
                _sync_h3prompt_file(root, doc)   # 分镜完成即自动生成全部镜的拼装提示词（AI 优化可选升级）
    return doc


def _sync_h3prompt_file(root: Path, board: dict) -> dict:
    """rebuild_h3 之后：把每段拼装的 h3Prompt 同步进 h3-prompt.json（2026-11-28 用户定案：
    「所有分镜全部自动生成」提示词——程序拼装是默认产物，AI 只是可选优化）。

    写入规则：edited=true 的行（用户手改）与 source=ai 的行（AI 优化版）不动；
    缺行 / source=assembled 的行刷新为最新拼装文本。"""
    import time as _time
    from pipeline import h3prompt as _h3p
    doc = _h3p.load_prompt_doc(root)
    rows = doc.setdefault("shots", [])
    by_id = {str(r.get("shotId")): r for r in rows if isinstance(r, dict)}
    written = 0
    now = _time.strftime("%Y-%m-%d %H:%M:%S")
    for ep in board.get("episodes", []):
        for seg in ep.get("segments", []):
            sid = str(seg.get("id") or "")
            text = str(seg.get("h3Prompt") or "").strip()
            if not sid or not text:
                continue
            row = by_id.get(sid)
            if row and (row.get("edited") or row.get("source") == "ai"):
                continue                      # 编辑权最高 / AI 优化版保留
            if row:
                if row.get("prompt") == text:
                    continue
                row["prompt"] = text
                row["source"] = "assembled"
            else:
                row = {"shotId": sid, "prompt": text, "source": "assembled"}
                rows.append(row)
                by_id[sid] = row
            row["updated_at"] = now
            written += 1
    if written:
        fp = root / "h3-prompt.json"
        tmp = fp.with_suffix(".tmp")
        tmp.write_text(json.dumps(doc, ensure_ascii=False, indent=1), encoding="utf-8")
        tmp.replace(fp)
    return {"written": written}


# ---------------------------------------------------------------- 违规场次修复（合并后整集对账的回传路径）

_SCOPE_ID_RE = re.compile(r"E(\d+)-(\d+)(?=[#\s：，,；;）)】]|$)")


def _scene_ids_from_issues(issues: list[str]) -> set[str]:
    """从违规文本提取违规场次 id（E{ep}-{scene}，如 E01-01 / E04-07）。

    .mjs 门（storyboard 等）不返回结构化 scene_scope，但其违规文本自带
    E{ep}-{scene}#N 定位——提取后走 scoped 修复，避免整篇产物回传
    （Round 3 实测：全量回传 202k 字 ≈114k token，+输出超 131k 窗口，INPUT_LIMIT）。
    """
    ids: set[str] = set()
    for iss in issues or []:
        for m in _SCOPE_ID_RE.finditer(str(iss)):
            ids.add(f"E{int(m.group(1)):02d}-{int(m.group(2)):02d}")
    return ids


def _group_scope(scope: list[tuple]) -> dict:
    """scene_scope={(ep, 场次序号)} → {ep: [序号]}（集级违规已由门展开为该集全部场次）。"""
    grouped: dict = {}
    for ep, idx in scope:
        try:
            grouped.setdefault(int(ep), []).append(int(idx))
        except (TypeError, ValueError):
            continue
    return {ep: sorted(set(idxs)) for ep, idxs in grouped.items()}


def _storyboard_scoped_payload(cur: dict, scene_ids: set[str]) -> tuple[dict, dict] | None:
    """storyboard 产物（episodes[].segments，segment.id=E{ep}-{scene}）摘违规场次。

    storyboard 的"场次"= segment 元素（含 cuts 切镜数组）；id 前缀即集-场定位。
    返回 None：违规场次在产物里找不到（形状对不上 → 走整篇修复兜底）。
    """
    if not scene_ids:
        return None
    payload_eps: list[dict] = []
    splice: dict = {}
    for row in cur.get("episodes") or []:
        if not isinstance(row, dict):
            continue
        segs = row.get("segments") if isinstance(row.get("segments"), list) else []
        hit = [s for s in segs if isinstance(s, dict) and str(s.get("id")) in scene_ids]
        if not hit:
            continue
        payload_eps.append({"ep": row.get("ep"), "segments": hit})
        splice[row.get("ep")] = {"row": row, "ids": [str(s.get("id")) for s in hit]}
    if not splice:
        return None
    return {"episodes": payload_eps}, splice


def _storyboard_scoped_apply(cur: dict, splice: dict, fixed) -> dict | None:
    """把修复后的违规场次（segments）按 id 回填进合并产物；形状不符返回 None（整篇兜底）。"""
    fixed_eps = fixed.get("episodes") if isinstance(fixed, dict) else None
    if not isinstance(fixed_eps, list):
        return None
    for fe in fixed_eps:
        if not isinstance(fe, dict) or fe.get("ep") not in splice:
            continue
        info = splice[fe["ep"]]
        segs = fe.get("segments")
        if not isinstance(segs, list) or len(segs) != len(info["ids"]):
            return None
        if {str(s.get("id")) for s in segs if isinstance(s, dict)} != set(info["ids"]):
            return None                      # id 必须一一对应——防模型改写定位
        # cuts 数量守卫：模型可能把多切场压缩成单切返回（Round 3 实测 E02-01 25 切
        # 被改坏 → 切点时刻对账全挂）——结构不得被修复改变
        orig_by_id = {str(s.get("id")): s for s in info["row"].get("segments") or []}
        for s in segs:
            if not isinstance(s, dict):
                return None
            orig = orig_by_id.get(str(s.get("id")))
            if orig is not None:
                oc = orig.get("cuts") if isinstance(orig.get("cuts"), list) else []
                fc = s.get("cuts") if isinstance(s.get("cuts"), list) else []
                if len(fc) != len(oc):
                    return None
    changed = False
    for fe in fixed_eps:
        if not isinstance(fe, dict) or fe.get("ep") not in splice:
            continue
        info = splice[fe["ep"]]
        by_id = {str(s.get("id")): s for s in fe.get("segments") or [] if isinstance(s, dict)}
        for seg in info["row"].get("segments") or []:
            fid = by_id.get(str(seg.get("id")))
            if fid is not None and fid != seg:
                seg.clear()
                seg.update(fid)              # 原地回填（保持数组顺序与其余 segment 不动）
                changed = True
    return cur if changed else None


def _scoped_repair_payload(cur: dict, decl: dict, docs: dict,
                           scope: list[tuple]) -> tuple[dict, dict] | None:
    """从合并产物里摘出违规场次，构造只回传违规场次的修复载荷 + 回填索引表。

    场次数组键与集数组键来自 assemble 声明（into/scene_key），不硬编码提交名。
    返回 None：scope 指向的场次在产物里找不到（形状对不上 → 走整篇修复兜底）。
    """
    a = decl.get("assemble") or {}
    eps_key = a.get("into", "episodes")
    sc_key = a.get("scene_key", "scenes")
    meta = docs.get(a.get("meta_from") or "") or {}
    grouped = _group_scope(scope)
    if not grouped:
        return None
    payload_eps: list[dict] = []
    splice: dict = {}
    for row in cur.get(eps_key) or []:
        if not isinstance(row, dict):
            continue
        ep = row.get("ep")
        idxs = grouped.get(ep)
        if not idxs:
            continue
        scenes = row.get(sc_key) if isinstance(row.get(sc_key), list) else []
        rows = [scenes[i - 1] for i in idxs if 1 <= i <= len(scenes)]
        if not rows:
            return None
        o_ep = next((x for x in meta.get("episodes", []) if isinstance(x, dict) and x.get("ep") == ep), {})
        payload_eps.append({"ep": ep, "targetSeconds": row.get("targetSeconds"),
                            "hookBeat": row.get("hookBeat"),
                            "该集大纲characterIds": o_ep.get("characterIds") or [],
                            sc_key: rows})
        splice[ep] = {"row": row, "indexes": idxs}
    if not splice:
        return None
    return {"episodes": payload_eps}, splice


def _scoped_repair_apply(cur: dict, decl: dict, splice: dict, fixed) -> dict | None:
    """把修复后的违规场次按 (ep, 序号) 回填进合并产物；形状不符返回 None（本轮保持原样）。"""
    a = decl.get("assemble") or {}
    sc_key = a.get("scene_key", "scenes")
    fixed_eps = fixed.get("episodes") if isinstance(fixed, dict) else None
    if not isinstance(fixed_eps, list):
        return None
    for fe in fixed_eps:
        if not isinstance(fe, dict) or fe.get("ep") not in splice:
            continue
        scenes = fe.get(sc_key)
        info = splice[fe["ep"]]
        if not isinstance(scenes, list) or len(scenes) != len(info["indexes"]):
            return None
    for fe in fixed_eps:
        if not isinstance(fe, dict) or fe.get("ep") not in splice:
            continue
        info = splice[fe["ep"]]
        row = info["row"]
        if isinstance(fe.get("hookBeat"), list) and len(fe["hookBeat"]) == 2:
            row["hookBeat"] = fe["hookBeat"]
        target_list = row.get(sc_key)
        if not isinstance(target_list, list):
            continue
        for i, new_row in zip(info["indexes"], fe[sc_key]):
            if isinstance(new_row, dict):
                target_list[i - 1] = new_row
    return cur


# ---------------------------------------------------------------- 门修复循环（复用 shuohao 违规回传模式）

def _repair_telemetry(decl: dict, round_no: int, issues: list[str],
                      repair_input: dict | str, *, scoped: bool) -> None:
    """修复轮 LLM 调用前的日志面板遥测：实际提示词元数据 + 思维链重置。"""
    text = repair_input if isinstance(repair_input, str) else json.dumps(repair_input, ensure_ascii=False)
    label = f"{decl['id']} · 质量门修复 R{round_no + 1}" + ("（scoped）" if scoped else "")
    jobs.set_prompt(label, 0, text)
    jobs.thinking_reset(label)


# ---------------------------------------------------------------- 确定性自修复（2026-11-25 设计补丁）
#
# 设计缺陷修复：此前门拦下的违规全部交给 LLM 修复轮——其中「引文标点差异」
# 「voice.prompt 超长」这类可机械修复的项也要烧一次 LLM（免费档常死 → 永远过不了门）。
# 声明 deterministic_fix=cast 的提交先过确定性修复器，剩余违规才进 LLM 轮。

_PUNCT_RE = re.compile(r"[\s，。！？：；「」『』\"“”'‘’（）()、—…·,.;:!?\-—]")


def _norm_text(s: str) -> str:
    return _PUNCT_RE.sub("", s or "")


def _book_sentence_index(book: str) -> list[str]:
    """正本分句索引（保真原句——含原始标点）。"""
    return [m.group(0).strip() for m in re.finditer(r"[^。！？\n]*[。！？]", book)
            if len(m.group(0).strip()) >= 6]


def _fix_quote_verbatim(quote: str, book_sents: list[str]) -> str | None:
    """把非逐字引文对齐回原文：去标点归一后找包含关系的原句，返回原句。"""
    q = _norm_text(quote)
    if not q:
        return None
    for s in book_sents:
        ns = _norm_text(s)
        if not ns:
            continue
        if q in ns or ns in q:
            return s
    return None


def _fix_cast(doc: dict, root: Path, docs: dict | None = None) -> dict:
    """cast 确定性修复（通用：按 cast 契约结构工作，不绑定任何具体小说）。

    ① importance 归一：上游 outline 的 tier 字段（lead/support/functional——outline
       契约对所有项目通用）→ 契约要求的 protagonist/major/supporting/minor。
       LLM 照抄上游值是高频违规（实测 6 角色错 4）；novel-characters 校验器内置
       同款映射表 TIER_TO_IMPORTANCE 可对照。只在模型写出的值非法时兜底。
    ② evidence 引文对齐原文逐字（含标点）。
    ③ voice.prompt：中文参数串→英文模板重建；英文但超长→截断 ≤400 字符。
    """
    book = (root / "book.txt").read_text(encoding="utf-8")
    book_sents = _book_sentence_index(book)
    # ——① tier→importance 归一（从 outline 声明结构读取，通用）——
    _TIER2IMP = {"lead": "protagonist", "support": "supporting", "functional": "minor"}
    _IMP_OK = ("protagonist", "major", "supporting", "minor")
    tier_by_key: dict = {}
    for c in ((docs or {}).get("outline") or {}).get("characters", []):
        if isinstance(c, dict) and c.get("tier"):
            for k in (c.get("id"), c.get("name")):
                if k:
                    tier_by_key[str(k)] = c["tier"]
    fixed_imp = 0
    for row in doc.get("characters", []):
        if isinstance(row, dict) and str(row.get("importance") or "") not in _IMP_OK:
            t = tier_by_key.get(str(row.get("id"))) or tier_by_key.get(str(row.get("name")))
            if t:
                row["importance"] = _TIER2IMP.get(str(t), "supporting")
                fixed_imp += 1
    # ——② 引文逐字对齐 ——
    fixed_quotes = 0
    for row in doc.get("characters", []):
        if not isinstance(row, dict):
            continue
        persona = row.get("persona")
        if isinstance(persona, dict):
            ev = persona.get("evidence")
            if isinstance(ev, list):
                for i, q in enumerate(ev):
                    if isinstance(q, str) and q.strip() and q not in book_sents:
                        fixed = _fix_quote_verbatim(q, book_sents)
                        if fixed and fixed != q:
                            ev[i] = fixed
                            fixed_quotes += 1
    # ——③ voice.prompt ——
    for row in doc.get("characters", []):
        if not isinstance(row, dict):
            continue
        voice = row.get("voice")
        if isinstance(voice, dict) and isinstance(voice.get("prompt"), str):
            vp = voice["prompt"]
            if _re_cjk.search(vp):
                rebuilt = _voice_prompt_english(voice)   # 中文参数串 → 英文模板重建
                if rebuilt:
                    voice["prompt"] = rebuilt
                    jobs.logline(f"[cast] 确定性自修复：{row.get('name')} voice.prompt 中文→英文模板重建（0 次 LLM）")
            elif len(vp) > 400:
                voice["prompt"] = vp[:400]
    notes = []
    if fixed_imp:
        notes.append(f"{fixed_imp} 个 importance 归一")
    if fixed_quotes:
        notes.append(f"{fixed_quotes} 条引文对齐回原文逐字")
    if notes:
        jobs.logline(f"[cast] 确定性自修复：{'、'.join(notes)}（0 次 LLM）")
    return doc


# voice 六字段的常见中文值 → 英文（门要求 voice.prompt 英文；真实 LLM 常写成中文参数串）
_VOICE_EN = {
    "timbre": {"清晰": "clear", "清亮": "clear", "明亮": "bright", "温润": "warm", "柔和": "soft",
               "低沉": "low", "沙哑": "husky", "磁性": "resonant", "浑厚": "rich", "清脆": "crisp",
               "甜美": "sweet", "慵懒": "languid", "清冷": "cool"},
    "pitch": {"低音": "low", "偏低": "low", "中低": "mid-low", "中音": "mid", "中高": "mid-high",
              "高音": "high", "偏高": "high"},
    "pace": {"偏慢": "slow", "慢速": "slow", "慢": "slow", "中速": "medium", "中等": "medium",
             "偏快": "fast", "快速": "fast", "快": "fast"},
    "accent": {"标准普通话": "standard Mandarin accent", "普通话": "standard Mandarin accent",
               "西北口音": "northwest accent", "南方口音": "southern accent",
               "东北口音": "northeast accent", "粤语": "Cantonese accent"},
    "emotion": {"沉稳": "calm and steady", "冷静": "composed", "温柔": "gentle", "坚定": "firm",
                "明快": "brisk and bright", "活泼": "lively", "威严": "commanding", "慵懒": "languid",
                "温暖": "warm", "爽朗": "hearty"},
}

_re_cjk = re.compile(r"[\u4e00-\u9fff]")


def _voice_prompt_english(voice: dict) -> str:
    """由中文六字段重建英文参数串（门要求英文；词典未命中的字段跳过）。"""
    def pick(field):
        v = str(voice.get(field) or "")
        for cn, en in _VOICE_EN.get(field, {}).items():
            if cn in v:
                return en
        return ""
    parts = [p for p in (
        f"{pick('timbre')} voice" if pick("timbre") else "",
        f"{pick('pitch')} pitch" if pick("pitch") else "",
        f"{pick('pace')} pace" if pick("pace") else "",
        pick("accent"),
        f"{pick('emotion')} tone" if pick("emotion") else "",
    ) if p]
    return ", ".join(parts) if len(parts) >= 2 else ""



def _fix_storyboard(doc: dict, root: Path, docs: dict | None = None) -> dict:
    """分镜确定性修复（通用：按 storyboard 契约结构工作，0 次 LLM）。

    多拍切（cut.beats 跨拍）秒数超出 2–5 秒带 → 收敛到带内。原神穿越实测：模型
    系统性写 6–8 秒（规则原文有「每切 2–5 秒硬门」但被 6.9 万字规则稀释，本地
    小模型遵从差），27 场全部违规——机械违规程序收敛，不烧 LLM。
    单拍切不动（可能承担单台词拍权威秒数语义）；收敛后 h3Prompt 时点由
    assemble.post 的 rebuild_h3 钩子重拼；台词装匣类真实违规交 LLM 修复轮。
    """
    changed = 0
    for row in doc.get("episodes") or []:
        if not isinstance(row, dict):
            continue
        segs = row.get("segments") if isinstance(row.get("segments"), list) else []
        for seg in segs:
            if not isinstance(seg, dict):
                continue
            for cut in seg.get("cuts") or []:
                if not isinstance(cut, dict) or not isinstance(cut.get("seconds"), (int, float)):
                    continue
                beats = cut.get("beats")
                if not (isinstance(beats, (list, tuple)) and len(beats) == 2 and beats[0] != beats[1]):
                    continue                       # 单拍切不动（权威秒数语义）
                if cut["seconds"] > 5.0:
                    cut["seconds"] = 5.0
                    changed += 1
                elif cut["seconds"] < 2.0:
                    cut["seconds"] = 2.0
                    changed += 1
    if changed:
        jobs.logline(f"[storyboard] 确定性修复：{changed} 个多拍切秒数收敛回 2–5 秒带"
                     "（0 次 LLM；h3Prompt 时点由 rebuild_h3 重拼）")
        jobs.note(f"确定性修复 {changed} 个切镜秒数")
    return doc




_DETERMINISTIC_FIXERS = {"cast": _fix_cast, "storyboard": _fix_storyboard}

# 任务操作类型（统一推理策略 Rev.1.0）：提交 id → Resolver 操作名。
# 两条上下文优化路线各自独立，在这里汇入同一套推理控制。
_OPERATION_BY_SUBMISSION = {
    "storyboard": "storyboard_generation",
    "script_scenes": "script_scenes",
}


def _submission_operation(sub_id: str) -> str:
    return _OPERATION_BY_SUBMISSION.get(sub_id, "generate")


def _deterministic_fix(decl: dict, doc: dict, root: Path, docs: dict | None = None) -> dict:
    """按声明应用确定性修复器（registry: deterministic_fix=<名>；未声明原样返回）。

    修复器是「提交结构级」通用代码——按提交声明的 JSON 契约工作，读哪个项目的
    book.txt/outline 就修哪个项目，零具体小说/角色名硬编码。
    """
    fn = _DETERMINISTIC_FIXERS.get(str(decl.get("deterministic_fix") or ""))
    return fn(doc, root, docs or {}) if fn else doc


# ------------------------------------------------- 两阶段 Phase 1：Director Planning（Rev.1.0 §8）

def _plan_fp(unit: dict, run_provider: dict, rules_block: str | None) -> str:
    """Phase 1 输入指纹（Rev.1.0 §8.3）：场景剧本+上游相关输入+规则+schema+provider/
    adapter/模型+推理档位与预算画像+产物 schema 版本。不能用场次 ID 判断缓存有效。"""
    from pipeline.storyboard import PLAN_SCHEMA_VERSION
    from llm.reasoning import resolve_reasoning_policy
    pol = resolve_reasoning_policy(run_provider or {}, operation="storyboard_planning")
    payload = {
        "scene": unit.get("scriptScene"),
        "outline_episode": unit.get("outlineEpisode"),
        "ep": unit.get("ep"),
        "rules_block_hash": hashlib.sha256(str(rules_block or "").encode("utf-8")).hexdigest()[:16],
        "schema_version": PLAN_SCHEMA_VERSION,
        "model": (run_provider or {}).get("model"),
        "reasoning": {"level": pol.effective_level, "budget_profile": pol.budget_profile,
                      "adapter": pol.adapter_id, "source": pol.source},
    }
    blob = json.dumps(payload, ensure_ascii=False, sort_keys=True, default=str)
    return "sha256:" + hashlib.sha256(blob.encode("utf-8")).hexdigest()


def _plan_cache_path(root: Path, sub_id: str, unit_key: str) -> Path:
    return root / UNIT_DIR / _UNSAFE.sub("_", sub_id) / "_plans" / f"{_UNSAFE.sub('_', unit_key)}.json"


def _director_plan_for_unit(decl: dict, root: Path, docs: dict, unit: dict,
                            run_provider: dict, rules_block: str | None,
                            force: bool = False) -> dict | None:
    """两阶段 Phase 1：导演分析（high）→ shots-plan 缓存 → validate_plan 门控。

    指纹命中 → 复用已验证分析（0 次 LLM，禁止重烧 high）；
    指纹变化/无缓存 → 执行 plan_scene 内核，校验不过重试一次（两次都留痕）；
    全部失败 → 返回 None 降级为旧行为（如实 log，不静默）。
    产物落盘 work/submissions/<sub>/_plans/<unit>.json（可审核、可复用、可追溯）。
    """
    from pipeline import storyboard as sb_mod
    sub_id = decl["id"]
    unit_key = str(unit.get("_key") or "whole")
    fp = _plan_fp(unit, run_provider, rules_block)
    cache = _plan_cache_path(root, sub_id, unit_key)
    if cache.is_file() and not force:               # force=显式重来，忽略缓存重跑分析
        try:
            cached = json.loads(cache.read_text(encoding="utf-8"))
            if cached.get("fingerprint") == fp and cached.get("plan"):
                jobs.logline(f"[{sub_id}] 单元 {unit_key} ✓ 导演分析指纹命中，复用 Phase 1 产物"
                             "（0 次 high 推理调用）")
                return cached["plan"]
            jobs.logline(f"[{sub_id}] 单元 {unit_key} 导演分析指纹已变化"
                         "（剧本/规则/模型/推理策略）→ 重新执行 Phase 1")
        except (OSError, json.JSONDecodeError):
            pass                                        # 坏缓存按无缓存处理
    # ——执行 Phase 1（high 推理；剧本场数据来自单元，不重复装配）——
    scene = unit.get("scriptScene") or {}
    ep = int(unit.get("ep") or 1)
    cfg = _load_json(root / "project.json") or {}
    max_shot = int(cfg.get("maxShotSeconds") or 8)
    plan = None
    issues = []
    for attempt in (1, 2):
        try:
            names = {c.get("id"): c.get("name")
                     for c in (docs.get("outline") or {}).get("characters", []) if c.get("id")}
            plan = sb_mod.build_director_plan(scene, ep=ep, provider=run_provider,
                                              cast_names=names, max_shot_seconds=max_shot)
        except Exception as e:                          # noqa: BLE001 —— Phase 1 失败如实降级
            jobs.logline(f"[{sub_id}] 单元 {unit_key} 导演分析第 {attempt} 次失败：{str(e)[:160]}")
            plan = None
            continue
        issues = sb_mod.validate_plan(root, plan, scene) if scene else []
        if not issues:
            break
        jobs.logline(f"[{sub_id}] 单元 {unit_key} 分析校验 {len(issues)} 条（第 {attempt} 次）"
                     f"：{'; '.join(str(i)[:80] for i in issues[:3])}")
    if plan is None:
        jobs.logline(f"[{sub_id}] 单元 {unit_key} Phase 1 失败 → 降级为旧行为（无分析产物）")
        return None
    plan["gate_issues"] = issues                        # 未过项如实随产物保存（可审核）
    plan["fingerprint"] = fp
    cache.parent.mkdir(parents=True, exist_ok=True)
    cache.write_text(json.dumps({"fingerprint": fp, "plan": plan}, ensure_ascii=False, indent=1),
                     encoding="utf-8")
    jobs.logline(f"[{sub_id}] 单元 {unit_key} 导演分析完成并落盘（{len(plan.get('shots') or [])} 镜"
                 f"，校验 {'通过' if not issues else f'{len(issues)} 条留痕'}）")
    return plan


def _backfill_unit_cache(decl: dict, root: Path, units: list[dict], doc: dict,
                         input_fp: str | None = None) -> int:
    """过门落盘后把最终产物行回写单元缓存（设计补丁：坏缓存自愈）。

    registry: cache_backfill={into, key}——doc[into] 每行按 key 对应单元 _key，
    覆盖 work/submissions/<sub>/<unit>.json。此后断点续跑直接复用修好的结果，
    不再每次重跑都从坏缓存出发重新修复。回写同步刷新单元输入指纹（回写结果
    属于本次输入状态）。
    """
    cb = decl.get("cache_backfill") or {}
    into, key = cb.get("into"), cb.get("key")
    if not into or not key:
        return 0
    rows = doc.get(into)
    if not isinstance(rows, list):
        return 0
    by_key: dict = {}
    for u in units:
        if not u.get("_key"):
            continue
        by_key[str(u.get("_key"))] = u
        if u.get("name"):
            by_key[str(u.get("name"))] = u          # 产物行可能不带 id，name 兜底对位
        ukey = str(u.get("_key"))
        m = re.match(r"^(C\d+)", ukey)
        if m and u.get("name") is None:
            by_key[m.group(1)] = u
    sub = decl["id"]
    n = 0
    for row in rows:
        if not isinstance(row, dict):
            continue
        unit = by_key.get(str(row.get(key)))
        if unit is None:
            continue
        res_file = root / UNIT_DIR / sub / f"{_UNSAFE.sub('_', str(unit.get('_key')))}.json"
        try:
            res_file.parent.mkdir(parents=True, exist_ok=True)
            res_file.write_text(json.dumps(row, ensure_ascii=False, indent=1), encoding="utf-8")
            if input_fp:
                _unit_fp_path(root, sub, str(unit.get("_key"))).write_text(input_fp, encoding="utf-8")
            n += 1
        except OSError as e:  # noqa: PERF203 —— 回写失败不影响主流程
            log.warning("单元缓存回写失败 %s：%s", res_file.name, e)
    if n:
        jobs.logline(f"[{sub}] 单元缓存已回写 {n}/{len(rows)} 行（坏缓存自愈，断点续跑复用修好的结果）")
    return n


def _repair_rules_block(decl: dict, reg: dict, root: Path, units: list[dict]) -> str | None:
    """修复轮规则块 = 各单元 Rule Planning 选择的**并集**（不重新规划，规格 §五.4）。

    无 Planning 声明 / 记录缺失 → None（门循环回退既有全量行为）。"""
    if not (decl.get("rule_planning") or {}).get("enabled"):
        return None
    files: list[str] = []
    for u in units:
        rec = read_record(root, _unit_id(decl, u)) or {}
        for f in ((rec.get("rule_plan") or {}).get("final_files") or []):
            if f not in files:
                files.append(f)
    if not files:
        return None
    from pipeline.submissions import rule_planner
    manifest = rule_planner.load_manifest(decl)
    tier = rule_planner.effective_tier(reg, root, manifest)
    return rule_planner.assemble_block(decl, manifest, files, tier)


def _gate_repair_loop(run_provider: dict, decl: dict, reg: dict, root: Path, docs: dict,
                      doc: dict, out_path: Path, effective: dict, on_round=None,
                      original_context: str = "", strict: bool = True,
                      rules_block: str | None = None,
                      rules_enabled: bool = True, authority: dict | None = None
                      ) -> tuple[dict, int]:
    """声明式门校验 → 违规+原 JSON 回传 LLM 修复 ≤2 轮 → 全过返回 (doc, 修复轮数)。

    门命令来自声明（不再硬编码在阶段代码里）；修复后应用 post 钩子（storyboard 重拼 h3）。
    original_context：修复轮带全原始四件套（小说/上游 JSON + 规则原文）——模型看不到事实
    来源就会靠发明来补违规（对照式修复，不得发明上下文外内容）。
    strict/rules_enabled：params.system_prompt 覆盖运行时放宽程序门 + 修复轮不带规则原文。
    authority：出生设定权威值（确定性对账门 + 修复 prompt 都用它）。
    声明 deterministic_gate.repair_scope=violating_scenes 且确定性门定位到场次时：
    修复轮只回传违规场次（不整集重烧），修复结果按 (ep, 场次序号) 回填。
    """
    rounds = int(reg.get("max_repair_rounds", 2))
    cur = doc
    rules_txt = ""
    if rules_enabled:
        # rules_block：Rule Planning 的选择结果（修复轮不重新规划，规格 §五.4）；
        # decl.repair_rules：修复轮规则裁剪声明（原神穿越实测全量 6.9 万字规则 +
        # 违规回传超 131k 窗口——修复只与违规类型相关的少数规则篇相关）。
        if decl.get("repair_rules"):
            rules_txt = ("\n\n【规则（修复时同样必须遵守，来自 skill 原文）】\n"
                         + "\n\n---\n\n".join(read_rules_text(decl, r) for r in decl["repair_rules"]))
        else:
            rules_txt = ("\n\n【规则（修复时同样必须遵守，来自 skill 原文）】\n"
                         + (rules_block if rules_block is not None else
                            "\n\n---\n\n".join(read_rules_text(decl, r) for r in decl["rules"])))
    ctx = (f"\n\n【原始上下文（事实来源，修复不得与此矛盾）】\n{original_context}"
           if original_context else "")
    scoped = ((decl.get("deterministic_gate") or {}).get("repair_scope") == "violating_scenes"
              or decl.get("repair_scope") == "violating_scenes")
    for round_no in range(rounds + 1):
        jobs.raise_if_cancelled()   # 停止安全点：质量门轮次边界
        jobs.report(decl["id"], "质量门", round_no + 1, rounds + 1,
                    f"第 {round_no + 1}/{rounds + 1} 轮校验")
        jobs.logline(f"[{decl['id']}] 质量门第 {round_no + 1}/{rounds + 1} 轮校验开始")
        cand = out_path.with_suffix(".candidate.json")
        cand.parent.mkdir(parents=True, exist_ok=True)
        cand.write_text(json.dumps(cur, ensure_ascii=False, indent=1), encoding="utf-8")
        issues, scope = _gate_check(decl, reg, root, cand, docs=docs, strict=strict,
                                    authority=authority)
        # BUG-1：每轮详情进日志流——违规逐条可见（LLM 递归轮次可追溯）
        if issues:
            jobs.logline(f"[{decl['id']}] 第 {round_no + 1} 轮校验违规 {len(issues)} 条：")
            for iss in issues[:10]:
                jobs.logline(f"  ✗ {str(iss)[:180]}")
            if len(issues) > 10:
                jobs.logline(f"  …其余 {len(issues) - 10} 条略")
            # 确定性自修复（2026-11-25 设计补丁）：机械可修的违规（tier 照抄/引文标点/
            # 长度截断/中文参数串）先代码修掉再复查，剩余的才进 LLM 修复轮
            # 注意 _fix_cast 原地修改并返回同一对象——不能用 `det is not cur` 判断
            # （恒 False 曾导致自修复执行了但复查被跳过，12 条原样喂给 LLM）
            if decl.get("deterministic_fix"):
                cur = _deterministic_fix(decl, cur, root, docs)
                cand.write_text(json.dumps(cur, ensure_ascii=False, indent=1), encoding="utf-8")
                issues, scope = _gate_check(decl, reg, root, cand, docs=docs, strict=strict,
                                            authority=authority)
                jobs.logline(f"[{decl['id']}] 确定性自修复复查（0 次 LLM）：剩余 {len(issues)} 条"
                             + ("——全部修好，直接过门" if not issues else "，交 LLM 修复轮"))
        else:
            jobs.logline(f"[{decl['id']}] 第 {round_no + 1} 轮校验通过（0 违规）")
        if on_round:
            on_round(round_no, issues)
        if not issues:
            cand.unlink(missing_ok=True)
            return cur, round_no
        if round_no == rounds:
            cand.unlink(missing_ok=True)
            log.error("%s 质量门 %d 轮修复后仍未过：\n%s", decl["id"], rounds, "\n".join(issues))
            raise shuohao.GateError(decl["id"], "\n".join(issues))
        violation_scope = (scope or {}).get("scene_scope") or []
        scene_ids = _scene_ids_from_issues(issues) if (scoped and not violation_scope) else set()
        jobs.note(f"第 {round_no + 1} 轮修复中：{len(issues)} 条违规喂回 LLM"
                  + (f"（只回传 {len(violation_scope)} 个违规场次）" if scoped and violation_scope else "")
                  + (f"（只回传 {len(scene_ids)} 个违规场次，从违规文本定位）" if scene_ids else ""))
        jobs.logline(f"[{decl['id']}] 第 {round_no + 1} 轮 LLM 修复：{len(issues)} 条违规喂回"
                     + (f"（scoped：{len(violation_scope)} 场）" if scoped and violation_scope else
                        f"（scoped：{len(scene_ids)} 场，文本定位）" if scene_ids else "（整篇）"))
        fixed = None
        if scene_ids:
            # storyboard segments 形状：违规面常覆盖大半场次（估时类违规按镜列举），
            # 整批回传曾 114k token 超 131k 窗口 → **逐场修复循环**：单场载荷
            # （~7.5k 字 + 裁剪规则 + 该场剧本）必然过窗；单场失败不影响其他场。
            fixed_any = False
            for sid in sorted(scene_ids):
                sp = _storyboard_scoped_payload(cur, {sid})
                if sp is None:
                    jobs.logline(f"[{decl['id']}] 违规场次 {sid} 在产物中找不到（形状不符），本场保留原样")
                    continue
                repair_doc, splice1 = sp
                script_docs = docs.get("script_scenes") or {}
                ep_no = next(iter(splice1.keys()))
                ctx_scoped = json.dumps({
                    "全本小说": _book_text(root, 0),
                    "剧本（该场所在集）": {"episodes": [e for e in (script_docs.get("episodes") or [])
                                                     if isinstance(e, dict) and e.get("ep") == ep_no]},
                }, ensure_ascii=False)
                _repair_telemetry(decl, round_no, issues, repair_doc, scoped=True)
                with _llm_ctx(effective):
                    fixed1 = gateway.llm_complete(
                        run_provider,
                        reg.get("repair_system_prompt") or "你是 JSON 修复器。只输出修复后的完整 JSON 对象，不要解释。",
                        f"合并产物里的违规场次切镜（segments，只含本场）：\n"
                        f"{json.dumps(repair_doc, ensure_ascii=False)}\n\n"
                        f"校验违规（只需修复与本场相关的条目，只动本场）：\n" + "\n".join(issues) + "\n\n"
                        f"返回 JSON 对象 {{\"episodes\": [{{\"ep\": 集号, "
                        f"\"segments\": [修复后的场次切镜，顺序与输入一致，数量不变，id 原样保留]}}]}}。"
                        f"不得新增/删除场次切镜；新加角色只能取该场 characters。"
                        + rules_txt + f"\n\n【原始上下文（事实来源，修复不得与此矛盾）】\n{ctx_scoped}",
                        max_tokens=effective.get("max_tokens") or None,
                        root=root, target=f"{decl['id']}:{sid}", role="repair_writer", operation="repair")
                out1 = _storyboard_scoped_apply(cur, splice1, fixed1)
                if out1 is None:
                    jobs.logline(f"[{decl['id']}] 场次 {sid} 修复返回形状不符 → 本场保留原样，下轮门复查")
                    continue
                cur = out1
                fixed_any = True
                jobs.logline(f"[{decl['id']}] 场次 {sid} 修复回填完成")
            if fixed_any:
                cur = _apply_post(decl, cur, docs, root=root)
                continue                    # 修复轮结束，回到门复查
            jobs.logline(f"[{decl['id']}] 全部违规场次修复未回填成功，转整篇修复兜底")
        elif scoped and violation_scope:
            # 只回传违规场次：摘出场次 + 该集权威约束（大纲 characterIds/目标秒数）喂回修复
            payload = _scoped_repair_payload(cur, decl, docs, violation_scope)
            if payload is not None:
                repair_doc, splice = payload
                _repair_telemetry(decl, round_no, issues, repair_doc, scoped=True)
                with _llm_ctx(effective):
                    fixed = gateway.llm_complete(
                        run_provider,
                        reg.get("repair_system_prompt") or "你是 JSON 修复器。只输出修复后的完整 JSON 对象，不要解释。",
                        f"合并产物里的违规场次（只含违规场次，episodes[].scenes 顺序与之一一对应）：\n"
                        f"{json.dumps(repair_doc, ensure_ascii=False)}\n\n"
                        f"校验违规（必须全部修复，只动列出的场次）：\n" + "\n".join(issues) + "\n\n"
                        f"返回 JSON 对象 {{\"episodes\": [{{\"ep\": 集号, \"hookBeat\": [场,拍], "
                        f"\"scenes\": [修复后的场次，顺序与输入一致，数量不变，sceneId 原样保留]}}]}}。"
                        f"不得新增/删除场次；新加角色只能取该集大纲 characterIds；说话人只能是本场 characters 或 \"VO\"。"
                        + rules_txt + ctx,
                        max_tokens=effective.get("max_tokens") or None,
                        root=root, target=decl["id"], role="repair_writer", operation="repair")
                spliced = _scoped_repair_apply(cur, decl, splice, fixed)
                if spliced is not None:
                    cur = _apply_post(decl, spliced, docs, root=root)
                    continue
                log.warning("%s 违规场次修复返回形状不符，本轮保持原样重试整篇修复", decl["id"])
        _repair_telemetry(decl, round_no, issues, cur, scoped=False)
        with _llm_ctx(effective):
            fixed = gateway.llm_complete(
                run_provider,
                reg.get("repair_system_prompt") or "你是 JSON 修复器。只输出修复后的完整 JSON 对象，不要解释。",
                f"当前 JSON：\n{json.dumps(cur, ensure_ascii=False)}\n\n"
                f"校验违规（必须全部修复）：\n" + "\n".join(issues) + rules_txt + ctx,
                max_tokens=effective.get("max_tokens") or None,
                root=root, target=decl["id"], role="repair_writer", operation="repair")
        cur = _apply_post(decl, fixed if isinstance(fixed, dict) else cur, docs, root=root)
    raise shuohao.GateError(decl["id"], "unreachable")


def _maybe_analyze_style_anchor(pid: str, root: Path, provider: dict) -> None:
    """画风锚点图 → LLM 识图分析（2026-11-29 定案：参考图优先于文字）。

    outline 落盘后一次性执行：style.anchor 文本为空但 images/style-anchor/anchor.* 存在
    → 视觉 LLM 分析画风写回 project.json（后续 imgqueue/h3prompt 注入链自动生效）；
    识图不可用/失败诚实跳过——不阻塞流水线、不烧重试额度。
    """
    try:
        cfg_p = root / "project.json"
        cfg = _load_json(cfg_p) or {}
        style = cfg.get("style") or {}
        if str(style.get("anchor") or "").strip():
            return                                    # 已有文本锚（用户手填/预设），不覆盖
        anchor_dir = root / "images" / "style-anchor"
        img = next((p for p in sorted(anchor_dir.glob("anchor.*"))
                    if p.suffix.lower() in (".png", ".jpg", ".jpeg", ".webp")),
                   None) if anchor_dir.is_dir() else None
        if img is None:
            return
        import base64 as _b64
        _ext = img.suffix.lstrip(".").lower()
        mime = "image/jpeg" if _ext in ("jpg", "jpeg") else f"image/{_ext}"
        data = _b64.b64encode(img.read_bytes()).decode()
        sys_t = ("You are an art director extracting a reusable STYLE ANCHOR from a reference "
                 "image. Describe ONLY the visual style — rendering technique, lighting behavior, "
                 "palette, texture quality, edge/line quality, overall mood. Do NOT describe the "
                 "subject, characters or scene content. Output ONE English sentence of comma-"
                 "separated style phrases under 60 words. No preamble, no explanation.")
        user_t = "分析这张画风参考图，输出英文画风锚描述（只描述渲染风格，不描述内容主体）。"
        txt = llm_client.complete(provider, sys_t, user_t, images=[(mime, data)],
                                  operation="generate").strip()
        if not txt:
            jobs.logline("[style-anchor] 识图分析返回空——跳过（保持无锚状态）")
            return
        style["anchor"] = txt[:800]
        style["anchor_source"] = f"vision-analysis:{img.name}"
        cfg["style"] = style
        cfg_p.write_text(json.dumps(cfg, ensure_ascii=False, indent=1), encoding="utf-8")
        jobs.logline(f"[style-anchor] 识图分析完成 → project.json style.anchor "
                     f"（{len(txt)} 字符，来源 {img.name}；imgqueue/h3prompt 注入链自动生效）")
    except Exception as e:  # noqa: BLE001 —— 识图不可用：诚实跳过
        jobs.logline(f"[style-anchor] 识图分析跳过：{e}")


_CONT_REASON_OK = {"uninterrupted_action", "uninterrupted_camera_move",
                   "continuous_physical_interaction", "continuous_performance"}


def _continuity_issues(doc: dict) -> list[str]:
    """续接决策程序门：默认独立生成；续接必须四枚举理由 + continuous_take 边界 + prev 标记。

    原则（用户定案 2026-11-29）：叙事连续≠画面续接——硬切/反打/蒙太奇边界不许标续接；
    为凑满单段上限而续接同样拒收（LLM 侧契约已写明，这里是对账兜底）。
    """
    issues = []
    for ep in (doc or {}).get("episodes", []):
        if not isinstance(ep, dict):
            continue
        ep_no = ep.get("ep")
        for i, seg in enumerate(ep.get("segments", []) or []):
            if not isinstance(seg, dict):
                continue
            sid = str(seg.get("id") or f"E{ep_no}-seg{i + 1}")
            c = seg.get("continuity") or {}
            mode = str(c.get("mode") or "independent")
            # 切级边界对账（2026-11-29 切级生成）：第 1 切恒 hard_cut；值域校验；
            # 缺字段默认 hard_cut（旧项目兼容）
            for ci, cut in enumerate(seg.get("cuts", []) or [], 1):
                if not isinstance(cut, dict):
                    continue
                cb = str(cut.get("boundary") or "hard_cut")
                if ci == 1 and cb != "hard_cut":
                    issues.append(f"{sid}: 第 1 切边界必须 hard_cut（段的起点），收到 {cb!r}")
                elif cb not in ("hard_cut", "continuous_take"):
                    issues.append(f"{sid}: 切 c{ci:02d} boundary 只能是 hard_cut/continuous_take，收到 {cb!r}")
            if mode == "independent":
                continue                       # 默认策略，无额外要求
            if mode != "continuation":
                issues.append(f"{sid}: continuity.mode 只能是 independent/continuation，收到 {mode!r}")
                continue
            reason = str(c.get("reason") or "none")
            if reason not in _CONT_REASON_OK:
                issues.append(f"{sid}: 续接缺少可验证理由——reason 必须是 {_sorted_reasons()} 之一，收到 {reason!r}")
            if str(c.get("boundary") or "") != "continuous_take":
                issues.append(f"{sid}: 续接边界必须 continuous_take（硬切/反打不许续接），收到 {c.get('boundary')!r}")
            if c.get("prev") is not True and i > 0:
                issues.append(f"{sid}: 续接段必须 prev=true（从上一段尾帧继续）")
    return issues


def _sorted_reasons() -> str:
    return "/".join(sorted(_CONT_REASON_OK))


def _finalize_write(decl: dict, reg: dict, root: Path, docs: dict, doc: dict, out_path: Path,
                    strict: bool = True, authority: dict | None = None) -> dict:
    """过门终写：post 钩子 + 剥私有键（storyboard）→ 落盘 → 形状变了就复核一次。"""
    a = decl.get("assemble") or {}
    changed = False
    if decl.get("id") == "storyboard":
        # 续接程序门（Continuity-Aware 2026-11-29）：没有充分导演理由的续接直接拒收
        _issues = _continuity_issues(doc)
        if _issues:
            raise shuohao.GateError("storyboard", "\n".join(_issues))
    if a.get("post"):
        doc = _apply_post(decl, doc, docs, root=root)
        changed = True
    if a.get("strip_private"):
        from pipeline import storyboard_fix as sbf
        doc = sbf._strip_private(doc)
        changed = True
    out_path.parent.mkdir(parents=True, exist_ok=True)
    # 用户资料历史保护（用户定调：不用 git，快照+回收站）：旧版先入 history/ 再写新版
    try:
        from pipeline.history import snapshot_before_save
        snapshot_before_save(root, out_path)
    except Exception as e:  # noqa: BLE001 —— 快照失败不阻塞主流程
        log.warning("历史快照失败（忽略）: %s", e)
    out_path.write_text(json.dumps(doc, ensure_ascii=False, indent=1), encoding="utf-8")
    out_path.with_suffix(".candidate.json").unlink(missing_ok=True)
    if changed:   # post/剥键后的形状与候选不同 → 复核一次，违了就是引擎问题，不许静默
        issues = _gate_issues(decl, reg, root, out_path, docs=docs, strict=strict,
                              authority=authority)
        if issues:
            raise shuohao.GateError(decl["id"], "\n".join(issues))
    return doc


# ---------------------------------------------------------------- 单元执行（断点续跑 + 提交记录）

def _unit_id(decl: dict, unit: dict) -> str:
    if decl["unit"] == "whole":
        return decl["id"]
    return f"{decl['id']}--{_UNSAFE.sub('_', str(unit.get('_key')))}"


def _run_unit(decl: dict, reg: dict, root: Path, run_provider: dict, effective: dict,
              docs: dict, unit: dict, siblings: list[dict], *, force: bool,
              novel_max_chars: int, system: str | None = None,
              rules_enabled: bool = True, authority: dict | None = None,
              rules_block: str | None = None, rule_audit: dict | None = None,
              input_fp: str | None = None,
              plan_doc: dict | None = None, plan_fp: str | None = None) -> dict:
    """跑一个单元：断点缓存命中即复用（不动记录）；否则四件套 → LLM → 单元缓存落盘。
    plan_doc/plan_fp：两阶段 Phase 1 产物与其指纹（指纹并入单元 .fp——分析变化
    使生成缓存失效；None=旧行为）。

    system/rules_enabled：覆盖链解析结果（_resolve_system）——params.system_prompt 只改
    本次运行且规则原文让位；project.json system_prompt 只换 system；缺省走注册表。
    authority：出生设定权威值（声明 authority_inputs 的提交在 prompt 里明示固定值）。
    input_fp：本次运行的输入指纹（authority/上游产物/预算/模型）——缓存命中前先比对
    侧车指纹，不一致按失效重跑（Authority-aware 缓存失效，Round 3 验收发现）。
    """
    sub = decl["id"]
    unit_key = str(unit.get("_key", "whole"))
    uid = _unit_id(decl, unit)
    res_file = root / UNIT_DIR / sub / f"{_UNSAFE.sub('_', unit_key)}.json"
    if res_file.is_file() and not force:
        cached = _load_json(res_file)
        if cached is not None:
            _ufp = _unit_fp_path(root, sub, unit_key)
            _side_fp = _ufp.read_text(encoding="utf-8").strip() if _ufp.is_file() else None
            _want_fp = f"{input_fp}|plan:{plan_fp}" if (input_fp and plan_fp) else input_fp
            if _want_fp and _side_fp == _want_fp:
                jobs.logline(f"[{sub}] 单元 {unit_key} ✓ 命中断点缓存，直接复用（0 次 LLM 调用；force 可强制重跑）")
                jobs.note(f"单元 {unit_key} 命中断点缓存，跳过")
                log.info("单元 %s 复用缓存：%s", uid, res_file.name)
                return cached
            if _side_fp:
                jobs.logline(f"[{sub}] 单元 {unit_key} 输入指纹已变化"
                             f"（authority/上游产物/预算/模型/导演分析）→ 断点缓存失效重跑")
                jobs.note(f"单元 {unit_key} 输入变化，缓存失效")
            else:
                jobs.logline(f"[{sub}] 单元 {unit_key} 旧缓存无输入指纹（升级前生成，"
                             f"无法验证 authority/上游是否变化）→ 失效重跑一次，此后恢复指纹断点能力")
                jobs.note(f"单元 {unit_key} 旧缓存无指纹，失效重跑")

    prev = read_record(root, uid)
    prev_err = prev.get("last_error")
    if not prev_err and prev.get("status") in ("gate_fail", "error") and prev.get("gate_issues"):
        prev_err = "；".join(str(x) for x in prev["gate_issues"][:3])   # 重跑覆盖，但保留 last_error
    rec = {"unit_id": uid, "submission_id": sub, "unit_key": unit_key,
           "status": "running", "prompt_sent": None, "response": None,
           "params_used": dict(effective), "gate_issues": [], "artifact_file": None,
           "last_error": prev_err}
    _write_record(root, rec)

    if system is None:
        # 兜底路径同样走统一组装，避免绕过提交级 system_prompt（与 _resolve_system 同源）
        system, _ = _resolve_system(reg, decl, root, {})
    if rule_audit:
        rec["rule_plan"] = rule_audit            # 轻量审计（选择/排除/补齐），非正式产物
    user = _build_prompt(decl, reg, root, docs, unit, siblings, novel_max_chars,
                         rules_enabled=rules_enabled, authority=authority,
                         rules_block=rules_block,
                         ctx_tokens=int((run_provider or {}).get("context") or 0),
                         plan_doc=plan_doc)
    # P5 留痕：NCE Context Manifest 挂单元记录（retrieve/full 模式都有）
    if decl.get("context_policy"):
        mf = _NCE_LAST_MANIFEST.get((sub, str(unit.get("_key") or "")))
        if mf is not None:
            rec["context_manifest"] = mf
    # 导演补充指令（改造方案 §3.5）：独立小节追加到 user 尾部——规则原文/契约/权威块
    # 全部保持原位（params.system_prompt 是专家覆盖语义，规则让位；director_note 不是）
    dn = str((effective or {}).get("director_note") or "").strip()
    if dn:
        user += (f"\n\n【导演补充指令（本次生成有效，优先级高于默认偏好，"
                 f"不得违反上方规则与输出契约）】\n{dn}")
        rec["director_note"] = dn[:500]
    rec["prompt_sent"] = user
    _write_record(root, rec)

    # 日志面板增强：实际提交的提示词（元数据+预览）+ 新一轮思维链从零滚动
    jobs.set_prompt(f"{decl.get('title', sub)} · {unit_key}", len(system or ""), user, unit_id=uid)
    jobs.thinking_reset(f"{sub}:{unit_key}")
    jobs.logline(f"[{sub}] 实际提示词已提交（system {len(system or '')} 字 + user {len(user)} 字，"
                 f"见「当前提示词」面板；全文落单元记录 prompt_sent）")

    jobs.note(f"AI 填充中：{decl.get('title', sub)} · {unit_key}")
    try:
        with _llm_ctx(effective):
            obj = gateway.llm_complete(run_provider, system, user,
                                       max_tokens=effective.get("max_tokens") or None,
                                       root=root, target=f"{sub}:{unit_key}",
                                       role=decl.get("task_role") or f"{sub}_writer",
                                       operation=_submission_operation(sub))
    except Exception as e:  # noqa: BLE001 —— 记录后原样上抛（job 层统一分类）
        rec["status"] = "error"
        rec["last_error"] = str(e)[:600]
        _write_record(root, rec)
        raise
    if isinstance(obj, list):
        obj = {"items": obj}
    res_file.parent.mkdir(parents=True, exist_ok=True)
    res_file.write_text(json.dumps(obj, ensure_ascii=False, indent=1), encoding="utf-8")
    if input_fp:
        _fp_val = f"{input_fp}|plan:{plan_fp}" if plan_fp else input_fp
        _unit_fp_path(root, sub, unit_key).write_text(_fp_val, encoding="utf-8")
    rec["response"] = json.dumps(obj, ensure_ascii=False)
    rec["unit_result_file"] = str(res_file)
    _write_record(root, rec)
    log.info("单元 %s 填充完成（%d 字符）", uid, len(rec["response"]))
    return obj


# ---------------------------------------------------------------- 主入口



def _run_demo(pid: str, sub_id: str, params: dict) -> dict:
    """demo 模式：不调 LLM。从已有项目 JSON 读数据（shuohao 导入产物），管线逻辑照走（门/落盘/历史）。"""
    root = Path(novel.PROJECTS_DIR) / pid
    src = {
        "outline": root / "outline.json",
        "cast": root / "cast.json",
        "art": root / "art.json",
        "script_scenes": root / "script.json",
    }
    if sub_id in src and src[sub_id].is_file():
        data = json.loads(src[sub_id].read_text(encoding="utf-8"))
        out = root / f"{sub_id}.json"
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
        return {"ok": True, "demo": True, "submission": sub_id, "output": str(out)}
    # storyboard demo：确定性 seed + 空切镜模板（结构过门）
    if sub_id == "storyboard":
        if not (root / "script.json").is_file():
            raise wb_errors.WorkbenchError(
                "CONFIG", "demo 模式缺少 script.json：分镜骨架由剧本 seed 推导，请先准备剧本产物。")
        seed = json.loads(shuohao.node_call("storyboard", "seed", str(root / "script.json"), "--eps", "1-1"))
        episodes = []
        for ep_data in seed.get("episodes", []):
            ep_no = ep_data.get("ep", 1)
            segs = []
            for si, sc in enumerate(ep_data.get("seedScenes", []), 1):
                seg = {"id": f"E{ep_no:02d}-{si:02d}", "sceneIndex": sc.get("sceneIndex", si),
                       "cuts": [], "blocking": "demo", "soundscape": "demo ambience",
                       "non_diegetic_music": "N/A", "h3Prompt": "demo"}
                beats = sc.get("beats") or []
                for bi, b in enumerate(beats[:3], 1):
                    b_idx = b.get("index", bi)
                    seg["cuts"].append({
                        # 契约 [from, to] 认领区间对（demo 骨架单拍：from==to）；
                        # 单元素写法会让 h3_prompt 推导/台词认领解包炸掉
                        "beats": [b_idx, b_idx], "seconds": 3,
                        "size": "medium", "camera": "Static Shot",
                        "characters": sc.get("characters", []),
                        "frame": f"demo frame beat {bi}: characters in scene",
                        "shot": f"demo shot beat {bi}",
                        "lens": "50mm", "cameraPosition": "eye level",
                        "composition": "center", "eyeline": "forward",
                        "focus": "sharp", "stability": "stable",
                    })
                segs.append(seg)
            episodes.append({"ep": ep_no, "segments": segs})
        data = {"aspectRatio": "9:16", "promptLang": "en",
                "params": {"maxSegmentSeconds": 15, "minCutSeconds": 2, "maxCutSeconds": 5,
                           "maxOnScreen": 3, "tolerance": 0.15},
                "episodes": episodes}
        out = root / "storyboard.json"
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
        return {"ok": True, "demo": True, "submission": sub_id, "output": str(out)}
    # 可达路径：缺源产物（outline/cast/art/script_scenes 需项目里已有 JSON）
    _need = {"outline": "outline.json", "cast": "cast.json", "art": "art.json",
             "script_scenes": "script.json"}.get(sub_id)
    if _need:
        raise wb_errors.WorkbenchError(
            "CONFIG",
            f"demo 模式缺少 {_need}：demo 不调 LLM，直接复用项目里已有的产物 JSON。"
            f"请先导入产物（exim 导入 / shuohao 落盘），或到设置页切回真实模式用 LLM 生成一次。")
    raise wb_errors.WorkbenchError("CONFIG", f"demo 模式不支持提交: {sub_id}")



def run_submission(pid: str, sub_id: str, provider: dict, *, params: dict | None = None,
                   force: bool = False, only_unit: str | None = None,
                   _chain: frozenset = frozenset()) -> dict:
    # demo 模式检测：project.json mode=demo → 不调 LLM，直接返回 mock/骨架 JSON。
    # 注意：检测与执行分离——只有「读配置」允许静默容错；_run_demo 的异常必须
    # 向上抛（否则 demo 失败会被吞掉、静默走 LLM 烧额度）。
    _demo_cfg = Path(novel.PROJECTS_DIR) / pid / 'project.json'
    if _demo_cfg.is_file():
        try:
            _mode = json.loads(_demo_cfg.read_text(encoding='utf-8')).get('mode')
        except Exception:
            _mode = None
        if _mode == 'demo':
            return _run_demo(pid, sub_id, params or {})
    """按注册表声明跑一次提交：四件套 → LLM → 组装 → 声明式门 → 修复 ≤2 轮 → 过门落盘。

    - 断点续跑：产物存在即跳过（force=True 强制重跑）；per-X 单元按单元缓存复用
    - params：运行时覆盖（temperature/max_tokens/seed/size/quality/negative/positive…
      system_prompt/prompt_style…），只改本次运行，不改 registry.json；实际生效值落 params_used
    - only_unit：只跑一个单元（拆分树「每镜生成 H3 提示词」按钮语义）；assemble.merge_by
      声明的提交按行合并落盘（跑别的镜不覆盖本镜）
    - 进度：robust/jobs 统一协议打点（无 job 上下文时安全 no-op）
    """
    reg = load_registry()
    decl = get_submission(reg, sub_id)
    root = _root(pid)
    if not root.is_dir():
        raise wb_errors.WorkbenchError("FILE", f"项目不存在：{pid}")
    if not (root / "book.txt").is_file():
        raise wb_errors.WorkbenchError("FILE", "项目缺 book.txt：先放小说原文，再跑提交")
    out_path = root / decl["output_file"]
    partial = bool(only_unit)

    effective = _effective_params(reg, decl, provider, params, root=root)
    run_provider = dict(provider)
    if effective.get("temperature") is not None:
        run_provider["temperature"] = float(effective["temperature"])
    novel_max_chars = int(effective.get("novel_max_chars") or 0)
    # 预算感知截断（2026-11-25 用户定调：在线模型 context=1M，正本小说直接全本塞入）：
    # novel_max_chars=0（未显式设置）且档案声明了 context → 自动按上下文预算给全本小说留额度。
    # P4 修混算：不再「0.6 × token 数 = 字符数」，显式换算 CHARS_PER_TOKEN(0.9) ×
    # NOVEL_SHARE(0.6)——语义同源但口径诚实；超预算才头尾截断。
    ctx_tokens = int((provider or {}).get("context") or 0)
    if novel_max_chars <= 0 and ctx_tokens > 0:
        from novel_context.context.budget import novel_char_budget
        novel_max_chars = novel_char_budget(ctx_tokens)
        jobs.logline(f"上下文预算：档案 context={ctx_tokens} → 正本小说截断阈值 "
                     f"{novel_max_chars} 字（换算 {novel_char_budget.__module__}: "
                     f"token×0.9×0.6；全本 {len((root / 'book.txt').read_text(encoding='utf-8'))} 字）")
    system, sys_run_override = _resolve_system(reg, decl, root, params or {})
    strict_gates = not sys_run_override      # 规则原文被覆盖 → 程序门只查基本形状
    # 出生设定权威值（三层）：decl.inputs 默认 ← 项目出生设定（project.json episodes/
    # minutesPerEpisode，全链只读）← UI 运行参数同键覆盖（改造方案 G7：目标集数/单集时长可见）
    _pj = _load_json(root / "project.json") or {}
    birth = {k: _pj[k] for k in ("episodes", "minutesPerEpisode") if _pj.get(k) is not None}
    authority = det_gates.authority_inputs(decl, params or {}, birth=birth)

    # 输入指纹（提前装载 docs：容错读取，缺产物只是不进指纹）——断点跳过与单元缓存命中
    # 都要先过指纹关（Authority-aware 失效，Round 3 验收发现的修复）。
    # 提交级侧车只在成功落盘后写入：产物与「生成它的输入指纹」原子对应。
    docs = _load_context_docs(reg, root)
    input_fp = _submission_input_fp(decl, docs, authority, novel_max_chars, run_provider)
    _fp_path = _submission_fp_path(root, sub_id)
    if out_path.is_file() and not force and not partial:
        _side = _load_json(_fp_path)
        _side_fp = _side.get("fp") if isinstance(_side, dict) else None
        if _side_fp == input_fp:
            jobs.logline(f"提交 {sub_id}：产物 {decl['output_file']} 已存在且输入指纹一致，"
                         f"断点续跑跳过（force 可强制重跑）")
            return {"ok": True, "submission": sub_id, "output": str(out_path), "skipped": True,
                    "reason": "产物已存在（断点续跑，输入指纹一致）"}
        if _side_fp:
            jobs.logline(f"提交 {sub_id}：输入指纹已变化（authority/上游产物/预算/模型），"
                         f"断点跳过失效 → 重跑")
        else:
            jobs.logline(f"提交 {sub_id}：旧产物无输入指纹（升级前生成，无法验证输入一致性）"
                         f"→ 重跑核验一次，此后恢复指纹断点能力")

    # 依赖契约执行（P2）：hard 缺失自动补齐/阻断，soft 降级，enhance 记日志
    _deps = _declared_deps(decl)
    if _deps:
        jobs.logline(f"[{sub_id}] 上游依赖：" + "；".join(
            f"{d.get('id')}({d.get('kind')})" for d in _deps))
    if _check_upstream_deps(decl, reg, root, pid, provider, _chain=_chain):
        docs = _load_context_docs(reg, root)          # 补齐产出进入本次上下文
        input_fp = _submission_input_fp(decl, docs, authority, novel_max_chars,
                                        run_provider)  # 指纹按补齐后的真实输入重算
    units = _derive_units(decl, reg, root, docs, params=params or {})
    if only_unit:
        units = [u for u in units if str(u.get("_key")) == str(only_unit)]
        if not units:
            known = "、".join(str(u.get("_key")) for u in _derive_units(decl, reg, root, docs))
            raise wb_errors.WorkbenchError("FILE", f"单元 {only_unit} 不存在（可选：{known}）")
    if not units:
        raise wb_errors.WorkbenchError("FILE", f"提交 {sub_id} 派生出 0 个单元（检查上游产物内容）")

    jobs.logline(f"▶ 提交 {sub_id}（{decl.get('title', '')} · unit={decl['unit']} · "
                 f"{len(units)} 个单元 · LLM {effective.get('model', '?')}"
                 + (f" · only={only_unit}" if only_unit else "") + "）")
    t0 = time.time()
    results = []
    for i, unit in enumerate(units, 1):
        jobs.raise_if_cancelled()   # 停止安全点：单元边界（缓存保留，断点续跑起点）
        jobs.report(sub_id, "单元", i - 1, len(units), f"{decl.get('title', sub_id)} · {unit.get('_key')}")
        jobs.logline(f"[{sub_id}] 单元 {i}/{len(units)}：{unit.get('_key')}")
        sib = [_strip_private(u) for u in units if u.get("_key") != unit.get("_key")]
        # Rule Planning（仅声明启用且规则未被运行时覆盖的提交）：临时内部步骤，
        # 不新增 Job/Submission/正式产物——外部仍是一个分镜任务。
        plan = None
        if (decl.get("rule_planning") or {}).get("enabled") and not sys_run_override:
            from pipeline.submissions import rule_planner
            plan = rule_planner.plan_for_unit(decl, reg, root, unit, run_provider,
                                              effective, force=force)
        # 两阶段 Phase 1（声明 two_phase.enabled 的提交）：导演分析（high）先行，
        # 产物落 _plans/ 缓存（指纹命中 0 次调用）；Phase 2 生成读已验证分析（medium_high）。
        plan_doc = plan_fp = None
        if (decl.get("two_phase") or {}).get("enabled") and not sys_run_override:
            plan_doc = _director_plan_for_unit(decl, root, docs, unit, run_provider,
                                               plan.rules_block if plan else None,
                                               force=force)
            plan_fp = _plan_fp(unit, run_provider,
                               plan.rules_block if plan else None)
        try:
            results.append(_run_unit(decl, reg, root, run_provider, effective, docs, unit,
                                     sib, force=force, novel_max_chars=novel_max_chars,
                                     system=system, rules_enabled=not sys_run_override,
                                     authority=authority,
                                     rules_block=plan.rules_block if plan else None,
                                     rule_audit=plan.audit if plan else None,
                                     input_fp=input_fp,
                                     plan_doc=plan_doc, plan_fp=plan_fp))
        finally:
            if plan:
                rule_planner.release_unit_lock(root, decl["id"], str(unit.get("_key")))

    jobs.report(sub_id, "组装", 0, 1, "单元产物合并")
    doc = _assemble(decl, reg, root, pid, docs, units, results, params=params or {})
    doc = _merge_existing(decl, doc, out_path)   # 按镜增量：保留其他镜的已落盘行
    per_shot = decl.get("context_slice") == "shot"
    if per_shot:
        # 修复轮裁剪：候选只留本次运行的镜（其他镜已落盘行 ~300KB 是修复轮纯噪音）；
        # 修复完成后 _merge_existing 回并全部行再落盘（下方 finalize 前）。
        doc = _slice_rows_to_units(doc, {str(u.get("_key")) for u in units})

    _det_state: dict = {"issues": []}

    def _on_round(round_no: int, issues: list[str]) -> None:
        _mark_records(root, decl, units,
                      status="gate_fail" if issues else "done",
                      gate_issues=issues)
        _det_state["issues"] = issues

    def _det_record_fields(rounds_used) -> dict:
        """权威值+对账结果落提交记录（过没过都写；只声明了确定性门的提交写）。"""
        if not (decl.get("deterministic_gate") or {}).get("program"):
            return {}
        det_issues = [i for i in _det_state["issues"] if str(i).startswith(det_gates.PREFIX)]
        return {"authority_params": dict(authority),
                "deterministic_check": {"authority": dict(authority),
                                        "passed": not det_issues,
                                        "issues": det_issues,
                                        "repair_rounds": rounds_used}}

    try:
        doc, rounds = _gate_repair_loop(run_provider, decl, reg, root, docs, doc,
                                        out_path, effective, on_round=_on_round,
                                        original_context=_context_json(decl, root, docs, novel_max_chars,
                                                                       authority=authority,
                                                                       unit=(units[0] if len(units) == 1 else None)),
                                        strict=strict_gates, rules_enabled=not sys_run_override,
                                        authority=authority,
                                        rules_block=_repair_rules_block(decl, reg, root, units))
        if per_shot:
            doc = _merge_existing(decl, doc, out_path)   # 修复后回并其他镜已落盘行（裁剪只影响修复输入）
        doc = _finalize_write(decl, reg, root, docs, doc, out_path, strict=strict_gates,
                              authority=authority)
        if (decl.get("rule_planning") or {}).get("enabled"):
            from pipeline.submissions import rule_planner
            rule_planner.cleanup_runtime(root, decl["id"])   # 成功后清理临时检查点（审计留正式记录）
    except shuohao.GateError as e:
        _mark_records(root, decl, units, status="gate_fail",
                      last_error=str(getattr(e, "output", "") or e)[:600],
                      extra=_det_record_fields(None))
        raise
    _mark_records(root, decl, units, status="done", gate_issues=[],
                  artifact_file=str(out_path), extra=_det_record_fields(rounds))
    _backfill_unit_cache(decl, root, units, doc, input_fp=input_fp)   # 坏缓存自愈：修好的结果回写单元缓存

    # 提交级输入指纹与产物原子对应：产物刚在本次输入状态下过门落盘 → 写侧车
    _fp_path.parent.mkdir(parents=True, exist_ok=True)
    _fp_path.write_text(json.dumps({"fp": input_fp, "authority": dict(authority or {})},
                                   ensure_ascii=False, indent=1), encoding="utf-8")

    if sub_id == "outline":
        _maybe_analyze_style_anchor(pid, root, provider)   # 画风锚图识图（一次性，诚实跳过）
    jobs.report(sub_id, "完成", 1, 1, f"{decl['output_file']} 落盘")
    jobs.logline(f"✓ 提交 {sub_id} 质量门全过（修复 {rounds} 轮）→ {decl['output_file']}")
    return {"ok": True, "submission": sub_id, "output": str(out_path), "skipped": False,
            "units": {"done": len(units), "total": len(units)},
            "repair_rounds": rounds, "seconds": round(time.time() - t0, 1)}


# ---------------------------------------------------------------- 拆分树查询

def _submission_records(root: Path, sub_id: str) -> list[dict]:
    d = root / RECORDS_DIR
    out = []
    if d.is_dir():
        for p in sorted(d.glob("*.json")):
            rec = _load_json(p)
            if isinstance(rec, dict) and rec.get("submission_id") == sub_id:
                out.append(rec)
    return out


def _aggregate_status(recs: list[dict], artifact_exists: bool) -> str:
    statuses = [str(r.get("status")) for r in recs]
    if not statuses:
        return "done" if artifact_exists else "pending"   # 旧管线产物：无记录但契约文件在
    if "error" in statuses:
        return "error"
    if "gate_fail" in statuses:
        return "gate_fail"
    if all(s == "done" for s in statuses):
        return "done"
    return "running"


def build_tree(pid: str) -> dict:
    """按注册表声明组装拆分树：outline→cast→art→script_scenes→storyboard（context_from 组父子）。

    units 为**平铺列表**（每节点带 parent + children 双向字段）：
    - children 满足查询契约（父子嵌套可读）
    - parent 供前端自行组树（site Arrange.vue buildTree 按 parent 字段组嵌套）
    节点 = {id, unit, kind, status, progress(0-100 整数), progress_detail{done,total},
            artifact_file, prompt_sent, response, params_used, gate_issues,
            parent, children, records:[{unit_id, unit_key, status, gate_issues}]}
    """
    reg = load_registry()
    root = _root(pid)
    if not root.is_dir():
        raise wb_errors.WorkbenchError("FILE", f"项目不存在：{pid}")
    docs = _load_context_docs(reg, root)
    nodes: dict[str, dict] = {}
    for decl in reg["submissions"]:
        recs = _submission_records(root, decl["id"])
        artifact = root / decl["output_file"]
        total = 0
        if decl["unit"] != "whole":
            try:
                total = len(_derive_units(decl, reg, root, docs, light=True))
            except wb_errors.WorkbenchError:
                total = len(recs)
        else:
            total = 1
        done = sum(1 for r in recs if r.get("status") == "done")
        if not recs and artifact.is_file():
            done = total
        node = {"id": decl["id"], "title": decl.get("title", ""), "unit": decl["unit"],
                "kind": decl["id"],
                "parent": (decl.get("context_from") or [""])[0],
                "status": _aggregate_status(recs, artifact.is_file()),
                "progress": round(done / total * 100) if total else 0,
                "progress_detail": {"done": done, "total": total},
                "artifact_file": str(artifact) if artifact.is_file() else None,
                "prompt_sent": None, "response": None, "params_used": None,
                "gate_issues": [], "records": [], "children": []}
        latest = None
        for r in recs:
            node["records"].append({k: r.get(k) for k in
                                    ("unit_id", "unit_key", "status", "gate_issues",
                                     "artifact_file", "updated_at")})
            node["gate_issues"] = sorted(set(node["gate_issues"]) | set(r.get("gate_issues") or []))
            if latest is None or str(r.get("updated_at") or "") >= str(latest.get("updated_at") or ""):
                latest = r
        if latest:
            node["prompt_sent"] = latest.get("prompt_sent")
            node["response"] = latest.get("response")
            node["params_used"] = latest.get("params_used")
        nodes[decl["id"]] = node
    for decl in reg["submissions"]:                     # children 双向挂接（平铺 + 嵌套并存）
        ups = decl.get("context_from") or []
        parent = nodes.get(ups[0]) if ups else None
        if parent is not None:
            parent["children"].append(nodes[decl["id"]])
    return {"project": pid, "units": list(nodes.values())}
