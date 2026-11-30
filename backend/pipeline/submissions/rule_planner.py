# -*- coding: utf-8 -*-
"""Storyboard Rule Planning —— 分镜提交内部的规则准备步骤（临时执行、持久检查点）。

外部仍是一个分镜 Job、一个场景级 Submission；本模块只在 Runner 组装分镜
Prompt 之前插入两个内部步骤：

    STEP 1 rule_planning : LLM 读「规则目录描述 + 本单元场景简报」，返回白名单规则 ID
    STEP 2 rule_assembly : 程序读取选中规则**全文**（三档合一的视觉文件按 H2 章节切片）、
                           补齐固定规则与依赖闭包，组装最终规则块

硬约束（与设计规格一一对应）：
- **固定规则不可被模型取消**；**程序拥有最终注入权**（视觉档位强制、依赖闭包补齐）；
- 模型只能选白名单 ID——不能写规则路径、不能给正则、不能生成偏移/证据 ID；
- 检查点持久化且**原子写入**；同一单元同一输入指纹命中即复用，不重复调用规划模型；
- 修复轮**不重新规划**——由 Runner 以「各单元选择的并集」传入同一份规则；
- Planner 的 Prompt/Response **不写入**正式 ``prompt_sent`` / ``response``；
  规划调用本身无正式产物，故其检查点停留在 submitting 态时允许重新规划（重发安全，
  生成调用没有这个豁免——那由现有单元 error 重跑语义 + 用户显式重试兜底）；
- 执行锁：同一 Job + unit 同时只允许一个执行者；崩溃残留锁可被抢占（Job 已终态时）。
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import time
from dataclasses import dataclass
from pathlib import Path

from robust import jobs as wb_jobs
from robust.errors import WorkbenchError

MANIFEST_DEFAULT = "storyboard_rules.json"
RUNTIME_DIRNAME = ".runtime"
CHECKPOINT_VERSION = 1
PLANNER_MAX_TOKENS = 2048
PLANNER_MAX_BEAT_CHARS = 2600      # 场景简报里节拍流预览的字符上限
_LOCK_STALE_SECONDS = 6 * 3600     # 兜底：锁残留超过 6 小时视为死锁残留（正常由 Job 终态判定）


# ---------------------------------------------------------------- manifest

def manifest_path(decl: dict) -> Path:
    name = str((decl.get("rule_planning") or {}).get("manifest") or MANIFEST_DEFAULT)
    return Path(__file__).parent / name


def load_manifest(decl: dict) -> dict:
    """读规则目录并做结构校验（文件缺失/ID 重复直接 CONFIG 报错，不静默跳过）。"""
    m = json.loads(manifest_path(decl).read_text(encoding="utf-8"))
    ids = [c["id"] for c in m.get("catalog", [])]
    if len(ids) != len(set(ids)):
        raise WorkbenchError("CONFIG", "规则目录存在重复 id")
    for c in m.get("catalog", []):
        if not _rule_file_exists(decl, c["file"]):
            raise WorkbenchError("CONFIG", f"规则目录引用的文件不存在：{c['file']}（id={c['id']}）")
    for f in m.get("fixed", []):
        if not _rule_file_exists(decl, f):
            raise WorkbenchError("CONFIG", f"固定规则文件不存在：{f}")
    declared = set(decl.get("rules", []))
    for f in list(m.get("fixed", [])) + [c["file"] for c in m.get("catalog", [])]:
        if f not in declared:
            raise WorkbenchError("CONFIG", f"目录中的 {f} 不在该提交的 decl.rules 里（目录与声明必须同源）")
    return m


def _rule_file_exists(decl: dict, rule: str) -> bool:
    from pipeline.submissions import runner as _runner
    try:
        return bool(_runner.read_rules_text(decl, rule))
    except Exception:  # noqa: BLE001 —— 路径不存在/读失败统一视为缺失
        return False


# ---------------------------------------------------------------- 档位切片

def slice_sections(text: str, tier: str, tier_map: dict) -> str:
    """三档合一文件按 H2 章节切片：H1 总则 + _common 章节 + 对应档位章节。

    不摘要、不改写——只按文件自身的小节边界取原文。
    没有任何 H2、或档位前缀一个都没命中时返回**全文**（防御：切片失败宁可多带）。
    """
    prefixes = list(tier_map.get("_common", [])) + list(tier_map.get(tier, []))
    if not prefixes:
        return text
    marker = "\n## "
    head, sep, rest = text.partition(marker)
    if not sep:
        return text                                   # 无 H2 → 整篇
    blocks = [sep + b for b in rest.split(marker)]
    picked = [b for b in blocks if any(b.lstrip().startswith(p) for p in prefixes)]
    if not picked:
        return text
    return head + "\n" + "\n".join(picked)


def effective_tier(reg: dict, root: Path, manifest: dict) -> str:
    """视觉档位：project.json.visual_tier 优先，registry 目录默认兜底。"""
    pj = {}
    try:
        pj = json.loads((root / "project.json").read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        pass
    tier = str(pj.get("visual_tier") or "").strip()
    if not tier:
        tier = str((reg.get("defaults") or {}).get("visual_tier")
                   or manifest.get("default_tier") or "3dcg")
    return tier


# ---------------------------------------------------------------- 场景简报

def scene_brief(unit: dict) -> str:
    """把单元场景信息压成规划器可判断的简报（只描述拍什么，不贴全文）。"""
    sc = unit.get("scriptScene") or {}
    flow = sc.get("flow") or []
    speakers, n_line, n_action = [], 0, 0
    previews: list[str] = []
    for b in flow:
        if not isinstance(b, dict):
            continue
        if b.get("line") is not None:
            n_line += 1
            spk = str(b.get("speaker") or "?")
            if spk not in speakers:
                speakers.append(spk)
            previews.append(f"{spk}「{str(b['line'])[:38]}」")
        elif b.get("action") is not None:
            n_action += 1
            previews.append(str(b["action"])[:46])
    brief = [
        f"场景：{unit.get('_key', '')}（sceneId={unit.get('sceneId')}）",
        f"光线：{unit.get('lighting') or '未标注'}",
        f"角色：{'、'.join(map(str, unit.get('characters') or [])) or '未标注'}",
        f"道具：{'、'.join(map(str, unit.get('props') or [])) or '无'}",
        f"节拍：共 {len(flow)} 拍（台词 {n_line} / 动作 {n_action}）",
        f"说话人：{'、'.join(speakers) or '无对白'}",
        "节拍流预览（截断）：",
    ]
    body = ""
    for p in previews:
        line = f"- {p}"
        if len(body) + len(line) > PLANNER_MAX_BEAT_CHARS:
            body += f"- ……（其余 {len(previews) - body.count(chr(10)) - 1} 拍略）\n"
            break
        body += line + "\n"
    brief.append(body.rstrip() or "（无节拍）")
    return "\n".join(brief)


# ---------------------------------------------------------------- 提示词

PLANNER_SYSTEM = """\
你是「分镜规则调度员」。你的任务只有一件事：**根据当前场景的拍摄需求，从规则目录里挑选本次分镜生成需要遵守的专业规则**。

