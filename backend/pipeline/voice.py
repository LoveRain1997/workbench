# -*- coding: utf-8 -*-
"""[DEPRECATED · Rev.3.1 定稿：独立配音管线废弃——H3 原生声音直出，台词嵌入六段提示词

由 H3 多模态模型自动生成口型与声音，本模块不再被主链调用。
保留文件仅供 exim._voice_seconds 的 ffprobe 历史兼容（已内联）。配音独立层（用户定调：配音单独规划、单独生成，不依赖 H3）。

- voiceplan：程序从 script.json 确定性提取台词（零 LLM）→ voice/voiceplan.json
  {episodes:[{ep, lines:[{idx, sceneId, speaker, line, voice}]}]}
- TTS 适配器注册表（与摄影机/LLM 同构多档案）：edge_tts（在线微软端点，既有边界项）/ local（占位）
- generate：逐行合成（哈希缓存断点续跑）→ voice/epNN/L####.mp3 + voice/manifest.json（实测秒数）
- 时长回写：manifest 实测秒数供 storyboard 对账（配音先行定时长）；H3 可选把音轨当
  模型音频条件（口型），无配音也能出无声视频——两库解耦。
"""

import hashlib
import json
import logging
import subprocess
import sys
from pathlib import Path

log = logging.getLogger("workbench.voice")

# 音色映射：cast.voice.timbre（中文描述）→ edge-tts 声音名（可被档案 overrides 覆盖）
EDGE_VOICES = {
    "女": "zh-CN-XiaoxiaoNeural", "女声": "zh-CN-XiaoxiaoNeural",
    "男": "zh-CN-YunjianNeural", "男声": "zh-CN-YunjianNeural",
    "童": "zh-CN-XiaoyiNeural", "老年男": "zh-CN-YunyeNeural",
}
DEFAULT_VOICE = "zh-CN-XiaoxiaoNeural"



# 无控制台的父进程（重启拉起的后端）下，子进程默认会新建可见控制台 = 黑窗闪现（2026-11-28 实证）。
# 统一经此封装：CREATE_NO_WINDOW（Windows）；非 Windows 无此概念。
_NOWIN = 0x08000000 if sys.platform == "win32" else 0


def _run_nowin(cmd, **kw):
    kw.setdefault("creationflags", _NOWIN)
    return subprocess.run(cmd, **kw)

def build_voiceplan(script_path: Path, cast_path: Path, out_path: Path,
                    outline_path: Path | None = None) -> dict:
    """程序提取台词 → 配音计划（固化产物，无 AI）。已存在即跳过（断点续跑）。"""
    if out_path.is_file():
        return json.loads(out_path.read_text(encoding="utf-8"))
    script = json.loads(script_path.read_text(encoding="utf-8"))
    cast = {c["name"]: c for c in json.loads(cast_path.read_text(encoding="utf-8")).get("characters", [])}
    # C 编号→名字（大纲权威）：剧本 flow 的 speaker 可能是 C 编号也可能是名字
    id2name = {}
    if outline_path and Path(outline_path).is_file():
        oc = json.loads(Path(outline_path).read_text(encoding="utf-8")).get("characters", [])
        id2name = {c["id"]: c["name"] for c in oc}

    def voice_of(speaker: str) -> str:
        name = id2name.get(speaker, speaker)
        v = (cast.get(name, {}).get("voice") or {})
        timbre = (v.get("timbre") or "")
        for k, name in EDGE_VOICES.items():
            if k in timbre:
                return name
        return DEFAULT_VOICE

    episodes = []
    for ep in script.get("episodes", []):
        lines = []
        for sc in ep.get("scenes", []):
            for beat in sc.get("flow", []):
                if "speaker" in beat and "line" in beat:
                    lines.append({"sceneId": sc.get("sceneId"), "speaker": beat["speaker"],
                                  "line": beat["line"], "voice": voice_of(beat["speaker"])})
        for i, ln in enumerate(lines, 1):
            ln["idx"] = f"E{ep['ep']:02d}-L{i:04d}"
        episodes.append({"ep": ep["ep"], "lines": lines})
    plan = {"source": script.get("source", ""), "episodes": episodes}
    out_path.parent.mkdir(parents=True, exist_ok=True)
    _write(out_path, plan)
    total = sum(len(e["lines"]) for e in episodes)
    log.info("配音计划完成：%d 集 %d 行台词", len(episodes), total)
    return plan


