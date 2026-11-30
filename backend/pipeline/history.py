# -*- coding: utf-8 -*-
"""用户资料历史保护：阶段产物落盘前自动留前版（history/ 轮转，保留 N 份）。

用户定调：projects/ 是用户资料，不用 git——用「快照 + 回收站」模式：
- 每次 JSON 落盘前，旧文件移入 projects/<名>/history/<stage>.<时间戳>.json
- 每阶段保留最近 KEEP 份，自动滚动清理最旧的
- UI（拆分树节点「历史版本」）读取 history 列表可还原
"""

import json
import time
from pathlib import Path

KEEP = 5


def snapshot_before_save(root: Path, stage_file: Path, keep: int = KEEP) -> Path | None:
    """落盘前调用：把现有旧文件移入 history/（返回快照路径；无旧文件返回 None）。

    2026-11-30 起也用于**视频产物**版本保护（单切/整段/链式/成片重生成前快照）——
    视频文件大，keep 传小值（3）控制 history/ 体积。"""
    if not stage_file.is_file():
        return None
    hdir = root / "history"
    hdir.mkdir(parents=True, exist_ok=True)
    # 2026-11-30：秒级时间戳在同一秒内连续快照会互相覆盖（视频重生成实测会撞）——
    # 加微秒后缀，排序仍正确（同秒内长的更大，reverse 排序新→旧成立）
    from datetime import datetime as _dt
    ts = _dt.now().strftime("%Y%m%d-%H%M%S-%f")
    snap = hdir / f"{stage_file.stem}.{ts}{stage_file.suffix}"
    stage_file.replace(snap)   # 旧文件移走，调用方随后写新版
    _rotate(hdir, stage_file.stem, keep, stage_file.suffix)
    return snap


def _rotate(hdir: Path, stem: str, keep: int, suffix: str = ".json") -> None:
    # 2026-11-30 修复：旧 glob 写死 ".json"——视频快照（.mp4）永不轮转，history/ 无限膨胀
    olds = sorted(hdir.glob(f"{stem}.*{suffix}"), reverse=True)  # 新→旧（时间戳排序）
    for old in olds[keep:]:
        old.unlink()


def list_history(root: Path, stage: str) -> list[dict]:
    """历史版本列表（新→旧）：[{file, ts, size}]。"""
    hdir = root / "history"
    if not hdir.is_dir():
        return []
    out = []
    for f in sorted(hdir.glob(f"{stage}.*.json"), reverse=True):
        out.append({"file": f.name, "ts": f.stem.split(".", 1)[-1],
                    "size": f.stat().st_size})
    return out


def restore(root: Path, stage: str, history_file: str) -> dict:
    """还原历史版本：当前文件先进 history（不丢），历史文件复制回工作位。"""
    src = root / "history" / history_file
    if not src.is_file():
        raise FileNotFoundError(f"历史版本不存在: {history_file}")
    cur = root / f"{stage}.json"
    if cur.is_file():
        snapshot_before_save(root, cur)   # 当前值也留档（还原动作本身可撤销）
    import shutil
    shutil.copy2(src, cur)
    return {"restored": history_file, "to": str(cur)}


def read_history_file(root: Path, stage: str, history_file: str) -> dict:
    return json.loads((root / "history" / history_file).read_text(encoding="utf-8"))
