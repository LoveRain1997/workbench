"""小说解析流水线：六阶段，全程 JSON（用户硬要求）。

阶段依赖链：大纲 → 角色 ↔ 美术 → 剧本 → 站位 → 分镜
每阶段 = system(角色约束) + user(上游产物+任务) + JSON 字段约定 → complete_json → 落盘。
产物：projects/<小说>/stage{n}_{slug}.json（唯一数据源，回填器也读它）。
"""

import json
import logging
import os
from pathlib import Path

from llm import client as llm_client
from robust import jobs

log = logging.getLogger("workbench.pipeline")

PROJECTS_DIR = Path(os.environ.get("WB_PROJECTS_DIR") or Path(__file__).parent.parent.parent / "projects")

STAGES = {
    1: ("outline", "大纲"),
    2: ("characters", "角色"),
    3: ("art", "美术"),
    4: ("script", "剧本"),
    5: ("staging", "站位"),
    6: ("storyboard", "分镜"),
}

# 每阶段的 LLM 三件套：system / 任务模板（{input}=本阶段输入或上游JSON）/ 字段约定
PROMPTS = {
    1: {
        "system": "你是小说大纲解析器。忠实解析给定文本，不创作、不改事实。只输出一个 JSON 对象。",
        "task": "解析以下小说文本为结构化大纲：\n\n{input}",
        "schema": ('{"title": str 作品名, "logline": str 一句话梗概, '
                   '"characters_hint": [str 出场人物名], '
                   '"chapters": [{"id": "c01", "title": str, "summary": str, "location": str}]}'),
    },
    2: {
        "system": "你是角色设定师。只依据大纲 JSON 提取/整理角色，不添加大纲不存在的人物。只输出一个 JSON 对象。",
        "task": "依据大纲 JSON 整理角色设定表：\n\n{input}",
        "schema": ('{"characters": [{"id": "ch01", "name": str, "age": str, "gender": str, '
                   '"appearance": str 外貌(供出图), "outfit": str 服装(供出图), '
                   '"personality": str, "first_chapter": str}]}'),
    },
    3: {
        "system": "你是美术设定师。依据角色表与大纲制定全局美术风格。只输出一个 JSON 对象。",
        "task": "依据以下大纲与角色 JSON 制定美术设定：\n\n{input}",
        "schema": ('{"style": str 全局画风, "palette": str 色彩倾向, '
                   '"scenes": [{"id": "sc01", "name": str 场景名, "description": str 场景描述(供出图), '
                   '"time": str, "weather": str}]}'),
    },
    4: {
        "system": "你是剧本编剧。依据大纲/角色/美术 JSON 写分场剧本，对白保留原作语气，不新增人物。只输出一个 JSON 对象。",
        "task": "依据以下上游 JSON 写分场剧本：\n\n{input}",
        "schema": ('{"episodes": [{"id": "ep01", "chapter": str, "location": str, '
                   '"dialog": [{"speaker": str, "line": str, "action": str}]}]}'),
    },
    5: {
        "system": "你是分镜站位师。依据剧本为每场设计镜头站位（俯视布局描述）。只输出一个 JSON 对象。",
        "task": "依据以下剧本 JSON 设计每场站位：\n\n{input}",
        "schema": ('{"stagings": [{"episode": "ep01", "shot": "S01", "shot_size": str 景别, '
                   '"camera": str 机位角度, "subjects": [{"who": str, "where": str 画面位置}], '
                   '"props": [str]}]}'),
    },
    6: {
        "system": ("你是分镜图提示词工程师。一次只处理一个镜头（最小单元），依据该镜站位与美术设定"
                   "写出图提示词。构图/景别/比例要贴合该镜叙事。只输出一个 JSON 对象。"),
        "task": "依据以下美术设定与本镜站位，生成本镜的分镜图参数：\n\n{input}",
        "schema": ('{"id": str 承接站位shot号, "episode": str, "shot": str, '
                   '"prompt": str 完整出图正向提示词(含景别构图光影), "negative": str, '
                   '"ratio": str 画面比例("16:9"|"9:16"|"1:1"|"4:3"|"2:3"), '
                   '"ref_character": str 角色id, "ref_scene": str 场景id}'),
    },
}

# 本阶段输入来自哪些上游阶段（拼 JSON 进 prompt）
UPSTREAM = {1: [], 2: [1], 3: [1, 2], 4: [1, 2, 3], 5: [4], 6: [3, 5]}


def project_dir(name: str) -> Path:
    d = PROJECTS_DIR / name
    d.mkdir(parents=True, exist_ok=True)
    return d


def artifact_path(name: str, n: int) -> Path:
    slug = STAGES[n][0]
    return project_dir(name) / f"stage{n}_{slug}.json"


def load_artifact(name: str, n: int) -> dict | None:
    p = artifact_path(name, n)
    if p.is_file():
        return json.loads(p.read_text(encoding="utf-8"))
    return None


