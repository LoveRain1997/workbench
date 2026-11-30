# -*- coding: utf-8 -*-
"""一次性修复：history 版本链缺失基础版本（2026-11-30 用户反馈「生成新图后旧版本消失」）。

历史 bug：首版生成（count=1 无 history_add）从不入链，重生成/上传把 file 指针
换新后，旧图既不在 history 链里也不再是当前图 → 从版本列表里彻底消失。
imgqueue 已修复（_archive_displaced 兜底入链）。本脚本对存量数据补账：

- 扫描 images/<kind>/ 下属于该资产的孤儿文件（<id>.png / <id>_vN.png，
  不在 history 链、也不是当前图）→ 按 mtime 生成基础版本记录并入链；
- 当前图不在链里也一并补录（与正常重生成后的链形态对齐）；
- 全链按 ts 升序重排（缺 ts 的排最前），只改 history 数组，其余键不动。
"""
from __future__ import annotations

import json
import re
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent / "projects"
IMG_EXTS = {".png", ".jpg", ".jpeg", ".webp"}


def _read(p: Path):
    return json.loads(p.read_text(encoding="utf-8"))


def _write(p: Path, obj) -> None:
    p.write_text(json.dumps(obj, ensure_ascii=False, indent=1), encoding="utf-8")


def _mt(p: Path) -> str | None:
    if p.is_file():
        return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(p.stat().st_mtime))
    return None


def _orphan_records(root: Path, kind: str, prefix: str,
                    referenced: set[str]) -> list[dict]:
    """images/<kind>/ 下属于该资产但不在链里的文件 → 基础版本记录。"""
    d = root / "images" / kind
    if not d.is_dir() or not prefix:
        return []
    out = []
    for f in sorted(d.iterdir()):
        if f.suffix.lower() not in IMG_EXTS or not f.is_file():
            continue
        stem = f.stem
        if stem != prefix and not (stem.startswith(prefix + "_v")
                                   and re.fullmatch(r"\d+", stem[len(prefix) + 2:])):
            continue
        rel = f"images/{kind}/{f.name}"
        if rel in referenced:
            continue
        out.append({"file": rel, "seed": None, "ts": _mt(f)})
    return out


def _fix_entry(entry: dict, kind: str, prefix: str, root: Path) -> bool:
    cur = ""
    if kind == "grid":
        cur = str(entry.get("gridImage") or "")
    else:
        img = entry.get("image") or {}
        cur = str(img.get("file") or "")
    hist = entry.get("history")
    hist = hist if isinstance(hist, list) else []
    referenced = {str(h.get("file") or "") for h in hist} | ({cur} if cur else set())
    add = _orphan_records(root, kind, prefix, referenced)
    if cur and cur not in {str(h.get("file") or "") for h in hist}:
        p = root / cur
        add.append({"file": cur, "seed": None, "ts": _mt(p)})
        add[-1]["ts"] = add[-1]["ts"] or None
    if not add:
        return False
    merged = hist + add
    merged.sort(key=lambda h: str(h.get("ts") or "0"))
    entry["history"] = merged
    return True


def main() -> None:
    for proj in sorted(p for p in ROOT.iterdir() if p.is_dir() and not p.name.startswith("_")):
        changed = []
        cast_p = proj / "cast.json"
        if cast_p.is_file():
            obj = _read(cast_p)
            for ch in obj.get("characters", []):
                if _fix_entry(ch, "character", str(ch.get("name") or ""), proj):
                    changed.append(f"character:{ch.get('name')}")
            if changed:
                _write(cast_p, obj)
        art_p = proj / "art.json"
        if art_p.is_file():
            obj = _read(art_p)
            art_changed = []
            for sc in obj.get("scenes", []):
                if _fix_entry(sc, "scene", str(sc.get("id") or ""), proj):
                    art_changed.append(f"scene:{sc.get('id')}")
            for pr in obj.get("props", []):
                if _fix_entry(pr, "prop", str(pr.get("id") or ""), proj):
                    art_changed.append(f"prop:{pr.get('id')}")
            if art_changed:
                _write(art_p, obj)
                changed += art_changed
        sb_p = proj / "storyboard.json"
        if sb_p.is_file():
            obj = _read(sb_p)
            sb_changed = []
            for ep in obj.get("episodes", []):
                for seg in ep.get("segments", []):
                    if isinstance(seg, dict) and seg.get("cuts"):
                        if _fix_entry(seg, "grid", str(seg.get("id") or ""), proj):
                            sb_changed.append(f"grid:{seg.get('id')}")
            if sb_changed:
                _write(sb_p, obj)
                changed += sb_changed
        print(f"{proj.name}: {', '.join(changed) if changed else '(无缺失)'}")


if __name__ == "__main__":
    main()
