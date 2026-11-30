# -*- coding: utf-8 -*-
"""Prompt 模板存储（改造方案 §0.1-4：另存为模板 = 与「本次使用」「保存为默认」并列的第三个动作）。

- 模板不改变资产默认值，也不写回契约 JSON——只存可复用文本
- 项目级：projects/<pid>/work/generation/templates.json（跟随项目，随导出/导入走不了也无所谓）
- 全局级：backend/data/prompt_templates.json（跨项目复用）
- 作用域由调用方选（scope=project|global）
"""

from __future__ import annotations

import json
import time
import uuid
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
GLOBAL_FILE = BACKEND / "data" / "prompt_templates.json"


def _file(root: Path | None, scope: str) -> Path:
    if scope == "global":
        GLOBAL_FILE.parent.mkdir(parents=True, exist_ok=True)
        return GLOBAL_FILE
    d = root / "work" / "generation"
    d.mkdir(parents=True, exist_ok=True)
    return d / "templates.json"


def _read(p: Path) -> list[dict]:
    try:
        d = json.loads(p.read_text(encoding="utf-8"))
        return d if isinstance(d, list) else []
    except (OSError, json.JSONDecodeError):
        return []


def _write(p: Path, rows: list[dict]) -> None:
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(rows, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(p)


def list_templates(root: Path | None, scope: str = "project", task_type: str | None = None) -> list[dict]:
    rows = _read(_file(root, scope))
    if task_type:
        rows = [r for r in rows if r.get("task_type") == task_type]
    return sorted(rows, key=lambda r: r.get("created_at") or "", reverse=True)


def save_template(root: Path | None, scope: str, *, name: str, body: str,
                  task_type: str = "", task_role: str = "", note: str = "") -> dict:
    if not name.strip():
        raise ValueError("模板名不能为空")
    if not body.strip():
        raise ValueError("模板内容不能为空")
    p = _file(root, scope)
    rows = _read(p)
    row = {"id": f"tpl-{time.strftime('%Y%m%d-%H%M%S')}-{uuid.uuid4().hex[:5]}",
           "name": name.strip(), "body": body, "task_type": task_type,
           "task_role": task_role, "note": note,
           "scope": scope, "created_at": time.strftime("%Y-%m-%d %H:%M:%S")}
    rows.append(row)
    _write(p, rows)
    return row


def delete_template(root: Path | None, scope: str, template_id: str) -> bool:
    p = _file(root, scope)
    rows = _read(p)
    keep = [r for r in rows if r.get("id") != template_id]
    if len(keep) == len(rows):
        return False
    _write(p, keep)
    return True
