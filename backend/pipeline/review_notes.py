# -*- coding: utf-8 -*-
"""审片批注存储（Rev.3.0 Sprint 2 审片工作台数据源）。

- 批注绑定镜头（shotId）+ 可选时间点（timecode，成片内秒）
- 状态流转：open（待处理）→ resolved（已处理）/ wontfix（不处理）
- 意见可一键转生成台草稿（前端把 text 塞进 VideoTaskForm 的导演指令/覆盖）
- 落 projects/<pid>/review_notes.json（与 review_state.json 同风格，用户数据）
"""

import json
import logging
import time
import uuid
from pathlib import Path

log = logging.getLogger("workbench.review_notes")

NOTE_STATES = ("open", "resolved", "wontfix")


def _path(root: Path) -> Path:
    return root / "review_notes.json"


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


def list_notes(root: Path, shot_id: str | None = None,
               status: str | None = None) -> list[dict]:
    rows = _read(_path(root))
    if shot_id:
        rows = [r for r in rows if r.get("shotId") == shot_id]
    if status:
        rows = [r for r in rows if r.get("status") == status]
    return sorted(rows, key=lambda r: r.get("ts") or "", reverse=True)


def add_note(root: Path, *, shot_id: str, text: str, ep: int | None = None,
             timecode: float | None = None, kind: str = "general",
             cut_idx: int | None = None, severity: str = "normal") -> dict:
    """新增批注。kind ∈ general|剧情|表演|摄影|画面|连续性|声音|节奏（审片标签，Rev.2.0 §19-E）。
    cut_idx：播放时刻落在段内第几切（切级生成 2026-11-29，转返工直指单切）。
    severity：blocker|major|minor|normal（P2 审查报告：严重程度——转返工排序优先级）。"""
    if not text.strip():
        raise ValueError("批注内容不能为空")
    if severity not in ("blocker", "major", "minor", "normal"):
        raise ValueError(f"非法严重程度：{severity}")
    p = _path(root)
    rows = _read(p)
    row = {"id": f"note-{time.strftime('%Y%m%d-%H%M%S')}-{uuid.uuid4().hex[:5]}",
           "shotId": str(shot_id), "ep": ep, "timecode": timecode,
           "cutIdx": int(cut_idx) if cut_idx else None,
           "severity": severity,
           "kind": kind, "text": text.strip(), "status": "open",
           "ts": time.strftime("%Y-%m-%d %H:%M:%S")}
    rows.append(row)
    _write(p, rows)
    return row


def update_note(root: Path, note_id: str, *, status: str | None = None,
                text: str | None = None) -> dict:
    p = _path(root)
    rows = _read(p)
    hit = next((r for r in rows if r.get("id") == note_id), None)
    if hit is None:
        raise KeyError(note_id)
    if status is not None:
        if status not in NOTE_STATES:
            raise ValueError(f"非法批注状态 {status}（可选 {'/'.join(NOTE_STATES)}）")
        hit["status"] = status
    if text is not None and text.strip():
        hit["text"] = text.strip()
    hit["updated_ts"] = time.strftime("%Y-%m-%d %H:%M:%S")
    _write(p, rows)
    return hit


def delete_note(root: Path, note_id: str) -> bool:
    p = _path(root)
    rows = _read(p)
    keep = [r for r in rows if r.get("id") != note_id]
    if len(keep) == len(rows):
        return False
    _write(p, keep)
    return True
