# -*- coding: utf-8 -*-
"""项目参考图角色归类（通用声明层 · 单一权威源）。

借鉴通用导演方法论（参考图先分类再使用），三类角色：

- fully_preserved（默认）：身份/环境权威——进 Picture 注入并建 Subject 锚定（现状行为，
  人物/场景设定图无需声明）。
- attribute_transfer：风格参考——只转摄影/调色/光比/质感/氛围等**处理方式**，
  禁止转任何可辨认内容（人脸/发型/服装/物件/建筑/构图/动作）。进 Picture 注入（排在
  人物之后），Subject 定义为 style-only 段、retention 标 attribute_transfer。
- extraction_only：构图/动作参考——只抽机位/景别/画幅占比/左右位/景深层级/视线与动作
  几何等**文字约束**进 detailed_description；不进 Picture 注入集、不建 Subject、不出现在
  参考声明行（防止其人脸/服装/场景与目标身份参考竞争，导致串脸串景）。

声明文件：项目根 reference-roles.json（可选；不存在 = 全部默认 fully_preserved，
存量项目零影响）。格式：

  {"roles": [
    {"file": "images/reference/comp-01.png", "role": "extraction_only",
     "note": "composition: medium shot, subject on left third line, foreground occlusion..."},
    {"file": "images/reference/style-01.png", "role": "attribute_transfer"}
  ]}

file 支持项目相对路径（与契约 image.file 同口径）或绝对路径；只收现存文件。
消费方（必须同源）：storyboard_fix._build_h3_prompt（程序拼装）/
submissions.runner（h3_prompt 单元任务）/ h3prompt.program_gate（门重建）/
h3plan.seg_to_shot（张量注入）——Picture/Subject 编号统一由 attach_style_slots 续排。
"""

import json
import logging
from pathlib import Path

log = logging.getLogger("workbench.pipeline.ref_roles")

ROLES_FILE = "reference-roles.json"
VALID_ROLES = ("fully_preserved", "attribute_transfer", "extraction_only")


def load_roles(root: str | Path) -> list[dict]:
    """读声明文件（缺/坏 → 空列表；非法 role 的条目忽略并留痕）。"""
    p = Path(root) / ROLES_FILE
    if not p.is_file():
        return []
    try:
        doc = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as e:
        log.warning("reference-roles.json 解析失败，忽略全部声明：%s", e)
        return []
    roles = doc.get("roles") if isinstance(doc, dict) else doc
    out = []
    for r in roles or []:
        if not isinstance(r, dict):
            continue
        role = str(r.get("role") or "").strip()
        if role not in VALID_ROLES or role == "fully_preserved":
            if role and role != "fully_preserved":
                log.warning("reference-roles.json 非法角色 %r（条目忽略）：%s", role, r.get("file"))
            continue
        out.append({"file": str(r.get("file") or "").strip().replace("\\", "/"),
                    "role": role, "note": str(r.get("note") or "").strip()})
    return out


def _resolve(root: Path, file: str) -> Path | None:
    """声明路径 → 现存文件（项目相对优先，兼容绝对路径）。"""
    if not file:
        return None
    cands = [root / file, Path(file)]
    for c in cands:
        try:
            if c.is_file():
                return c
        except OSError:
            continue
    return None


def extra_refs(root: str | Path) -> dict:
    """归类结果：{"style": [{file,name,note}], "extract": [{file,name,note}]}（只收现存文件）。"""
    r = Path(root)
    style, extract = [], []
    for item in load_roles(r):
        hit = _resolve(r, item["file"])
        if hit is None:
            log.warning("参考声明文件不存在，忽略：%s", item["file"])
            continue
        row = {"file": str(hit), "name": hit.stem, "note": item["note"]}
        (style if item["role"] == "attribute_transfer" else extract).append(row)
    return {"style": style, "extract": extract}


def attach_style_slots(slots_doc: dict, root: str | Path) -> dict:
    """把 attribute_transfer 槽位追加进 Subject Slots（原地修改并返回同一 doc）。

    编号续排：Picture = 现存非空槽位之后连续编号（grid 重排已在前面完成——本函数
    只追加不重排，天然落在注入序列末尾，与 h3video 张量顺序一致）；
    Subject = 现有 scene/char 最大编号之后连续（style 不占说话人 Sx，speaks 恒 False）。
    """
    style = extra_refs(root).get("style") or []
    if not style:
        return slots_doc
    slots = slots_doc.setdefault("slots", [])
    pic = max([s["picture"] for s in slots if s.get("picture")] or [0])
    subj = max([s["subject"] for s in slots if s.get("subject")] or [1])
    for row in style:
        pic += 1
        subj += 1
        slots.append({"subject": subj, "kind": "style", "name": row["name"],
                      "picture": pic, "file": row["file"], "has_image": True,
                      "speaks": False, "undeclared": False})
        slots_doc["ref2v"] = True
    return slots_doc


def style_names_of(slots_doc: dict) -> list[str]:
    """slots 里的 style 槽位名序列（供参考声明行，顺序=Picture 注入序）。"""
    return [s["name"] for s in (slots_doc.get("slots") or []) if s.get("kind") == "style"]


def extract_notes(root: str | Path) -> list[str]:
    """extraction_only 的文字约束（供 h3_prompt 单元 referenceNotes——LLM 只写进
    detailed_description，禁止为其建 Subject / Picture）。"""
    return [row["note"] for row in extra_refs(root).get("extract", []) if row.get("note")]


def forbidden_stems(root: str | Path) -> list[str]:
    """extraction_only 文件 stem（门校验：这些名字不得出现在提示词里）。"""
    return [row["name"] for row in extra_refs(root).get("extract", []) if row.get("name")]
