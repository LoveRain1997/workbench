# -*- coding: utf-8 -*-
"""导入的自定义工作流（2026-11-30「工作流导入入口」）。

用户在 ComfyUI 里把自己调好的工作流以 **API 格式**导出（Settings → Dev Mode →
Save (API Format)），把要由工作台填的值改成占位符字符串后导入。comfyapi 模式
执行时优先投这张图（工作台只填 {{PROMPT}}/{{SEED}}/{{IMAGE1}}… 输入槽位，
构图/采样/模型选择完全尊重用户工作流）。

存储：config/custom-workflows/{kind}.json = {"meta": {…}, "workflow": {API 图}}。
meta 记导入时间与质量门结果（warnings/classes/placeholders），前端状态区展示。
"""
from __future__ import annotations

import json
import time
from pathlib import Path

BACKEND_ROOT = Path(__file__).resolve().parents[1]
WORKBENCH_ROOT = BACKEND_ROOT.parent
STORAGE_DIR = Path(__file__).parent / "custom-workflows"
KINDS = ("image", "video")


def dir() -> Path:
    """工作流目录（supervisor spawn 时注入 WB_CUSTOM_WORKFLOW_DIR 给引擎进程）。"""
    return STORAGE_DIR


def _path(kind: str) -> Path:
    return STORAGE_DIR / f"{kind}.json"


def load(kind: str) -> dict | None:
    """读 {meta, workflow}；不存在/损坏 → None。"""
    p = _path(kind)
    if not p.is_file():
        return None
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except Exception:                                      # noqa: BLE001
        return None
    return data if isinstance(data, dict) and data.get("workflow") else None


def status(kind: str) -> dict:
    """导入状态（前端引擎设置区展示；不回传 workflow 本体）。"""
    data = load(kind)
    if not data:
        return {"exists": False}
    meta = data.get("meta") or {}
    return {"exists": True, "meta": meta,
            "classes": meta.get("classes") or [],
            "warnings": meta.get("warnings") or [],
            "placeholders": meta.get("placeholders") or []}


def save(kind: str, workflow_text: str) -> dict:
    """导入（质量门）：解析 → [界面格式自动转换] → 自动接线（无手动占位符时）→ 校验 → 落盘。

    2026-11-30 用户定案「免手标占位符」：原样 API 导出直接导入——工作台按图结构
    自动接线（采样器 positive→{{PROMPT}}、seed→{{SEED}}、latent 尺寸、LoadImage→
    {{IMAGE1..9}}）。图里已有手动占位符 → 完全尊重跳过自动接线。
    2026-12-01「界面格式直拖」：ComfyUI 常规保存的界面格式（含嵌套子图/bypass）
    自动展开成 API 图再走流水线——不再要求用户必须 Dev Mode 导出。"""
    if kind not in KINDS:
        raise ValueError(f"未知工作流类型 {kind!r}（image / video）")
    import sys
    sys.path.insert(0, str(WORKBENCH_ROOT / "services"))
    try:
        from h3_shared.comfy_submit import validate_custom_workflow, auto_wire, scan_placeholders
    except Exception as e:                                 # noqa: BLE001
        raise ValueError(f"校验模块加载失败：{e}")
    try:
        doc = json.loads(str(workflow_text or ""))
    except Exception as e:                                 # noqa: BLE001
        raise ValueError(f"JSON 解析失败：{e}")
    conv_warn: list[str] = []
    if isinstance(doc, dict) and doc.get("nodes") is not None \
            and isinstance(doc.get("nodes"), list) and "links" in doc:
        # 界面格式 → API 图（子图展开 / bypass 穿透 / 孤儿剪除）
        try:
            from h3_shared.workflow_convert import ui_to_api
            doc, conv_warn = ui_to_api(doc)
            if not doc:
                raise ValueError("转换结果为空图（没有可执行的输出节点）")
        except ValueError:
            raise
        except Exception as e:                             # noqa: BLE001
            raise ValueError(f"界面格式自动转换失败：{e}——可改用 Dev Mode 的 "
                             f"Save (API Format) 导出后重试")
    wired: list[str] = []
    if isinstance(doc, dict) and not scan_placeholders(doc):
        try:
            doc, wired, aw_warn = auto_wire(doc, kind)
        except Exception:                                  # noqa: BLE001
            aw_warn = ["自动接线失败——请手动把要接提示词的 text 值改成 {{PROMPT}}"]
        verdict_pre = conv_warn + list(aw_warn)
    else:
        verdict_pre = conv_warn
    verdict = validate_custom_workflow(doc, kind)
    if not verdict["ok"]:
        raise ValueError("质量门未过：" + "；".join(verdict["errors"]))
    STORAGE_DIR.mkdir(parents=True, exist_ok=True)
    meta = {"imported_at": time.strftime("%Y-%m-%d %H:%M:%S"),
            "warnings": verdict_pre + verdict["warnings"],
            "classes": verdict["classes"],
            "placeholders": verdict["placeholders"],
            "wired": wired}
    _path(kind).write_text(
        json.dumps({"meta": meta, "workflow": doc}, ensure_ascii=False, indent=1),
        encoding="utf-8")
    return {"ok": True, "kind": kind, **meta}


def delete(kind: str) -> dict:
    if kind not in KINDS:
        raise ValueError(f"未知工作流类型 {kind!r}")
    p = _path(kind)
    if p.is_file():
        p.unlink()
    return {"ok": True, "kind": kind, "deleted": True}