def _read(path: Path):
    return json.loads(path.read_text(encoding="utf-8"))


def _write(path: Path, obj) -> None:
    path.write_text(json.dumps(obj, ensure_ascii=False, indent=1), encoding="utf-8")


def _ffprobe_seconds(path: Path) -> float:
    try:
        out = _run_nowin(["ffprobe", "-v", "quiet", "-show_entries", "format=duration",
                              "-of", "csv=p=0", str(path)],
                             capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=30)
        return round(float(out.stdout.strip()), 2)
    except Exception:  # noqa: BLE001
        return 0.0


def _edge_tts(text: str, voice: str, out_file: Path) -> None:
    """edge-tts 合成（asyncio 包装为同步）。"""
    import asyncio
    import edge_tts

    async def _run():
        tts = edge_tts.Communicate(text, voice)
        await tts.save(str(out_file))

    asyncio.run(_run())


def generate(project_root: Path, *, ep: int | None = None, progress=None) -> dict:
    """逐行合成配音（哈希缓存断点续跑）→ manifest.json（实测秒数）。

    voice/epNN/L####.mp3 + voice/manifest.json
    {episodes:[{ep, lines:[{idx, speaker, line, voice, file, seconds}]}], totals}
    """
    plan = _read(project_root / "voice" / "voiceplan.json")
    manifest_path = project_root / "voice" / "manifest.json"
    manifest = _read(manifest_path) if manifest_path.is_file() else {"episodes": []}
    done = {(m["ep"], ln["idx"]): ln for m in manifest["episodes"] for ln in m["lines"]}

    totals = {"lines": 0, "seconds": 0.0}
    out_episodes = []
    for e in plan["episodes"]:
        if ep is not None and e["ep"] != ep:
            continue
        out_lines = []
        for ln in e["lines"]:
            key = (e["ep"], ln["idx"])
            if key in done:
                out_lines.append(done[key])
                totals["lines"] += 1
                totals["seconds"] += done[key].get("seconds", 0.0)
                continue
            out_dir = project_root / "voice" / f"ep{e['ep']:02d}"
            out_dir.mkdir(parents=True, exist_ok=True)
            out_file = out_dir / f"{ln['idx']}.mp3"
            _edge_tts(ln["line"], ln.get("voice") or DEFAULT_VOICE, out_file)
            entry = {"idx": ln["idx"], "speaker": ln["speaker"], "line": ln["line"],
                     "voice": ln.get("voice"), "file": str(out_file.relative_to(project_root)),
                     "seconds": _ffprobe_seconds(out_file)}
            out_lines.append(entry)
            totals["lines"] += 1
            totals["seconds"] += entry["seconds"]
            if progress:
                progress(totals["lines"], ln["idx"])
        out_episodes.append({"ep": e["ep"], "lines": out_lines})
        manifest_new = {"episodes": [m for m in manifest["episodes"] if m["ep"] != e["ep"]] + out_episodes}
        _write(manifest_path, manifest_new)
    totals["seconds"] = round(totals["seconds"], 1)
    return {"ok": True, "lines": totals["lines"], "seconds": totals["seconds"],
            "manifest": str(manifest_path)}


if __name__ == "__main__":
    import sys
    root = Path(sys.argv[1])
    ep = int(sys.argv[2]) if len(sys.argv) > 2 else None
    print(json.dumps(generate(root, ep=ep), ensure_ascii=False))
