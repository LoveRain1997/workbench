# -*- coding: utf-8 -*-
"""导演台「舞蹈生成」原生流水线（2026-12-02 重新开发）。

分层定案：导演台=执行层；Skillpack=创作与方法层。本模块把 Skillpack 的**工具与
规则**接进导演台（歌曲识别→节拍切割→逐段 H3 提示词→统一 Runner 执行），
规则本体以 skillpack 文档为准，本模块只做确定性组合，不发明新规则。

输入（通道 B，原生）：图片(1+) + 音乐 或 视频(自动提取音频)；歌词可选。
- 有 SRT：cut_by_lyrics.py（切点不进唱句，段内 beats/lyric_events 齐全）
- 只有歌词文本：均匀估划成 SRT（诚实标注"无时间轴，均匀估划"）
- 无歌词：analyze_audio.py 节拍网格 + 小节对齐切割（无 lyric_events，不编造）
提示词：按 skills/h3-multimodal-prompt 的 Ref2VA 六段契约程序化组合；
LLM 增强可选（settings.get_active() 有档案才走，失败回退程序版并如实标注）。

通道 A：外部 AI 产出的完整 project.json 原样投喂（跳过本模块全部生成）。
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent          # backend/
WORKBENCH = ROOT.parent
PROJECTS_DIR = Path(os.environ.get("WB_PROJECTS_DIR") or WORKBENCH / "projects")
SKILL_RUNNER = WORKBENCH / "skills" / "H3-AutoVideo-Skillpack" / "runner" / "run_all.py"
SPLITTER = WORKBENCH / "skills" / "H3-AutoVideo-Skillpack" / "tools" / "audio-lyric-splitter" / "scripts"
RUNTIME_PY = WORKBENCH / "services" / "runtime" / "python" / "python.exe"
DEFAULT_VWF = ROOT / "config" / "custom-workflows" / "video.json"
PROMPT_BASE = ("Vertical dance video, single subject, rhythmic movement synced to the music, "
               "clean camera motion on the beat, consistent character identity and wardrobe, "
               "no text overlay, no subtitles.")

# 动作链描述词库（概念来自 references/dance-motion-system.md，展开成可执行身体机制
# 描述——禁止把库 ID 写进 H3 正文）。in/out 状态用于链式衔接。
CHAINS = [
    ("step-touch with a sweeping arm arc, weight shifting side to side",
     "standing tall, weight centred", "weight on the right foot, left arm extended"),
    ("full turn with spotting and an arm exchange from low to high",
     "weight on the right foot, left arm extended", "facing front again, both arms mid-level"),
    ("body wave travelling from chest to hips with a shoulder pop on the accent",
     "facing front again, both arms mid-level", "hips shifted left, shoulders relaxed"),
    ("travelling grapevine with a hip accent on the off-beat",
     "hips shifted left, shoulders relaxed", "two steps travelled right, weight centred"),
    ("level change: plunge into a deep plie and rise with a hair flick",
     "two steps travelled right, weight centred", "risen tall, hair settling behind"),
    ("isolated chest pop answering the drum, fingertips drawing a small circle",
     "risen tall, hair settling behind", "chest lifted, hands finishing at chest height"),
    ("slow breath-led rise with gaze lifting to the camera (breath layer)",
     "chest lifted, hands finishing at chest height", "standing tall, weight centred"),
]
CAMERAS = [
    "slow push-in that begins exactly as the weight shift starts",
    "lateral truck following the travel in the same interval",
    "locked static frame (Hero Lock) holding the turn read clearly",
    "gentle half-arc around the dancer, arriving on the accent",
    "pull-back reveal opening the frame on the final pose",
]


def _tool_py() -> str:
    """切歌/分析脚本需要 numpy+scipy：优先 services runtime python。"""
    if RUNTIME_PY.is_file():
        return str(RUNTIME_PY)
    return sys.executable


def _run_tool(script: str, args: list) -> str:
    cmd = [_tool_py(), str(SPLITTER / script), *args]
    r = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
    if r.returncode != 0:
        raise ValueError(f"{script} 失败：{(r.stderr or r.stdout)[-800:]}")
    return r.stdout


def _ffmpeg(args: list) -> None:
    ff = shutil.which("ffmpeg")
    if not ff:
        raise ValueError("未找到 ffmpeg：请安装后重试（winget install Gyan.FFmpeg）")
    r = subprocess.run([ff, "-y", "-v", "error", *args], capture_output=True, text=True)
    if r.returncode != 0:
        raise ValueError(f"ffmpeg 失败：{r.stderr[-600:]}")


def _wf_map(graph: dict) -> dict:
    """按节点类推断映射（不硬编码节点 ID；字段存在性由 run_all.py 复核）。"""
    def find(classes, fields):
        for nid, n in graph.items():
            if n.get("class_type") in classes:
                for f in fields:
                    if f in (n.get("inputs") or {}):
                        return str(nid), f
        return None, None

    m = {}
    nid, f = find(("PrimitiveStringMultiline", "CLIPTextEncode", "PrimitiveString"), ("text", "value"))
    if nid:
        m["prompt"] = {"node": nid, "field": f}
    else:
        # H3 族：prompt 是 MiniMaxH3 节点自身的 widget 字段（极速视频导入件形状）
        for nid2, n in graph.items():
            if str(n.get("class_type", "")).startswith("MiniMaxH3") \
                    and "prompt" in (n.get("inputs") or {}):
                m["prompt"] = {"node": str(nid2), "field": "prompt"}
                break
    nid, f = find(("RandomNoise", "PrimitiveInt"), ("noise_seed", "seed", "value"))
    if nid:
        m["seed"] = {"node": nid, "field": f, "source": "seed"}
    nid, f = find(("PrimitiveFloat", "PrimitiveInt"), ("value", "length", "frames"))
    if nid:
        m["seconds"] = {"node": nid, "field": f, "source": "seconds",
                        "transform": "seconds_to_frames_17k5"}
    for kind, classes in (("image_output", ("SaveImage",)),
                          ("video_output", ("SaveVideo", "VHS_VideoCombine", "SaveWEBM",
                                            "SaveAnimatedWEBP", "SaveAnimatedPNG"))):
        for nid2, n in graph.items():
            if n.get("class_type") in classes:
                m[kind] = {"node": str(nid2)}
                break
    # 多参考槽（Ref2VA）：ref_image_0..N autogrow —— 占位符映射，按需摘槽
    for nid2, n in graph.items():
        if n.get("class_type") == "MiniMaxH3ReferenceToVideo" \
                and "ref_image_0" in (n.get("inputs") or {}):
            m["image_input"] = {"node": str(nid2), "field": "ref_image_{i}",
                                "placeholder_field": "ref_image_{i}"}
            break
    if "image_input" not in m:
        nid, f = find(("LoadImage",), ("image",))
        if nid:
            m["image_input"] = {"node": nid, "field": f}
    nid, f = find(("LoadAudio",), ("audio",))
    if nid:
        m["audio_input"] = {"node": nid, "field": f}
    return m


def _load_graph(path: Path) -> dict:
    doc = json.loads(path.read_text(encoding="utf-8"))
    if isinstance(doc, dict) and isinstance(doc.get("workflow"), dict):
        doc = doc["workflow"]                      # 工作台导入件带 meta 包装
    if isinstance(doc, dict) and isinstance(doc.get("nodes"), list):
        raise ValueError(f"工作流是界面格式：{path.name}（请 Dev Mode → Export (API)）")
    if not isinstance(doc, dict) or not all(isinstance(v, dict) and "class_type" in v
                                            for v in doc.values()):
        raise ValueError(f"工作流不是 API 格式：{path.name}")
    return doc


def _validate_map(graph: dict, mp: dict, need: tuple, label: str) -> None:
    missing = [k for k in need if k not in mp]
    if missing:
        raise ValueError(f"工作流 {label} 无法自动识别映射：{missing}；"
                         f"请确认包含对应节点（SaveVideo/SaveImage/prompt/LoadImage 等）")
    for k, spec in mp.items():
        if not isinstance(spec, dict) or "node" not in spec or k.endswith("_output"):
            continue
        nid = str(spec["node"])
        if nid not in graph:
            raise ValueError(f"映射 {label}.{k} 指向节点 {nid}，工作流里不存在")
        field = spec.get("field", "")
        if field and "{i}" not in field and field not in (graph[nid].get("inputs") or {}):
            raise ValueError(f"映射 {label}.{k} 字段 {field} 不存在于节点 {nid}")


def _status(taskdir: Path, **kw):
    cur = {}
    sp = taskdir / "status.json"
    if sp.is_file():
        try:
            cur = json.loads(sp.read_text(encoding="utf-8"))
        except Exception:
            cur = {}
    cur.update(kw)
    cur["updated"] = time.strftime("%Y-%m-%d %H:%M:%S")
    sp.write_text(json.dumps(cur, ensure_ascii=False, indent=1), encoding="utf-8")


def _run_bg(taskdir: Path, base_url: str):
    env = os.environ.copy()
    env["H3AV_BOOTSTRAP_DONE"] = "1"      # 后端已具备标准库环境，跳过嵌套 venv 自举
    runner = taskdir / "run_all.py"       # 必须跑任务目录里的副本——BASE=任务目录
    cmd = [sys.executable, str(runner), "--base-url", base_url, "--no-interactive"]
    _status(taskdir, status="running", command=" ".join(cmd))
    try:
        p = subprocess.Popen(cmd, cwd=str(taskdir), env=env,
                             stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                             text=True, encoding="utf-8", errors="replace")
        tail = []
        for line in p.stdout:
            tail.append(line.rstrip())
            _status(taskdir, status="running", log=tail[-60:])
        rc = p.wait()
        _status(taskdir, status="completed" if rc == 0 else "failed",
                returncode=rc, log=tail[-60:])
    except Exception as e:
        _status(taskdir, status="failed", error=f"{type(e).__name__}: {e}")


# ---------------- 歌曲识别与切割 ----------------

def _extract_audio(video_path: Path, out_mp3: Path) -> None:
    _ffmpeg(["-i", str(video_path), "-vn", "-q:a", "2", str(out_mp3)])


def _analyze(music: Path, taskdir: Path) -> dict:
    out = taskdir / "analysis.json"
    _run_tool("analyze_audio.py", [str(music), "--out", str(out)])
    return json.loads(out.read_text(encoding="utf-8"))


def _srt_from_text(lines: list, duration: float, path: Path) -> None:
    """无时间轴歌词 → 均匀估划 SRT（诚实标注；切点仍会避开估划发声区）。"""
    n = max(1, len(lines))
    step = duration / n

    def tc(t: float) -> str:
        h, m = int(t // 3600), int(t % 3600 // 60)
        s = t % 60
        return f"{h:02d}:{m:02d}:{s:06.3f}".replace(".", ",")

    blocks = []
    for i, ln in enumerate(lines):
        a, b = i * step + 0.05, min(duration, (i + 1) * step - 0.05)
        blocks.append(f"{i+1}\n{tc(a)} --> {tc(b)}\n{ln}\n")
    path.write_text("\n".join(blocks), encoding="utf-8")


def _cut(music: Path, srt: Path | None, analysis: dict | None, taskdir: Path) -> dict:
    """返回 cuts_manifest（有 SRT 用 cut_by_lyrics；无歌词用小节对齐自切）。"""
    cuts = taskdir / "cuts"
    cuts.mkdir(exist_ok=True)
    if srt is not None:
        _run_tool("cut_by_lyrics.py", ["--audio", str(music), "--srt", str(srt),
                                       "--outdir", str(cuts)]
                  + (["--analysis", str(taskdir / "analysis.json")] if analysis else []))
        return json.loads((cuts / "cuts_manifest.json").read_text(encoding="utf-8"))
    # 无歌词：小节对齐，目标 12.5s；beats 手工生成（无 lyric_events，不编造）
    T = float(analysis["duration"])
    bar = float(analysis.get("bar_sec") or 2.0)
    fb = float(analysis.get("first_downbeat_sec") or 0.0)
    beat = float(analysis.get("beat_sec") or 0.5)
    seg_len = max(bar, round(12.5 / bar) * bar)
    manifest = {"meta": {"bpm": analysis.get("bpm"), "beat_sec": beat, "bar_sec": bar,
                         "first_downbeat_sec": fb, "total_duration": T,
                         "note": "无歌词：小节对齐切割，无 lyric_events（不编造）"},
                "segments": []}
    k, t, idx = 0, fb, 0
    while t < T - 0.4:
        end = min(T, t + seg_len)
        beats, kk, tt = [], k, t
        while tt < end - 1e-3:
            beats.append({"local": round(tt - t, 3), "global": round(tt, 3),
                          "k": kk, "accent": ("phrase" if kk % 8 == 0 else
                                              "downbeat" if kk % 4 == 0 else
                                              "onbeat" if kk % 2 == 0 else "offbeat")})
            tt += beat
            kk += 1
        idx += 1
        name = f"seg{idx:02d}.mp3"
        _ffmpeg(["-ss", f"{t:.3f}", "-t", f"{end - t:.3f}", "-i", str(music),
                 "-q:a", "2", str(cuts / name)])
        manifest["segments"].append({"index": idx, "start": round(t, 3), "end": round(end, 3),
                                     "audio_file": f"cuts/{name}", "beats": beats,
                                     "lyric_events": []})
        k, t = kk, end
    (cuts / "cuts_manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=1),
                                             encoding="utf-8")
    return manifest


# ---------------- 舞蹈 H3 提示词（按 skills/h3-multimodal-prompt 契约） ----------------

def _fmt_beats(beats: list) -> str:
    accents = [b for b in beats if b["accent"] in ("phrase", "downbeat")]
    if not accents:
        return "steady beat grid"
    return ", ".join(f"{b['local']:.1f}s ({b['accent']})" for b in accents[:4])


def _compose_prompt(seg: dict, idx: int, total: int, n_refs: int,
                    has_audio: bool, base_prompt: str, prev_out: str,
                    hero_used: list) -> tuple:
    """Ref2VA 六段；返回 (prompt, 本段 out_state)。规则出处：skills/h3-multimodal-prompt。"""
    beats = seg.get("beats") or []
    dur = round(float(seg["end"]) - float(seg["start"]), 2)
    bpm = seg.get("_bpm")
    # 密度参考（dance-motion-system）：按速度选链数
    n_chains = 1 if (bpm and bpm < 80) else (2 if (bpm and bpm < 120) else 3)
    picks, state = [], prev_out
    for _ in range(n_chains):
        for c in CHAINS:
            if c[1] == state:
                picks.append(c)
                state = c[2]
                break
        else:
            c = CHAINS[len(picks) % len(CHAINS)]
            picks.append(c)
            state = c[2]
    if not picks:
        picks = [CHAINS[idx % len(CHAINS)]]
        state = picks[0][2]
    main_peak = next((b for b in beats if b["accent"] == "phrase"),
                     next((b for b in beats if b["accent"] == "downbeat"), None))
    camera = CAMERAS[idx % len(CAMERAS)]
    hero = ""
    if idx not in hero_used and len(hero_used) < 2 and main_peak:
        hero = (f" At {main_peak['local']:.1f}s execute one full spotting turn as the main peak "
                f"(axis fixed, braking into the next entry), then recover.")
        hero_used.append(idx)
    lyric = ""
    evs = seg.get("lyric_events") or []
    if evs:
        first = evs[0]
        lyric = (f" The sung line <d>[Chinese]{first.get('text', '')}</d> sounds at "
                 f"{float(first.get('local_start', 0)):.1f}s; let its emotion colour the phrase — "
                 f"do not turn lyric nouns into props or scenery.")
    refs_def, retention = [], []
    roles = ["identity and wardrobe authority (WHO)",
             "environment and lighting authority (WHERE)",
             "motion-quality and style reference (weak_reference)"]
    rels = ["fully_preserved", "partially_preserved - environment/lighting only", "weak_reference"]
    for i in range(n_refs):
        j = min(i, len(roles) - 1)
        refs_def.append(f"<Picture {i+1}>: {roles[j]}; "
                        f"do not import its frame edges, background or letterboxing.")
        retention.append(f"<Subject {i+1}> (from <Picture {i+1}>): {rels[j]} - "
                         + ("identity, face, hairstyle and full wardrobe are preserved exactly."
                            if j == 0 else "only the assigned role above is retained."))
    audio_def = ("\n<Audio 1>: the supplied music slice for this segment "
                 "(sole score source, segment-local)." if has_audio else "")
    body = (f"[Shot 1] Persistent engine: continuous groove breathing on the beat grid "
            f"({_fmt_beats(beats)}). Segment duration {dur}s. Entry state: {picks[0][1]}. "
            + " ".join(f"At {min(0.4 + j * max(0.8, dur / (n_chains + 1)), dur - 0.3):.1f}s "
                       f"perform {c[0]}." for j, c in enumerate(picks))
            + hero + lyric
            + f" Camera: {camera}; the camera response starts with the movement trigger it "
              f"answers, sharing one absolute segment-local timeline with the body."
            + (f" Outgoing state (hand-off to the next segment): {state} — do not reset to neutral."
               if idx < total else
               " Final segment: settle into a clear ending pose on the last accent."))
    parts = [
        "subject_definitions:\n" + "\n".join(refs_def) + audio_def,
        f"summary:\n{base_prompt} Dance phrase {idx}/{total}: {n_chains} motion chain(s) "
        f"locked to the segment beat grid, one main peak with recovery.",
        "retention_analysis:\n" + "\n".join(retention)
        + ("\n<Audio 1>: partially_copy - exact segment slice of the supplied track."
           if has_audio else "\nNo audio reference is supplied for this segment."),
        "detailed_description:\n" + body,
        "overall_soundscape:\nQuiet room tone; action-synchronous physical sounds only "
        "(soft footfalls, fabric swish kept subtle); no invented effects.",
        ("non_diegetic_music:\nNone beyond <Audio 1> (the supplied slice is the sole score)."
         if has_audio else
         "non_diegetic_music:\nNo supplied audio for this workflow; do not invent a track."),
    ]
    return "\n".join(parts), state


def _enhance_llm(prompts: list, refs_abs: list) -> tuple:
    """可选：LLM 逐段增强（settings.get_active() 有档案才走；失败回退程序版并标注）。"""
    try:
        from config import settings as wb_settings
        provider = wb_settings.get_active()
    except Exception:
        provider = None
    if not provider or not (provider.get("base_url") and provider.get("model")):
        return prompts, "未配置 LLM 档案——使用程序版提示词"
    from pipeline import prompt_enhance as pe
    out, first_err = [], None
    for i, p in enumerate(prompts):
        text, err = pe.enhance_prompt_sync(prompt=p, task_type="h3_segment",
                                           image_paths=[refs_abs[0]] if i == 0 and refs_abs else None,
                                           provider=provider, language="English")
        if err:
            first_err = first_err or err
            out.append(p)
        else:
            out.append(text)
    return out, (None if not first_err else f"部分段增强失败回退程序版：{first_err}")


def create_task(pid: str, *, images, music=None, video_file=None, lyrics_file=None,
                lyrics_text="", route="dance", seconds=12.5, base_prompt="",
                image_workflow=None, video_workflow=None,
                base_url="http://127.0.0.1:8188", project_file=None) -> dict:
    """images: [(filename, bytes)]; music/video_file/lyrics_file: (name, bytes) or None。

    通道 B 原生流程：歌曲识别→切割→逐段 H3 提示词→统一 Runner。
    用户最少只传：图片 + 音乐（或图片 + 视频，自动提取音频）。
    视频工作流缺省用工作台已导入的自定义视频工作流。"""
    if not SKILL_RUNNER.is_file():
        raise ValueError(f"统一 Runner 缺失：{SKILL_RUNNER}")
    root = PROJECTS_DIR / pid
    if not root.is_dir():
        raise ValueError(f"项目不存在：{pid}")
    stamp = time.strftime("%Y%m%d_%H%M%S")
    taskdir = root / "dance" / stamp
    (taskdir / "input" / "picture").mkdir(parents=True, exist_ok=True)
    (taskdir / "input" / "audio").mkdir(parents=True, exist_ok=True)
    (taskdir / "segments").mkdir(parents=True, exist_ok=True)
    (taskdir / "output").mkdir(parents=True, exist_ok=True)

    if project_file is not None:
        return _channel_a(taskdir, root, pid, stamp, project_file, base_url)

    # ---------- 通道 B：原生舞蹈流水线 ----------
    if not images:
        raise ValueError("请至少上传一张参考图片")
    if music is None and video_file is None:
        raise ValueError("请上传音乐，或上传视频（后端自动提取音频）")

    for name, data in images:
        (taskdir / "input" / "picture" / Path(name).name).write_bytes(data)
    refs_abs = [str(taskdir / "input" / "picture" / Path(n).name) for n, _ in images]

    _status(taskdir, status="analyzing", detail="歌曲识别中（BPM/节拍网格）")
    if music is not None:
        ext = Path(music[0]).suffix or ".mp3"
        audio_src = taskdir / "input" / "audio" / f"source{ext}"
        audio_src.write_bytes(music[1])
    else:
        vsrc = taskdir / "input" / "audio" / Path(video_file[0]).name
        vsrc.write_bytes(video_file[1])
        audio_src = taskdir / "input" / "audio" / "source.mp3"
        _extract_audio(vsrc, audio_src)

    analysis = _analyze(audio_src, taskdir)
    srt, lines = None, [ln.strip() for ln in lyrics_text.splitlines() if ln.strip()]
    if lyrics_file is not None:
        raw = lyrics_file[1].decode("utf-8", "replace")
        if Path(lyrics_file[0]).suffix.lower() == ".srt" or "-->" in raw:
            srt = taskdir / "lyrics.srt"
            srt.write_text(raw, encoding="utf-8")
        else:
            lines = [ln.strip() for ln in raw.splitlines() if ln.strip()] or lines
    if srt is None and lines:
        srt = taskdir / "lyrics_approx.srt"
        _srt_from_text(lines, float(analysis["duration"]), srt)
    _status(taskdir, status="cutting", detail=f"分段切割中（BPM {analysis.get('bpm')}）")
    manifest = _cut(audio_src, srt, analysis, taskdir)

    # 工作流：上传优先，缺省用工作台已导入的视频工作流；统一归一化成纯 API 图
    if video_workflow is not None:
        raw = taskdir / "input" / "workflow_upload.json"
        raw.write_bytes(video_workflow[1])
        graph = _load_graph(raw)
    elif DEFAULT_VWF.is_file():
        graph = _load_graph(DEFAULT_VWF)
    else:
        raise ValueError("未上传视频工作流，且工作台未导入自定义视频工作流（设置页导入后再试）")
    vwf = taskdir / "workflow.api.json"
    vwf.write_text(json.dumps(graph, ensure_ascii=False, indent=1), encoding="utf-8")
    vmap = _wf_map(graph)
    _validate_map(graph, vmap, ("prompt", "video_output"), "video")
    if vmap.get("image_input") is None:
        raise ValueError("视频工作流没有可识别的参考图输入（LoadImage/Ref2VA 槽位）——"
                         "无法注入参考图；请改用含参考图槽位的工作流")

    n_segs = len(manifest["segments"])
    prompts, prev_out, hero_used = [], "standing tall, weight centred", []
    for i, seg in enumerate(manifest["segments"]):
        seg["_bpm"] = analysis.get("bpm")
        p, prev_out = _compose_prompt(seg, i + 1, n_segs, len(images),
                                      vmap.get("audio_input") is not None,
                                      base_prompt.strip() or PROMPT_BASE, prev_out, hero_used)
        prompts.append(p)
    prompts, enh_note = _enhance_llm(prompts, refs_abs)
    for i, seg in enumerate(manifest["segments"]):
        seg["prompt"] = prompts[i]

    scenes = [{
        "id": f"S{s['index']:02d}", "prompt": s["prompt"],
        "seconds": round(float(s["end"]) - float(s["start"]), 2),
        "ref_files": [f"input/picture/{Path(n).name}" for n, _ in images],
        "audio_file": s.get("audio_file"), "file": f"segments/S{s['index']:02d}.mp4",
    } for s in manifest["segments"]]

    project = {"mode": "dance" if route == "dance" else "drama",
               "server": base_url,
               "video_workflow": "workflow.api.json",
               "video_map": vmap,
               "defaults": {"seed": 336, "fps": 24},
               "merged_file": "output/merged.mp4",
               "assets": [], "scenes": scenes}
    (taskdir / "project.json").write_text(json.dumps(project, ensure_ascii=False, indent=1),
                                          encoding="utf-8")
    policy = {"base_url": base_url, "auto_discovery": True, "interactive_fallback": False}
    cdir = os.environ.get("WB_COMFY_INPUT_DIR", "")
    if not cdir:
        for guess in (r"E:\comfycache\ComfyUI\ComfyUI\input",
                      r"D:\ComfyExe\workbench\services\h3-video-service\vendor\input"):
            if Path(guess).is_dir():
                cdir = guess
                break
    policy["comfy_input_dir"] = cdir
    (taskdir / "execution-policy.json").write_text(json.dumps(policy, ensure_ascii=False, indent=1),
                                                   encoding="utf-8")
    notes = [f"BPM {analysis.get('bpm')} / {n_segs} 段（节拍对齐，切点不进唱句）",
             enh_note or "提示词已按 skillpack 规则程序化生成"]
    if vmap.get("audio_input") is None:
        notes.append("警告：当前视频工作流没有音频输入节点——音频切片仅作节奏依据，不会进视频。")
    if not cdir and vmap.get("audio_input") is not None:
        notes.append("警告：未找到 ComfyUI input 目录（comfy_input_dir），音频无法注入，"
                     "请在 execution-policy.json 补填后重跑。")
    (taskdir / "README.txt").write_text("\n".join(notes) + "\n运行：python run_all.py\n",
                                        encoding="utf-8")
    shutil.copy2(SKILL_RUNNER, taskdir / "run_all.py")
    (taskdir / "plan.json").write_text(json.dumps(
        {"bpm": analysis.get("bpm"), "beat_sec": analysis.get("beat_sec"),
         "segments": [{"id": f"S{s['index']:02d}", "seconds": round(float(s["end"]) - float(s["start"]), 2),
                       "beats": len(s.get("beats") or []),
                       "lyric_lines": len(s.get("lyric_events") or [])} for s in manifest["segments"]],
         "notes": notes}, ensure_ascii=False, indent=1), encoding="utf-8")
    _status(taskdir, status="queued", task=stamp, segments=n_segs, pid=pid,
            source="native", bpm=analysis.get("bpm"), notes=notes)
    threading.Thread(target=_run_bg, args=(taskdir, base_url), daemon=True,
                     name=f"dance-{pid}-{stamp}").start()
    return {"task": stamp, "dir": str(taskdir.relative_to(root)).replace("\\", "/"),
            "segments": n_segs, "status": "queued", "source": "native",
            "bpm": analysis.get("bpm"), "notes": notes}


def _channel_a(taskdir: Path, root: Path, pid: str, stamp: str, project_file, base_url: str) -> dict:
    """通道 A：Skillpack 产物原样执行（分层：程序只执行，创作归 Skillpack/AI）。"""
    try:
        doc = json.loads(project_file[1].decode("utf-8"))
    except Exception as e:
        raise ValueError(f"project.json 解析失败：{e}")
    if not isinstance(doc, dict) or not doc.get("scenes"):
        raise ValueError("project.json 缺少 scenes——不是有效的 Skillpack 产物")
    (taskdir / "project.json").write_text(project_file[1], encoding="utf-8")
    (taskdir / "README.txt").write_text(
        "分层通道 A：本任务使用外部 AI（Skillpack）产出的 project.json 原样执行；\n"
        "导演台未做任何自动生成。工作流路径以 project.json 内的为准。\n", encoding="utf-8")
    shutil.copy2(SKILL_RUNNER, taskdir / "run_all.py")
    policy = {"base_url": base_url, "auto_discovery": True, "interactive_fallback": False}
    cdir = os.environ.get("WB_COMFY_INPUT_DIR", "")
    if not cdir:
        for guess in (r"E:\comfycache\ComfyUI\ComfyUI\input",
                      r"D:\ComfyExe\workbench\services\h3-video-service\vendor\input"):
            if Path(guess).is_dir():
                cdir = guess
                break
    policy["comfy_input_dir"] = cdir
    (taskdir / "execution-policy.json").write_text(
        json.dumps(policy, ensure_ascii=False, indent=1), encoding="utf-8")
    _status(taskdir, status="queued", task=stamp,
            segments=len(doc.get("scenes") or []), pid=pid, source="skillpack")
    threading.Thread(target=_run_bg, args=(taskdir, base_url), daemon=True,
                     name=f"dance-{pid}-{stamp}").start()
    return {"task": stamp, "dir": str(taskdir.relative_to(root)).replace("\\", "/"),
            "segments": len(doc.get("scenes") or []), "status": "queued", "source": "skillpack"}


def task_status(pid: str, task: str) -> dict:
    root = PROJECTS_DIR / pid
    if not root.is_dir():
        raise ValueError(f"项目不存在：{pid}")
    taskdir = root / "dance" / task
    sp = taskdir / "status.json"
    if not sp.is_file():
        raise ValueError(f"任务不存在：{task}")
    d = json.loads(sp.read_text(encoding="utf-8"))
    d["outputs"] = [str(p.relative_to(taskdir)).replace("\\", "/")
                    for p in sorted((taskdir / "segments").glob("*.mp4"))]
    mp4 = taskdir / "output" / "merged.mp4"
    if mp4.is_file():
        d["merged"] = f"dance/{task}/output/merged.mp4"
    plan = taskdir / "plan.json"
    if plan.is_file():
        d["plan"] = json.loads(plan.read_text(encoding="utf-8"))
    return d
