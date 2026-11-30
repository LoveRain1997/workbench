# -*- coding: utf-8 -*-
"""shuohao 固化管线 orchestrator（用户定调：流程=代码，产物不稳定=AI 现场发挥结构所致）。

三层分工：
- skill .mjs 脚本（node 直调，selftest 锁行为）：拆分/骨架/归并/校验/质量门/报告/导出——结构说了算
- Python 本层：批次拆分、brief 生成、断点续跑、批次合并、validate→修复循环、命令编排
- LLM：只在 JSON 契约内填内容；prompt = skill pass 文档原文 + 契约 + 上游数据（零漂移）

每个 AI 步骤：填内容 → 脚本 validate → 违规 stderr 喂回修复（≤2 轮）→ 过门才落盘。
"""

import json
import logging
import subprocess
import sys
from pathlib import Path

from llm import client as llm_client
from robust import jobs

log = logging.getLogger("workbench.shuohao")

SKILLS_ROOT = Path(r"C:\Users\Administrator\.zcode\skills\shuohao-skills\skills")

SKILL_SCRIPTS = {
    "outline": "novel-outline/scripts/novel-outline.mjs",
    "characters": "novel-characters/scripts/novel-characters.mjs",
    "art": "novel-art/scripts/novel-art.mjs",
    "script": "novel-script/scripts/novel-script.mjs",
    "staging": "novel-staging/scripts/novel-staging.mjs",
    "storyboard": "novel-storyboard/scripts/novel-storyboard.mjs",
}


class GateError(Exception):
    """质量门未过（携带违规明细，喂回修复循环）。"""

    def __init__(self, skill: str, output: str):
        self.skill = skill
        self.output = output
        super().__init__(f"{skill} 质量门未过")



# 无控制台的父进程（重启拉起的后端）下，子进程默认会新建可见控制台 = 黑窗闪现（2026-11-28 实证）。
# 统一经此封装：CREATE_NO_WINDOW（Windows）；非 Windows 无此概念。
_NOWIN = 0x08000000 if sys.platform == "win32" else 0


def _run_nowin(cmd, **kw):
    kw.setdefault("creationflags", _NOWIN)
    return subprocess.run(cmd, **kw)

def node_call(skill: str, *args, timeout: int = 300) -> str:
    """node 直调 skill 脚本；exit 1 = 门未过（抛 GateError，stdout/stderr 都带回去）。"""
    script = SKILLS_ROOT / SKILL_SCRIPTS[skill]
    proc = _run_nowin(["node", str(script), *[str(a) for a in args]],
                          capture_output=True, text=True, encoding="utf-8",
                          errors="replace", timeout=timeout)
    out = (proc.stdout or "") + (proc.stderr or "")
    if proc.returncode != 0:
        raise GateError(skill, out[-4000:])
    return proc.stdout


def validate(skill: str, *args) -> list[str]:
    """跑 validate/checkup，返回违规列表（过了 = []）。

    stderr 噪音过滤（2026-11-30）：node 运行时的 UNDICI/trace-warnings 警告会混进
    GateError.output——它们不是违规，混进错误报告会误导外部 AI 修错方向。"""
    jobs.note(f"脚本校验：{skill}")
    _NOISE = ("(node:", "trace-warnings", "UNDICI", "EnvHttpProxyAgent")
    try:
        node_call(skill, *args)
        return []
    except GateError as e:
        return [ln.strip() for ln in e.output.splitlines() if ln.strip()
                and not any(n in ln for n in _NOISE)][-30:]


def read_pass(skill: str, name: str) -> str:
    """读规则文档原文（AI 的规则来源，零转述零漂移）。

    解析顺序：
    1. backend/pipeline/rules/<name>（自定义规则目录：director-assistant/moss-prompt-studio 等）
    2. SKILLS_ROOT/<name>（跨 skill 引用，如 novel-script/references/script-pass.md）
    3. SKILLS_ROOT/<当前skill>/references/<name>（同 skill 引用，兜底）
    """
    rules_base = Path(__file__).parent / "rules"
    # 1) 自定义规则目录优先
    p = rules_base / name
    if p.is_file():
        return p.read_text(encoding="utf-8")
    # 2) 跨 skill 引用（路径含 / 说明带了 skill 前缀）
    if "/" in name:
        p = SKILLS_ROOT / name
        if p.is_file():
            return p.read_text(encoding="utf-8")
    # 3) 同 skill references 兜底
    p = SKILLS_ROOT / SKILL_SCRIPTS[skill].split("/")[0] / "references" / name
    return p.read_text(encoding="utf-8")