## 你要回答的
- 该场景涉及哪些表演要求（对白/情绪特写/动作链）
- 是否涉及特定场景类型（打斗/追逐/挽留等）
- 是否涉及视觉特效
- 是否需要审美参考

## 你不要做的
- **不写规则内容、不改写规则**——你只能从目录里选 id，规则全文由程序注入
- **不输出文件路径、正则、偏移量、证据 ID**
- **不划定分析单元、不生成分镜**——那是下游的事

## 选择纪律
- 拿不准的宁可不选（固定规则和视觉档位规则不受你的选择影响，程序强制注入）
- 每个排除的条目给一句话理由
- 只输出一个 JSON 对象：
{"selected_rule_ids": ["acting.dialogue"], "excluded_modules": [{"id": "vfx.design", "reason": "本场景无特效"}]}
"""


def build_planner_prompt(manifest: dict, unit: dict, tier: str) -> tuple[str, str]:
    """规则目录描述 + 场景简报。**只给描述与形状，不给坐标/路径/全文**。"""
    parts = ["## 规则目录（只能从这里选 id）"]
    for c in manifest.get("catalog", []):
        parts.append(f"- {c['id']}：{c['description']}")
        if c.get("depends_on"):
            parts.append(f"  （依赖：{'、'.join(c['depends_on'])}——选它则依赖自动带上）")
    parts.append("")
    parts.append("## 固定规则（必载，无需选择）")
    parts.append("、".join(Path(f).name for f in manifest.get("fixed", [])))
    parts.append("")
    parts.append(f"## 本单元场景简报（视觉档位={tier}，档位规则由程序强制注入）")
    parts.append(scene_brief(unit))
    parts.append("")
    parts.append("## 要求")
    parts.append("从目录里挑出本场景真正需要的规则 id；排除的给理由。只输出一个 JSON 对象。")
    return PLANNER_SYSTEM, "\n".join(parts)


# ---------------------------------------------------------------- 检查点 / 锁

def _runtime_dir(root: Path, sub_id: str, unit_key: str) -> Path:
    return root / "submissions" / RUNTIME_DIRNAME / sub_id / unit_key


def _atomic_write(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, path)                                # 原子发布


def _load_checkpoint(root: Path, sub_id: str, unit_key: str) -> dict | None:
    try:
        return json.loads((_runtime_dir(root, sub_id, unit_key) / "checkpoint.json")
                          .read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None


def _acquire_lock(root: Path, sub_id: str, unit_key: str) -> Path:
    """Job+unit 维度执行锁。已持锁的 Job 仍在运行 → BUSY；否则（崩溃残留/已终态）抢占。"""
    lock = _runtime_dir(root, sub_id, unit_key) / ".lock"
    lock.parent.mkdir(parents=True, exist_ok=True)
    job = wb_jobs.current_job() or {}
    mine = {"job_id": job.get("jobId"), "task_id": job.get("taskId"),
            "acquired_at": time.strftime("%Y-%m-%d %H:%M:%S")}
    payload = json.dumps(mine, ensure_ascii=False)
    try:
        with open(lock, "x", encoding="utf-8") as fh:    # 'x' 独占创建：已存在即 FileExistsError
            fh.write(payload)
        return lock
    except FileExistsError:
        pass
    # 锁已存在：判定持有者是否还活着
    try:
        holder = json.loads(lock.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        holder = {}
    held_job = str(holder.get("job_id") or "")
    alive = False
    if held_job:
        snap = wb_jobs.get(held_job)
        alive = bool(snap) and snap.get("status") == "running" and held_job != job.get("jobId")
    if not alive:
        lock.write_text(payload, encoding="utf-8")       # 崩溃残留 / 已终态 → 抢占
        return lock
    raise WorkbenchError(
        "BUSY", f"单元 {unit_key} 正在被任务 {holder.get('task_id')}（{held_job}）执行，"
                f"请等它结束后再操作；若确认已卡死，重启后端即可解除残留锁。")


def _release_lock(lock: Path, sub_id: str, unit_key: str) -> None:
    try:
        job = wb_jobs.current_job() or {}
        if lock.exists():
            holder = json.loads(lock.read_text(encoding="utf-8"))
            if str(holder.get("job_id") or "") == str(job.get("jobId") or ""):
                lock.unlink()
    except (OSError, json.JSONDecodeError):
        try:
            lock.unlink()
        except OSError:
            pass


# ---------------------------------------------------------------- 主流程

@dataclass
class PlanResult:
    rules_block: str            # 组装好的规则全文块（含切片）——直接喂 _build_prompt / 修复轮
    files: list[str]            # 最终注入的规则文件（保序：fixed → 目录序）
    audit: dict                 # 轻量审计（写进单元记录 rule_plan 字段）
    reused: bool = False        # 是否复用了已保存的选择结果
    lock_path: Path | None = None


_MD_LINK_RE = re.compile(r"\[([^\]\n]*)\]\([^)\n]*\)")
_FRONTMATTER_RE = re.compile(r"\A---[ \t]*\r?\n.*?\r?\n---[ \t]*\r?\n?", re.DOTALL)


def clean_for_injection(text: str) -> str:
    """注入前确定性清洗（2026-11-27 用户定调：目录引用由代码/配置决定，LLM 无法据此获取）。

    ① 剥 YAML frontmatter（description/file_names 等是给人和技能加载器看的元数据）；
    ② markdown 链接 ``[label](path)`` → ``label``——正文提到的文件若真需要注入，
       由清单 fixed/catalog/depends_on 在代码层决定，链接路径对模型是死引用纯噪音。
    确定性、无 LLM；对不含上述构造的文件是恒等变换（不影响指纹）。"""
    text = _FRONTMATTER_RE.sub("", text)
    text = _MD_LINK_RE.sub(r"\1", text)
    return text.strip()


def assemble_block(decl: dict, manifest: dict, files: list[str], tier: str) -> str:
    """按文件清单组装规则全文块；三档合一文件按档位切片。"""
    from pipeline.submissions import runner as _runner
    parts: list[str] = []
    for f in files:
        text = _runner.read_rules_text(decl, f)
        tm = (manifest.get("tier_files") or {}).get(f)
        if tm:
            text = slice_sections(text, tier, tm)
        text = clean_for_injection(text)
        parts.append(text)
    return "\n\n---\n\n".join(parts)


def plan_for_unit(decl: dict, reg: dict, root: Path, unit: dict, provider: dict,
                  effective: dict, *, caller=None, force: bool = False) -> PlanResult:
    """单个分镜单元的规则规划 + 组装（含检查点与执行锁）。

    ``caller(system, user) -> dict``：模型调用回调；None 时用 gateway 真调
    （同一模型档案，规格 §一.6：不允许静默切换模型）。
    """
    sub_id = decl["id"]
    unit_key = str(unit.get("_key") or unit.get("sceneIndex") or "")
    manifest = load_manifest(decl)
    tier = effective_tier(reg, root, manifest)
    system, user = build_planner_prompt(manifest, unit, tier)
    model_id = f"{provider.get('id')}/{provider.get('model')}"
    fingerprint_src = f"{manifest['version']}|{manifest['planner_prompt_version']}|" \
                      f"{model_id}|{tier}|{system}\n---\n{user}"
    plan_key = "PLAN_" + hashlib.sha256(fingerprint_src.encode("utf-8")).hexdigest()[:16]

    lock = _acquire_lock(root, sub_id, unit_key)
    try:
        cp = _load_checkpoint(root, sub_id, unit_key)
        saved = (cp or {}).get("rule_plan") or {}
        if (not force and cp and cp.get("checkpoint_version") == CHECKPOINT_VERSION
                and saved.get("key") == plan_key and saved.get("final_files")):
            wb_jobs.logline(f"[{sub_id}] 单元 {unit_key} 规则规划命中检查点"
                            f"（复用 {len(saved['final_files'])} 份规则，0 次规划调用）")
            block = assemble_block(decl, manifest, saved["final_files"], tier)
            return PlanResult(rules_block=block, files=list(saved["final_files"]),
                              audit=dict(saved), reused=True, lock_path=lock)
        if cp and saved.get("key") and saved["key"] != plan_key:
            wb_jobs.logline(f"[{sub_id}] 单元 {unit_key} 输入指纹已变化（场景/目录/模型），重新规划规则")

        wb_jobs.report(sub_id, "规则规划", 1, 2, f"{unit_key} · 目录 {len(manifest['catalog'])} 条")
        wb_jobs.logline(f"[{sub_id}] [规则规划] 单元 {unit_key}：目录 {len(manifest['catalog'])} 条"
                        f" + 固定 {len(manifest['fixed'])} 篇，档位 {tier}")
        _atomic_write(_runtime_dir(root, sub_id, unit_key) / "checkpoint.json", {
            "checkpoint_version": CHECKPOINT_VERSION,
            "job_id": (wb_jobs.current_job() or {}).get("jobId"),
            "task_id": (wb_jobs.current_job() or {}).get("taskId"),
            "stage": sub_id, "unit_key": unit_key, "step": "planning_submitting",
            "rule_plan_key": plan_key, "tier": tier,
            "generation": {"status": "not_started", "attempt": 0},
        })
        try:
            if caller is None:
                from glue import gateway
                sel = gateway.llm_complete(
                    provider, system, user, max_tokens=PLANNER_MAX_TOKENS,
                    root=root, target=f"rule_plan:{sub_id}:{unit_key}",
                    role="rule_planner", operation="rule_planning")
            else:
                sel = caller(system, user)
        except Exception:
            cp2 = _load_checkpoint(root, sub_id, unit_key) or {}
            cp2["step"] = "planning_failed"
            cp2["failed_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
            _atomic_write(_runtime_dir(root, sub_id, unit_key) / "checkpoint.json", cp2)
            raise
        chosen, excluded, warnings = _resolve_selection(manifest, sel)
        files, added = _close_deps(manifest, chosen)

        wb_jobs.report(sub_id, "规则组装", 2, 2,
                       f"{unit_key} · 固定 {len(manifest['fixed'])} + 选择 {len(chosen)}"
                       f" + 补齐 {len(added)}")
        block = assemble_block(decl, manifest, files, tier)
        audit = {
            "key": plan_key,
            "tier": tier,
            "llm_selected": chosen,
            "excluded": excluded,
            "program_added": added,          # 依赖闭包补齐（fixed/档位不记——它们必在）
            "final_files": files,
            "warnings": warnings,
            "model": model_id,
            "planned_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        }
        _atomic_write(_runtime_dir(root, sub_id, unit_key) / "checkpoint.json", {
            "checkpoint_version": CHECKPOINT_VERSION,
            "job_id": (wb_jobs.current_job() or {}).get("jobId"),
            "task_id": (wb_jobs.current_job() or {}).get("taskId"),
            "stage": sub_id, "unit_key": unit_key, "step": "rule_plan_completed",
            "rule_plan": audit,
            "generation": {"status": "not_started", "attempt": 0},
            "gate": {"status": "not_started", "repair_round": 0},
        })
        wb_jobs.logline(f"[{sub_id}] [规则规划] 单元 {unit_key} 完成：选择 {chosen or '无'}"
                        f"{('，补齐 ' + '、'.join(added)) if added else ''}"
                        f"{('，排除 ' + '、'.join(e['id'] for e in excluded)) if excluded else ''}"
                        f" → 注入 {len(files)} 份 / {len(block)} 字")
        return PlanResult(rules_block=block, files=files, audit=audit, lock_path=lock)
    finally:
        pass                                     # 锁由 Runner 在单元结束后统一释放


def release_unit_lock(root: Path, sub_id: str, unit_key: str) -> None:
    lock = _runtime_dir(root, sub_id, unit_key) / ".lock"
    _release_lock(lock, sub_id, unit_key)


def cleanup_runtime(root: Path, sub_id: str) -> None:
    """整提交成功后清理临时检查点（正式记录里的 rule_plan 审计字段保留）。"""
    import shutil
    shutil.rmtree(root / "submissions" / RUNTIME_DIRNAME / sub_id, ignore_errors=True)


def _resolve_selection(manifest: dict, sel) -> tuple[list[str], list[dict], list[str]]:
    """白名单校验：未知名丢弃并告警；输出结构异常统一报 LLM_FORMAT。"""
    if isinstance(sel, list):
        sel = {"selected_rule_ids": sel}
    if not isinstance(sel, dict):
        raise WorkbenchError("LLM_FORMAT", f"规则规划输出不是 JSON 对象：{type(sel).__name__}")
    known = {c["id"] for c in manifest.get("catalog", [])}
    raw = sel.get("selected_rule_ids") or []
    if not isinstance(raw, list):
        raise WorkbenchError("LLM_FORMAT", "selected_rule_ids 必须是数组")
    chosen: list[str] = []
    warnings: list[str] = []
    for rid in raw:
        rid = str(rid).strip()
        if not rid:
            continue
        if rid in known:
            if rid not in chosen:
                chosen.append(rid)
        else:
            warnings.append(f"模型返回了目录外规则 id「{rid}」，已丢弃")
            wb_jobs.logline(f"[规则规划] ⚠ {warnings[-1]}")
    excluded = []
    for e in (sel.get("excluded_modules") or []):
        if isinstance(e, dict) and str(e.get("id") or "") in known:
            excluded.append({"id": str(e["id"]), "reason": str(e.get("reason") or "")[:120]})
    return chosen, excluded, warnings


def _close_deps(manifest: dict, chosen: list[str]) -> tuple[list[str], list[str]]:
    """确定性补齐：fixed 必在 + 依赖闭包（级联）+ 档位规则强制。

    返回 (最终文件序, 程序补齐的 id)。fixed 恒在首位，目录条目按目录序落位，
    档位规则（visual.*）无论如何都注入——程序拥有最终注入权。
    """
    final: list[str] = list(manifest.get("fixed", []))
    added: list[str] = []
    selected: set[str] = set(chosen)
    # 依赖闭包（可能级联：dep 还有 dep）——迭代到不动点
    by_id = {c["id"]: c for c in manifest.get("catalog", [])}
    changed = True
    while changed:
        changed = False
        for c in manifest.get("catalog", []):
            if c["id"] in selected:
                for dep in c.get("depends_on") or []:
                    if dep not in selected and dep in by_id:
                        selected.add(dep)
                        added.append(dep)
                        wb_jobs.logline(f"[规则规划] 依赖补齐：{c['id']} → {dep}")
                        changed = True
    for c in manifest.get("catalog", []):
        if c["id"] in selected and c["file"] not in final:
            final.append(c["file"])
    for c in manifest.get("catalog", []):        # 档位规则强制注入
        if c["id"].startswith("visual.") and c["file"] not in final:
            final.append(c["file"])
            added.append(c["id"])
    return final, added
