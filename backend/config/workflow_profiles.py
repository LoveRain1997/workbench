# -*- coding: utf-8 -*-
"""工作流档案（2026-12-01「多工作流命名 + 通用默认 + 生成级切换」）。

每个 kind（video / image）一组档案：
- builtin：内嵌冻结图（video=官方长视频 graph_plan.json；image=精准Sigma文生图）；
- custom：设置页导入的自定义 API 工作流（video=极速视频 DWD，custom-workflows/{kind}.json）。

默认档案（设置页选的那个=通用默认）存 config/workflow-defaults.json；
生成时请求级 video_workflow 覆盖 > 项目出生设定 resolution.video_workflow > 全局默认。
"""

from __future__ import annotations

import json
import os
from pathlib import Path

BACKEND_ROOT = Path(__file__).resolve().parents[1]
WORKBENCH_ROOT = BACKEND_ROOT.parent
DEFAULTS_PATH = Path(os.environ.get("WB_WORKFLOW_DEFAULTS")
                     or WORKBENCH_ROOT / "config" / "workflow-defaults.json")

BUILTIN_PROFILES = {
    "video": [{"id": "official", "name": "官方长视频", "source": "builtin"}],
    "image": [{"id": "sigma", "name": "精准Sigma文生图", "source": "builtin"}],
}
CUSTOM_NAMES = {"video": "极速视频", "image": "自定义工作流"}


def _custom_meta(kind: str) -> dict | None:
    try:
        from config.custom_workflow import load as _cw_load
        data = _cw_load(kind)
        return (data or {}).get("meta") or None
    except Exception:                                      # noqa: BLE001
        return None


def list_profiles(kind: str) -> list[dict]:
    """档案清单：builtin 在前，custom（已导入）在后。"""
    out = [dict(p) for p in BUILTIN_PROFILES.get(kind, [])]
    meta = _custom_meta(kind)
    if meta is not None:
        out.append({"id": "custom", "name": str(meta.get("name") or CUSTOM_NAMES.get(kind, "自定义")),
                    "source": "custom", "imported_at": meta.get("imported_at") or "",
                    "warnings": meta.get("warnings") or []})
    return out


def _defaults() -> dict:
    if DEFAULTS_PATH.is_file():
        try:
            return json.loads(DEFAULTS_PATH.read_text(encoding="utf-8")) or {}
        except Exception:                                  # noqa: BLE001
            return {}
    return {}


def get_default(kind: str) -> str:
    """全局默认档案 id（未设置时回落第一个 builtin）。"""
    ids = {p["id"] for p in list_profiles(kind)}
    d = str(_defaults().get(kind) or "")
    if d in ids:
        return d
    return (BUILTIN_PROFILES.get(kind) or [{}])[0].get("id") or ""


def set_default(kind: str, profile_id: str) -> dict:
    ids = {p["id"] for p in list_profiles(kind)}
    if profile_id not in ids:
        raise ValueError(f"未知工作流档案 {profile_id!r}（可选：{', '.join(sorted(ids))}）")
    data = _defaults()
    data[kind] = profile_id
    tmp = DEFAULTS_PATH.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(DEFAULTS_PATH)
    return {"ok": True, "kind": kind, "default": profile_id}


def resolve(kind: str, requested: str | None = None,
            project_setting: str | None = None) -> tuple[str, str]:
    """请求级 > 项目出生设定 > 全局默认 → (档案 id, 是否回落默认)。

    返回的 id 直接映射服务端 workflow 参数：custom→"custom"；builtin→"builtin"。"""
    ids = {p["id"] for p in list_profiles(kind)}
    for cand in (requested, project_setting):
        c = str(cand or "").strip()
        if not c or c in ("default", "auto"):
            continue
        if c in ids:
            return c, False
        raise ValueError(f"未知工作流档案 {cand!r}（可选：{', '.join(sorted(ids))}）")
    return get_default(kind), True


def summary() -> dict:
    """前端一次取全：每个 kind 的档案清单 + 当前默认。"""
    out = {}
    for kind in ("video", "image"):
        out[kind] = {"default": get_default(kind), "profiles": list_profiles(kind)}
    return out