def as_list(obj, prefer=("episodes", "items", "scenes", "characters")) -> list:
    """json mode 只回对象：裸数组契约的批次从包裹对象里解出列表。"""
    if isinstance(obj, list):
        return obj
    if isinstance(obj, dict):
        for k in prefer:
            if isinstance(obj.get(k), list):
                return obj[k]
        for v in obj.values():
            if isinstance(v, list):
                return v
    raise ValueError(f"期望数组，LLM 返回 {type(obj).__name__}：{str(obj)[:200]}")


def fill(provider: dict, skill: str, passes: list[str], data: str,
         contract: str = "", *, max_tokens: int | None = None) -> dict:
    """LLM 填内容：prompt = pass 文档原文拼接 + 契约 + 上游数据。全程 JSON。"""
    jobs.note(f"AI 填充中：{passes[-1]}")   # 长调用心跳（不动 x/y）
    rules = "\n\n---\n\n".join(read_pass(skill, p) for p in passes)
    user = (f"【规则（必须逐条遵守，来自 skill 原文）】\n{rules}\n\n"
            f"【输出 JSON 契约】\n{contract}\n\n"
            f"【上游数据（唯一事实来源，缺什么按规则标注缺失，禁止编造）】\n{data}\n\n"
            "只输出一个 JSON 对象。")
    return llm_client.complete_json(provider, "你是这条固化流水线的内容引擎。严格遵守规则文档。只输出 JSON。",
                                    user, max_tokens=max_tokens)


def repair_loop(provider: dict, skill: str, obj: dict, validate_args: list[str],
                save_to: Path, *, max_rounds: int = 2, original_context: str = "",
                rules: list[str] | None = None) -> dict:
    """落盘前修复循环：validate → 违规喂回 LLM 修 → 再 validate。全过才写盘。

    validate_args 里用 "{file}" 占位候选文件路径（修复中的 JSON 先写盘校验，全过才 replace 到位）。
    original_context / rules：修复轮必须带全原始四件套（小说/上游 JSON + 规则原文）——
    否则模型看不到事实来源，会靠发明来补违规（道具/光照反复违规的根因）。
    """
    cur = obj
    rules_txt = ("\n\n【规则（修复时同样必须遵守）】\n"
                 + "\n\n---\n\n".join(read_pass(skill, p) for p in (rules or []))) if rules else ""
    ctx = (f"\n\n【原始上下文（事实来源，修复不得与此矛盾）】\n{original_context}" if original_context else "")
    for round_no in range(max_rounds + 1):
        jobs.report(skill, "质量门", round_no + 1, max_rounds + 1,
                    f"第 {round_no + 1}/{max_rounds + 1} 轮校验")
        tmp = save_to.with_suffix(".candidate.json")
        tmp.write_text(json.dumps(cur, ensure_ascii=False, indent=1), encoding="utf-8")
        args = [tmp if a == "{file}" else a for a in validate_args]
        issues = validate(skill, *args)
        if not issues:
            tmp.replace(save_to)
            return cur
        if round_no == max_rounds:
            log.error("%s 质量门 %d 轮修复后仍未过：\n%s", skill, max_rounds, "\n".join(issues))
            tmp.unlink(missing_ok=True)
            raise GateError(skill, "\n".join(issues))
        log.warning("%s 第 %d 轮修复：%d 条违规：\n%s", skill, round_no + 1, len(issues),
                    "\n".join(issues[:6]))
        jobs.note(f"第 {round_no + 1} 轮修复中：{len(issues)} 条违规喂回 LLM")
        # RATE_LIMIT：额度用完，修复轮也不可能过——立即停止
        if any("RATE_LIMIT" in i or "额度" in i for i in issues):
            log.error("%s 额度耗尽，停止修复循环", skill)
            raise GateError(skill, "\n".join(issues))
        fixed = llm_client.complete_json(
            provider, "你是 JSON 修复器。对照原始上下文与规则只修复列出的违规——"
                      "保留其余内容原样，不得删字段绕过检查，不得发明上下文中不存在的道具/光照/人物。"
                      "只输出修复后的完整 JSON 对象，不要解释。",
            f"当前 JSON：\n{json.dumps(cur, ensure_ascii=False)}\n\n"
            f"校验违规（必须全部修复）：\n" + "\n".join(issues) + rules_txt + ctx,
            max_tokens=max(8192, min(131072, len(json.dumps(cur, ensure_ascii=False)) * 2)),
            operation="repair")       # 修复输出 ≈ 被修复对象原样返回：按其规模给预算（Rev.1.0 §6.3）
        cur = fixed
    raise GateError(skill, "unreachable")