def run_stage(name: str, n: int, provider: dict, *, input_text: str = "") -> dict:
    """执行阶段 n：拼上游产物 → LLM（全程 JSON）→ 校验 → 落盘。

    input_text 仅阶段 1 必填（小说原文）；2-6 阶段自动带上游 JSON，也可传补充说明。
    阶段 6 大量站位时自动分批（每批 ≤10）再合并，防 max_tokens 截断。
    """
    if n not in STAGES:
        raise ValueError(f"未知阶段 {n}（1-6）")
    spec = PROMPTS[n]

    if n == 1 and not input_text:
        raise ValueError("阶段 1（大纲）需要小说原文 input_text")

    # 阶段 6：站位多时先整批切小（截断救不回来，重试只是烧钱）
    if n == 6:
        result = _run_stage6_chunked(name, provider, spec, input_text)
        return _save(name, n, result)

    # 上游产物：缺则报错（阶段依赖是硬依赖，不允许带病执行）
    user = _upstream_user(name, n)
    if input_text:
        user += f"\n\n【补充输入】\n{input_text}"
    user = spec["task"].format(input=user or input_text)

    result = llm_client.complete_json(provider, spec["system"], user, schema_hint=spec["schema"])
    result = _validate(name, n, result)
    return _save(name, n, result)


def _validate(name: str, n: int, result: dict) -> dict:
    """阶段产物最小 schema 校验（可自动修复的当场修，修不了的留给回填/出图报错）。"""
    if n == 2:
        seen, fixed = {}, False
        for i, ch in enumerate(result.get("characters", []), 1):
            cid = ch.get("id")
            if not cid or cid in seen:      # 缺失/重复 → 按序重排 chNN
                old = cid or "(无)"
                ch["id"] = f"ch{i:02d}"
                log.warning("角色 id %s → 自动改 %s", old, ch["id"])
                fixed = True
            seen[ch["id"]] = ch
        if fixed:
            result["characters"] = list(seen.values())
    return result


def _save(name: str, n: int, result: dict) -> dict:
    path = artifact_path(name, n)
    path.write_text(json.dumps(result, ensure_ascii=False, indent=1), encoding="utf-8")
    log.info("阶段 %s(%s) 完成 → %s", n, STAGES[n][1], path)
    return {"stage": n, "slug": STAGES[n][0], "title": STAGES[n][1],
            "path": str(path), "result": result}


def _upstream_user(name: str, n: int) -> str:
    parts = []
    for up in UPSTREAM[n]:
        art = load_artifact(name, up)
        if art is None:
            raise ValueError(f"上游阶段 {up}（{STAGES[up][1]}）尚未执行，请先完成")
        parts.append(f"【{STAGES[up][1]} JSON】\n{json.dumps(art, ensure_ascii=False)}")
    return "\n\n".join(parts)


_CHUNK = 10


def _run_stage6_chunked(name: str, provider: dict, spec: dict, input_text: str) -> dict:
    """阶段 6：逐镜生成（最小单元，一段一段）。

    每镜独立一次 LLM 调用：提示词/比例/景别全部从该镜 JSON 提取；
    每镜完成即增量落盘（可断点续跑，长篇不炸）。
    """
    art5 = load_artifact(name, 5)
    if art5 is None:
        raise ValueError("上游阶段 5（站位）尚未执行，请先完成")
    stagings = art5.get("stagings", [])
    style = json.dumps(load_artifact(name, 3) or {}, ensure_ascii=False)

    path = artifact_path(name, 6)
    done = {}
    if path.is_file():   # 断点续跑：已生成的镜跳过
        try:
            for sb in json.loads(path.read_text(encoding="utf-8")).get("storyboards", []):
                done[sb.get("id")] = sb
        except json.JSONDecodeError:
            pass

    out = []
    total = len(stagings)
    for i, st in enumerate(stagings, 1):
        sid = st.get("shot") or f"S{i:02d}"
        if sid in done:
            out.append(done[sid])
            continue
        jobs.report(f"阶段6", "分镜", i, total, sid)   # 统一进度协议：分镜 x/y
        user = (f"【美术 JSON】\n{style}\n\n【本镜站位（第 {i}/{total} 镜，只生成本镜）】\n"
                f"{json.dumps(st, ensure_ascii=False)}")
        if input_text:
            user += f"\n\n【补充输入】\n{input_text}"
        user = spec["task"].format(input=user)
        sb = llm_client.complete_json(provider, spec["system"], user, schema_hint=spec["schema"])
        sb.setdefault("id", sid)
        sb.setdefault("shot", sid)
        out.append(sb)
        _save(name, 6, {"storyboards": out})   # 增量落盘
        log.info("分镜 %d/%d 完成：%s", i, total, sid)
    return {"storyboards": out}
