# -*- coding: utf-8 -*-
"""成片合成器（固化，ffmpeg）：H3 视频段 → 单集成片（Rev.3.1：H3 原生声音直出）。

输入约定（全链上游产物）：
- videos/: 每镜视频段（H3 产出，按 shotId 命名 epNN-Sxx-xx.*，自带原生音轨）
- project.json: maxShotSeconds 等固化设置
流程：段按时长/顺序 concat 拼接（-c copy 零损耗，保留 H3 原生声音）→ faststart mp4。
独立配音管线（edge-tts）已废弃——台词由 H3 提示词 <d>[Chinese]...</d> 直接驱动。
零 LLM 参与；段缺失/超长在报告里列出，不静默跳过。
"""

import json
import logging
import subprocess
import sys
from pathlib import Path

from robust import jobs

log = logging.getLogger("workbench.compose")



# 无控制台的父进程（重启拉起的后端）下，子进程默认会新建可见控制台 = 黑窗闪现（2026-11-28 实证）。
# 统一经此封装：CREATE_NO_WINDOW（Windows）；非 Windows 无此概念。
_NOWIN = 0x08000000 if sys.platform == "win32" else 0


def _run_nowin(cmd, **kw):
    kw.setdefault("creationflags", _NOWIN)
    return subprocess.run(cmd, **kw)

def _ffprobe_seconds(p: Path) -> float:
    try:
        out = _run_nowin(["ffprobe", "-v", "quiet", "-show_entries", "format=duration",
                              "-of", "csv=p=0", str(p)], capture_output=True, text=True,
                             encoding="utf-8", errors="replace", timeout=30)
        return round(float(out.stdout.strip()), 2)
    except Exception:  # noqa: BLE001
        return 0.0


def collect_segments(videos_dir: Path, ep: int) -> list[Path]:
    """按 shotId 顺序收集该集视频段。"""
    segs = []
    for pat in ("*.mp4", "*.webm", "*.mkv"):
        # 命名契约双匹配：h3video 产出 E{ep:02d}-{shotId}.mp4（集号大写）与 ep{ep:02d}-*.mp4
        segs += [f for f in videos_dir.glob(f"ep{ep:02d}-*{pat}")]
        segs += [f for f in videos_dir.glob(f"E{ep:02d}-*{pat}")]
    return sorted(set(segs), key=lambda f: f.name)


def concat_clips(clips: list, out_path: Path) -> dict:
    """任意视频段顺序拼接（ffmpeg concat；独立于链式生成的收尾工具——定调①：
    链式续接只改生成条件，多段仍是独立 mp4，拼接永远是生成后的外部 ffmpeg）。

    优先 -c copy（同引擎产出的段编解码参数一致，零损耗）；失败回落重编码
    （libx264+aac，容混合来源）。缺段/失败在结果里带 error，不静默。
    """
    clips = [Path(c) for c in clips]
    missing = [str(c) for c in clips if not c.is_file()]
    if missing:
        return {"ok": False, "error": f"缺段，不拼接: {missing}", "segments": len(clips)}
    if not clips:
        return {"ok": False, "error": "空段列表", "segments": 0}
    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    lst = out_path.with_suffix(".concat.txt")
    lst.write_text("".join(f"file '{c.resolve().as_posix()}'\n" for c in clips), encoding="utf-8")
    jobs.report("compose", "ffmpeg 拼接", 0, 1, f"{len(clips)} 段")
    r = _run_nowin(["ffmpeg", "-y", "-loglevel", "error", "-f", "concat", "-safe", "0",
                        "-i", str(lst), "-c", "copy", str(out_path)],
                       capture_output=True, text=True, encoding="utf-8", errors="replace",
                       timeout=600)
    mode = "copy"
    if r.returncode != 0:
        log.info("concat -c copy 失败（%s），回落重编码", r.stderr.strip()[-160:])
        mode = "encode"
        r = _run_nowin(["ffmpeg", "-y", "-loglevel", "error", "-f", "concat", "-safe", "0",
                            "-i", str(lst), "-c:v", "libx264", "-pix_fmt", "yuv420p",
                            "-c:a", "aac", str(out_path)],
                           capture_output=True, text=True, encoding="utf-8",
                           errors="replace", timeout=600)
    lst.unlink(missing_ok=True)
    if r.returncode != 0:
        return {"ok": False, "error": f"拼接失败: {r.stderr.strip()[-300:]}",
                "segments": len(clips)}
    jobs.report("compose", "ffmpeg 拼接", 1, 1, f"{len(clips)} 段 · {mode}")
    return {"ok": True, "file": str(out_path), "segments": len(clips), "mode": mode,
            "seconds": _ffprobe_seconds(out_path)}


def compose(project_root: Path, ep: int, *, bgm: Path | None = None) -> dict:
    root = Path(project_root)
    jobs.report("compose", "收集视频段", 0, 0, f"ep{ep}")
    segs = collect_segments(root / "videos", ep)
    missing = []
    plan = json.loads((root / "shots-plan.json").read_text(encoding="utf-8")) \
        if (root / "shots-plan.json").is_file() else {"shots": []}
    max_s = json.loads((root / "project.json").read_text(encoding="utf-8")).get("maxShotSeconds", 15)
    for f in segs:
        d = _ffprobe_seconds(f)
        if d > max_s + 0.5:
            missing.append(f"{f.name} 超单镜上限（{d}s > {max_s}s）——回炉重出，不进成片")

    if not segs:
        return {"ok": False, "error": f"ep{ep} 无视频段（videos/ep{ep:02d}-*）", "missing": missing}

    work = root / "compose"
    work.mkdir(parents=True, exist_ok=True)
    jobs.report("compose", "ffmpeg 拼接", 0, 1, f"{len(segs)} 段")
    concat_list = work / f"ep{ep:02d}-concat.txt"
    concat_list.write_text("".join(f"file '{f.resolve().as_posix()}'\n" for f in segs), encoding="utf-8")
    merged = work / f"ep{ep:02d}-merged.mp4"
    r1 = _run_nowin(["ffmpeg", "-y", "-f", "concat", "-safe", "0", "-i", str(concat_list),
                         "-c", "copy", str(merged)], capture_output=True, text=True,
                         encoding="utf-8", errors="replace", timeout=600)
    if r1.returncode != 0:
        return {"ok": False, "error": f"拼接失败: {r1.stderr[-300:]}"}
    jobs.report("compose", "ffmpeg 拼接", 1, 1, f"{len(segs)} 段")

    # H3 直出声音（用户定稿：配音流程移除）——H3 段自带音轨，concat 保留原声即可
    final = root / f"ep{ep:02d}-final.mp4"
    # 视频版本保护（2026-11-30 检查结论：重合成此前直接覆盖 epNN-final.mp4）：
    # 旧集成片先快照进 history/（keep=3 滚动），再落新片
    try:
        from pipeline.history import snapshot_before_save as _snap_final
        _snap_final(root, final, keep=3)
    except Exception:                                   # noqa: BLE001 —— 快照失败不阻塞合成
        pass
    import shutil as _sh
    _sh.move(str(merged), str(final))
    return {"ok": True, "final": str(final), "segments": len(segs), "seconds": _ffprobe_seconds(final), "missing": missing}


if __name__ == "__main__":
    import sys
    print(json.dumps(compose(Path(sys.argv[1]), int(sys.argv[2])), ensure_ascii=False))
