# -*- coding: utf-8 -*-
"""逐张补齐队列（真实 shuohao 契约版）。

导演层只发生成请求（P4：h3-image-service 冻结图执行）：
- 角色立绘 16:9  ← cast.json characters[].image.prompt（回填 image.file；三视图横版）
- 场景设定图 16:9 ← art.json scenes[].image.prompt（回填 image.file；设定图是资产，非首帧）
- 道具图 1:1     ← art.json props[].image.prompt（回填 image.file；与场景同一契约文件）
- 分镜宫格 16:9  ← storyboard.json segments[]（回填 gridImage；自适应宫格，2026-11-30
  关键帧概念退役——每段一张宫格图，LLM 先出 gridPlan 导演级镜头规划，图片模型
  只负责把镜头视觉化；refs=段级场景+人物+道具）
串行一段一段生成；分镜前置设定图；失败重试 1 次；跑完 unload。

count 增强（每条目生成 N 张）：
- count=1：行为与旧版完全一致（生成 1 张回填 file，契约条目不加任何新键）
- count>1：同一提示词出 N 张（种子互不相同），产物前缀 {id}_v{n}，file=最新一张，
  全部版本 append 进契约条目的 history 数组 [{file, seed, ts}, ...]——拆分树/资料库
  读 history 显示版本列表，「还原」= 把选中 history 项的 file 写回 file 字段。
"""

import json
import logging
import random
import re
import shutil
import threading
import time
from pathlib import Path

from robust import jobs as wb_jobs


log = logging.getLogger("workbench.imgqueue")

RATIO = {"character": "16:9", "scene": "16:9", "prop": "1:1", "grid": "16:9"}
# character 16:9（2026-11-29 用户定案）：角色图默认就是三视图横版三格，2:3 竖版装不下
# grid 16:9（2026-11-30 关键帧概念退役）：段级自适应分镜宫格图（contact sheet 横版）


_GPU_BUSY_WAIT_S = 15
_GPU_BUSY_MAX_WAIT_S = 600   # 10 分钟上限：孤儿执行（后端重启时服务端仍在算）最多这么久释放


def _execute_with_busy_wait(client, payload):
    """execute + GPU 忙等待 + **停止 = 杀引擎进程**（2026-11-29 用户定案）。

    execute 放后台线程，主线程轮询：引擎忙 → 每 15s 重发（上限 10 分钟）；
    用户停止 → 直接 taskkill 服务进程树（显存+内存 OS 级立即全释放，
    不搞「采样步后中止」的温和中断——那会让模型/内存残留几分钟）。
    服务是按需拉起的：下次生成 supervisor 自动重拉，代价只是重新装载。"""
    import threading
    box: dict = {}

    def _run():
        try:
            box["ok"] = client.execute(payload)
        except BaseException as e:                     # noqa: BLE001 —— 原样转交
            box["err"] = e

    t = threading.Thread(target=_run, daemon=True)
    t.start()
    deadline = time.monotonic() + _GPU_BUSY_MAX_WAIT_S
    interrupted = False
    while True:
        t.join(timeout=2.0)
        if not t.is_alive():
            if "err" not in box:
                return box["ok"]
            if getattr(box["err"], "code", "") != "MEDIA_GPU_BUSY" \
                    or time.monotonic() >= deadline:
                raise box["err"]
            wb_jobs.raise_if_cancelled()               # 等待期间停止 → 立即退出
            wb_jobs.logline(f"引擎忙（上次任务残留执行中）——{_GPU_BUSY_WAIT_S}s 后重试"
                            f"（上限 10 分钟，等待期可随时停止）")
            time.sleep(_GPU_BUSY_WAIT_S)
            box.clear()
            t = threading.Thread(target=_run, daemon=True)
            t.start()
            continue
        # 执行中：检查停止 → 直接杀引擎进程树（显存+内存立即全释放）
        try:
            wb_jobs.raise_if_cancelled()
        except Exception:
            if not interrupted:
                interrupted = True
                try:
                    from media.media_service_supervisor import kill_by_port
                    r = kill_by_port("image")
                    wb_jobs.logline(r.get("msg") or "生图引擎进程已终止——显存/内存立即释放"
                                    "（下次生成自动重拉，首张需重新装载）")
                except Exception:                      # noqa: BLE001 —— fail-open
                    pass
            raise
def _resolve_asset(project_root: Path, kind: str, key) -> Path | None:
    """cast/art 契约按 id/姓名定位资产当前 image.file（恒读当前指针——
    手动上传图天然优先；产物回填后引用自动跟随）。"""
    key = str(key or "").strip()
    if not key:
        return None
    # 2026-11-29 P2 道具接入修复：prop 曾误读 scenes 清单（永远解析不到）——
    # art.json 双清单按 kind 分流：character→cast.json；scene/prop→art.json 各自清单
    fp = project_root / ("cast.json" if kind == "character" else "art.json")
    if not fp.is_file():
        return None
    try:
        doc = _read(fp)
    except Exception:                                      # noqa: BLE001
        return None
    list_key = {"character": "characters", "scene": "scenes", "prop": "props"}.get(kind)
    arr = doc.get(list_key, []) if list_key else []
    for a in arr:
        if key in (a.get("id"), a.get("name")):
            f = ((a.get("image") or {}).get("file") or "")
            if f:
                p = project_root / f
                if p.is_file():
                    return p
    return None


def _prop_id_to_name(project_root: Path) -> dict[str, str]:
    """art.json props → {P编号: 显示名}（关键帧道具引用用）。"""
    fp = project_root / "art.json"
    try:
        doc = _read(fp)
    except Exception:                                      # noqa: BLE001
        return {}
    return {str(p.get("id")): str(p.get("name") or p.get("id"))
            for p in doc.get("props", []) if p.get("id")}


def _seg_props(project_root: Path, seg: dict) -> list[str]:
    """段 → 需要引用的道具显示名清单（2026-11-30 用户定案：宫格图自动引用道具）。

    决策序：宫格规划 LLM 的 panel 决策（gridPlan.panels[].props 并集）>
    段级声明 seg.props（分镜阶段就白名单收缩过的 P 编号，确定性基线）。
    两级都只做「声明 → 解析现存图」，缺失跳过，不猜语义不编造。"""
    names: list[str] = []
    plan = seg.get("gridPlan")
    if isinstance(plan, dict) and plan.get("panels"):
        for p in plan["panels"]:
            if isinstance(p, dict):
                for x in (p.get("props") or []):
                    s = str(x).strip()
                    if s and s not in names:
                        names.append(s)
        return names                       # 有 LLM 规划就尊重其道具决策（含空=无道具）
    ids = [str(x) for x in (seg.get("props") or []) if str(x).strip()]
    if not ids:
        return []
    id2name = _prop_id_to_name(project_root)
    return [id2name.get(i, i) for i in ids]


def _seg_refs(project_root: Path, seg: dict) -> list[dict]:
    """段 → 有序参考声明 [{kind, name, file 绝对路径}]（**顺序即服务端 Picture 编号**）。

    段级派生：场景 → 人物 → 道具（2026-11-30 关键帧退役后宫格图按段注入），
    与视频管线 Rev.3.0 官方注入口径严格一致。恒读 image.file 当前指针；
    缺失文件跳过（不回退文字、不编造）。
    2026-11-30 修复：场景名与 h3plan.seg_ref_plan 同源（seg.sceneId 为空时按
    sceneIndex 场序回填的 "scene Sxx"）——此前恒写「场景设定图」，声明名与
    视频管线声明行不一致，模型无法交叉对齐。"""
    project_root = Path(project_root)
    out: list[dict] = []
    try:
        from pipeline import h3plan
        scene_names, char_names, scene_files, char_files = h3plan.seg_ref_plan(project_root, seg)
    except Exception:                                      # noqa: BLE001
        return out
    for n, f in zip(scene_names, scene_files):
        out.append({"kind": "scene", "name": n,
                    "file": str((project_root / f).resolve())})
    for n, f in zip(char_names, char_files):
        out.append({"kind": "character", "name": n,
                    "file": str((project_root / f).resolve())})
    for n in _seg_props(project_root, seg):
        p = _resolve_asset(project_root, "prop", n)
        if p is not None:
            out.append({"kind": "prop", "name": n, "file": str(p.resolve())})
    return out[:16]


def _seg_refs_missing(project_root: Path, seg: dict) -> list[str]:
    """段 → 期望引用但设定图缺失的名字列表（段级口径：场景 + 出场人物 + 道具）。

    与 _seg_refs 同源互补：refs 收现存文件，本函数收「该有却没有」的——
    供 UI 依赖门提示（缺参考图 = 纯文生图无一致性锚定，如实告知不静默）。"""
    project_root = Path(project_root)
    missing: list[str] = []
    sid = str(seg.get("sceneId") or "")
    if sid and _resolve_asset(project_root, "scene", sid) is None:
        missing.append(f"场景 {sid}")
    chars = [c for c in (seg.get("characters") or [])
             if isinstance(c, str) and c.strip()]
    for c in chars:
        if _resolve_asset(project_root, "character", c) is None:
            missing.append(f"人物 {c}")
    for n in _seg_props(project_root, seg):
        if _resolve_asset(project_root, "prop", n) is None:
            missing.append(f"道具 {n}")
    return missing


# 尺寸解析已移交服务端目标模型档案（h3_shared/profile.py）——imgqueue 只发 ratio。


def _read(path: Path):
    return json.loads(path.read_text(encoding="utf-8"))


def _style_anchor_text(project_root: Path) -> str:
    """项目画风锚文本（出生设定 style.anchor）——统一画风词，契约缺词时出图补齐。"""
    try:
        pj_path = project_root / "project.json"
        if not pj_path.is_file():
            return ""
        return str(((_read(pj_path) or {}).get("style") or {}).get("anchor") or "").strip()
    except Exception:                                      # noqa: BLE001
        return ""


# 角色图默认三视图（2026-11-29 用户定案）：角色图默认就是三视图——要求拼进提示词全文，
# 生成与前端显示同源（前端 openWorkbench 预填同一份）。模板可在「提示词与规则微调」
# 弹窗单独编辑（存 projects/_overrides/char-image-template.txt；清空 = 不拼接）。
CHAR_SHEET_TEMPLATE_DEFAULT = (
    "THREE-VIEW CHARACTER MODEL SHEET (mandatory): one single 16:9 landscape canvas, "
    "three equal vertical panels separated by thin rules on a plain white background — "
    "LEFT: full-body front view, standing neutral A-pose, arms slightly away from body; "
    "CENTER: true 90-degree side-profile full body, same facing orientation; "
    "RIGHT: rear view full body. Identical face, hairstyle, outfit, colors, body "
    "proportions and height across all three views; both hands empty, naturally formed "
    "and fully visible — no props, no action poses (identity sheet only; held props / "
    "costume variants belong to separate story assets); PROPORTIONS ARE CRITICAL: "
    "no stretching, squashing or foreshortening, all three figures share the same "
    "ground line and total height; each figure occupies about 84-88 percent of the "
    "canvas height with clear headroom above and foot clearance below, never cropped "
    "at the ankles; footwear and both feet remain fully readable inside the canvas in "
    "every view; if the costume includes a long dress its hem ends at ankle level so "
    "the feet stay visible; full-length orthographic framing, not a portrait crop; "
    "clean flat studio lighting; orthographic "
    "model-sheet style, no background props, not a cinematic illustration. "
    "The image contains no text, letters, numbers, labels or captions — do not add "
    "FRONT / SIDE / BACK panel labels or any other lettering."
)


# 构图铁律（2026-11-30 用户实证定案）：角色图的景别/构图唯一归程序三视图模板——
# cast.image.prompt 是选角 LLM 自由文本，历来带 "Three-quarter bust view / waist-up /
# shallow depth of field" 一类构图尾巴，强暗示半身像构图，与后拼的全身三视图要求
# 正面冲突（模型优先听开头的景别 → 三视图全员无下半身）。在 cast.image.prompt 的
# 读出口统一剥离景别/构图/景深指令；灯光/背景词保留（与模板 clean flat studio
# lighting 同体系，无冲突）。lookbehind 保护 "(never a three-quarter view)" 一类
# 否定教学句（charassets 模板用语），即使误经此路径也不会被误伤。
_FRAMING_RE = re.compile(
    r"(?i)(?<!never a )(?<!not a )"
    r"\b(?:three[-\s]quarter\s+(?:bust\s+)?view|bust\s+(?:view|portrait|shot)|"
    r"waist[-\s]up(?:\s+(?:view|shot|portrait|framing))?|"
    r"head[-\s]and[-\s]shoulders\s+(?:bust\s+)?(?:portrait|view|shot)|"
    r"close[-\s]up\s+(?:portrait|headshot|view|shot)|"
    r"portrait\s+(?:framing|view|composition|shot)|"
    r"shallow\s+depth\s+of\s+field)\b,?\s*")


def strip_framing_directives(prompt: str) -> str:
    """剥离角色提示词里的景别/构图/景深指令（构图归程序三视图模板，见 _FRAMING_RE 注）。"""
    if not prompt or not _FRAMING_RE.search(prompt):
        return prompt
    out = _FRAMING_RE.sub(" ", prompt)
    out = re.sub(r"\s{2,}", " ", out)
    out = re.sub(r"\s+([,.])", r"\1", out)
    out = re.sub(r",\s*\.", ".", out)
    out = re.sub(r",\s*(?=,|$)", "", out)
    return out.strip().strip(",").strip()


def char_sheet_template(project_root: Path) -> str:
    """角色图三视图要求模板（微调覆盖 > 内置默认）。"""
    p = project_root.parent / "_overrides" / "char-image-template.txt"
    try:
        if p.is_file():
            return p.read_text(encoding="utf-8").strip()
    except Exception:                                      # noqa: BLE001
        pass
    return CHAR_SHEET_TEMPLATE_DEFAULT


def save_char_sheet_template(root_projects_dir: Path, text: str) -> None:
    """保存微调模板（空串 = 删除覆盖文件，回退默认）。"""
    d = root_projects_dir / "_overrides"
    d.mkdir(parents=True, exist_ok=True)
    p = d / "char-image-template.txt"
    if (text or "").strip():
        p.write_text(text.strip() + "\n", encoding="utf-8")
    elif p.is_file():
        p.unlink()


def _grid_panels_of(seg: dict) -> list[dict]:
    """段 → panel 规划（gridPlan 优先；缺失/失效时程序兜底 cuts 直转——不依赖
    先跑规划 job 也能出图，规划 job 只是质量提升）。"""
    plan = seg.get("gridPlan")
    if isinstance(plan, dict) and plan.get("panels"):
        return [p for p in plan["panels"] if isinstance(p, dict)]
    from pipeline import gridplan as _gp
    return _gp._program_panels(seg)


def _char_id_to_name(project_root: Path) -> dict[str, str]:
    """outline 角色 id → 显示名（panel 计划 characters 编号 C01 → 陈清）。

    2026-11-30 替罪羊实证：宫格 INPUT 里 "characters: C01、C04" 与参考声明块
    "Character design sheet: 陈清/李传芳" 完全对不上号——模型不知道 C01 是谁，
    人物一致性锚定断裂。渲染端统一解析为显示名，与 Picture 声明名严格一致。"""
    fp = Path(project_root) / "outline.json"
    try:
        doc = _read(fp)
    except Exception:                                      # noqa: BLE001
        return {}
    return {str(c.get("id")): str(c.get("name") or c.get("id"))
            for c in doc.get("characters", []) if c.get("id")}


def _grid_prompt(project_root: Path, seg: dict) -> str:
    """段 → 宫格出图提示词（全局模板 + INPUT 数据块；panel 计划是导演权威，
    图片模型只负责视觉化）。refs 的 Picture 声明由服务端档案自动编译追加。
    characters/props 编号在渲染端解析为显示名（与声明块同源对齐）；
    SCREENPLAY 过 clean_cut_text 清洗（剥景别前缀/修重复词）。"""
    from pipeline import gridplan as _gp
    template = _gp.grid_template(project_root)
    seconds = sum(float(c.get("seconds") or 0)
                  for c in seg.get("cuts", []) if isinstance(c, dict))
    # 2026-12-01 Rev.1.0 §4.2：时间码/编号是生产元数据，不进图像提示词——
    # SCREENPLAY 行剥 [00] (2.5s) 前缀，只留画面叙事文本。
    screenplay = "\n".join(
        f"- {_gp.clean_cut_text(c.get('frameBrief') or c.get('frame') or c.get('action') or '')}"
        for c in seg.get("cuts", []) if isinstance(c, dict))
    try:
        aspect = (_read(project_root / "project.json") or {}).get("aspect") or "9:16"
    except Exception:                                      # noqa: BLE001
        aspect = "9:16"
    _n_panels = len(_grid_panels_of(seg))
    _sheet = _gp.sheet_layout(_n_panels, aspect)
    c2n = _char_id_to_name(project_root)
    p2n = _prop_id_to_name(project_root)

    def _disp(names, mapping) -> str:
        out = []
        for x in (names or []):
            s = str(x).strip()
            if s:
                out.append(mapping.get(s, s))
        return "、".join(out) or "-"

    def _compact(v) -> str:
        """blocking/camera 结构 → 紧凑单行文本（dict → k=v 分号串；str 原样）。"""
        if isinstance(v, dict):
            parts = []
            for k, x in v.items():
                x = str(x).strip()
                if x:
                    parts.append(f"{k}={x}")
            return "; ".join(parts)
        return str(v or "").strip()

    lines = []
    for i, p in enumerate(_grid_panels_of(seg)):
        lines.append(_gp._SEG_PANEL_FMT.format(
            idx=i + 1,
            t0=round(float(p.get("t0") or 0), 2), t1=round(float(p.get("t1") or 0), 2),
            shot=str(p.get("shot") or ""), action=str(p.get("action") or ""),
            composition=_gp.composition_en(p.get("composition")),
            transition=str(p.get("transition") or "hard_cut"),
            chars=_disp(p.get("characters"), c2n),
            props=_disp(p.get("props"), p2n),
        ))
        # 导演调度层（2026-11-30 升级）：LLM 规划产出的 blocking/camera/coverage
        # 忠实渲染进出图 INPUT——图片模型只执行调度，无权自行发明站位/运镜。
        # 程序兜底 panels 没有这些字段 → 不渲染（诚实：缺数据不造假）。
        for _key, _label in (("coverage", "coverage"), ("blocking", "blocking"),
                             ("camera", "camera")):
            _txt = _compact(p.get(_key))
            if _txt:
                lines.append(f"  {_label}: {_txt}")
    notes = str(seg.get("notes") or "").strip() or "(none)"
    return (template.rstrip()
            + "\n\n## INPUT\n"
            + f"SEGMENT ID: {seg.get('id')}\n"
            + f"SEGMENT DURATION: {seconds:g} seconds\n"
            + f"SHEET LAYOUT: exactly {_n_panels} panels, {_sheet['desc']}; "
            f"overall sheet aspect ratio {_sheet['sheet_ratio']}; "
            f"each panel keeps the visual framing of {aspect}\n"
            + f"PANEL (VIDEO) ASPECT RATIO: {aspect}\n"
            + f"DIRECTORIAL NOTES: {notes}\n"
            + "SCREENPLAY / SEGMENT STORY:\n" + screenplay + "\n"
            + "PANEL PLAN (directorial authority — render in this order; "
            "blocking/camera/coverage fields are mandatory staging, do not invent your own):\n"
            + "\n".join(lines))


# 画风锚定设计定案（2026-11-30，替代原 #9 锚图注入方案）：
# **画风唯一生成通道 = style.anchor 文本**（run() 里拼进提示词），锚点图永不进 refs。
# 设计根因：图像 conditioning 是内容+风格不可分的混合体——锚图若是人物特写/带字幕
# 水印的截图，人脸与版面信号必然渗进所有 kind 的出图（夏姬 S06 场景混入角色效果
# 案例），声明块"只迁画风不迁内容"约束不可靠。职责分离：人物/场景/道具一致性归
# 各自设定图 refs（实体对实体），画风归文本（纯文本无内容污染可能）。锚点图仅作
# 蒸馏输入（api.py /style-anchor/distill 看图产出文本），不再是生成参考。


def _write(path: Path, obj) -> None:
    path.write_text(json.dumps(obj, ensure_ascii=False, indent=1), encoding="utf-8")


def _now() -> str:
    return time.strftime("%Y-%m-%d %H:%M:%S")


def _append_history(entry: dict, records: list[dict]) -> None:
    """条目 history 版本链 append（每次生成都追加；异型脏数据兜底重置为列表）。"""
    hist = entry.get("history")
    if not isinstance(hist, list):
        hist = []
    hist.extend(records)
    entry["history"] = hist


def _archive_displaced(entry: dict, old_file: str | None, root: Path) -> None:
    """被顶掉的当前图兜底入链（2026-11-30 用户反馈「生成新图后旧版本消失」）：
    重生成/手动上传把 file 指针换成新图时，若旧图不在 history 链里
    （首版从未入链），先补一条基础版本记录（seed 未知、ts 取文件 mtime），
    旧图永远可回溯、不再从版本列表里消失。"""
    old_file = str(old_file or "")
    if not old_file:
        return
    hist = entry.get("history")
    hist = hist if isinstance(hist, list) else []
    if any(str(h.get("file") or "") == old_file for h in hist):
        return                                  # 已在链里（正常重生成语义）
    p = root / old_file
    ts = None
    if p.is_file():
        ts = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(p.stat().st_mtime))
    hist.insert(0, {"file": old_file, "seed": None, "ts": ts})
    entry["history"] = hist


def _hist_n(entry: dict, file: str | None) -> int:
    """版本计数（重生成文件名 _v{n+1} 用）：链长 + 当前图未入链的基础版本 1。

    collect 阶段算好带给 run()——保证「文件名序号」与「链内版本序」一致：
    基础版本占 1 号，重生成从 2 号起递增。"""
    hist = entry.get("history")
    hist = hist if isinstance(hist, list) else []
    n = len(hist)
    f = str(file or "")
    if f and not any(str(h.get("file") or "") == f for h in hist):
        n += 1
    return n


def collect(project_root: Path, kind: str, *, include_done: bool = False,
            count: int = 1) -> list[dict]:
    """逐条提取队列项：kind ∈ character | scene | prop | grid。

    include_done=True 连同已生成的一起提取（编排库单卡「重生成」语义用）；
    默认只回待补齐项（断点续跑）。
    grid：每段一个条目（段级自适应分镜宫格图；gridPlan 缺失时程序兜底 panels）。
    count：每条目计划生成张数，盖章到每个队列项的 "count" 键（调用方可用它算
    总量=条目数×count；run() 会把自己的 count 透传进来）。
    """
    n = max(1, int(count))
    items = []
    if kind == "character":
        cast = _read(project_root / "cast.json")
        for ch in cast.get("characters", []):
            img = ch.get("image") or {}
            if not img.get("prompt"):
                continue
            items.append({"id": ch["name"], "prompt": strip_framing_directives(img["prompt"]),
                      "file": img.get("file"), "src": cast, "src_path": project_root / "cast.json",
                      "history_n": _hist_n(ch, img.get("file")),
                      "count": n})
    elif kind == "scene":
        art = _read(project_root / "art.json")
        for sc in art.get("scenes", []):
            img = sc.get("image") or {}
            if not img.get("prompt"):
                continue
            items.append({"id": sc["id"], "prompt": img["prompt"],
                      "file": img.get("file"), "src": art, "src_path": project_root / "art.json",
                      "history_n": _hist_n(sc, img.get("file")),
                      "count": n})
    elif kind == "prop":
        art = _read(project_root / "art.json")
        for pr in art.get("props", []):
            img = pr.get("image") or {}
            if not img.get("prompt"):
                continue
            items.append({"id": pr["id"], "prompt": img["prompt"],
                      "file": img.get("file"), "src": art, "src_path": project_root / "art.json",
                      "history_n": _hist_n(pr, img.get("file")),
                      "count": n})
    elif kind == "grid":
        sb = _read(project_root / "storyboard.json")
        for ep in sb.get("episodes", []):
            for seg in ep.get("segments", []):
                if not isinstance(seg, dict) or not seg.get("cuts"):
                    continue
                seconds = sum(float(c.get("seconds") or 0)
                              for c in seg.get("cuts", []) if isinstance(c, dict))
                try:
                    _aspect = (_read(project_root / "project.json") or {}).get("aspect") or "9:16"
                except Exception:                              # noqa: BLE001
                    _aspect = "9:16"
                _panels_n = len(_grid_panels_of(seg))
                item = {"id": seg.get("id", ""),
                        "prompt": _grid_prompt(project_root, seg),
                        "file": seg.get("gridImage"), "seg": seg,
                        "src": sb, "src_path": project_root / "storyboard.json",
                        "history_n": _hist_n(seg, seg.get("gridImage")),
                        "seconds": seconds, "count": n,
                        # Rev.1.0 §11：整图画幅按单格画幅×行列计算（≠单格比例）
                        "ratio": _gp.sheet_layout(_panels_n, _aspect)["sheet_ratio"]}
                refs = _seg_refs(project_root, seg)
                if refs:
                    item["refs"] = refs         # 图生图：引用人物/场景/道具设定图
                miss = _seg_refs_missing(project_root, seg)
                if miss:
                    item["refs_missing"] = miss   # 期望引用但缺失（UI 依赖门数据源）
                items.append(item)
    if not include_done:
        items = [it for it in items if not it.get("file")]   # 已补齐跳过（断点续跑）
    return items


def _normalize_extra_refs(project_root: Path, extra_refs) -> list[dict]:
    """GW @ 引用归一化：[{kind,name,file}] → 绝对路径现存项（缺失跳过，不编造）。"""
    root = Path(project_root)
    out, seen = [], set()
    for r in (extra_refs or []):
        if not isinstance(r, dict):
            continue
        kind = str(r.get("kind") or "")
        name = str(r.get("name") or "")
        f = str(r.get("file") or "").strip()
        p_ = None
        if f:
            p_ = Path(f) if Path(f).is_absolute() else root / f
        if p_ is None or not p_.is_file():
            p_ = _resolve_asset(root, kind, name)   # 前端只给名字时按契约回查
        if p_ is None or not p_.is_file():
            continue
        key = str(p_.resolve())
        if key in seen:
            continue
        seen.add(key)
        out.append({"kind": kind, "name": name, "file": str(p_.resolve())})
    return out[:16]


def resolve_at_mentions(project_root: Path, prompt: str) -> tuple[str, list[dict]]:
    """服务端 @ 引用兜底解析（2026-11-29 统一规则：**@ 永不发给模型**）。

    任何终稿/默认提示词里用户写的 `@名称` → cast/art 契约回查（角色/场景/道具，
    恒读 image.file 当前指针）→ refs（去重，按出现顺序）；已解析的 `@名称` 从
    文本剥掉 @ 只留名称；解析不到现存图的 @ 诚实保留原样（不编造）。
    返回 (clean_prompt, refs=[{kind, name, file}])。前端显式 refs 仍优先——
    调用方按 file 去重合并（前端 @ 与服务端兜底同源，天然重叠）。"""
    root = Path(project_root)
    text = str(prompt or "")
    refs: list[dict] = []
    seen: set[str] = set()

    def _sub(m: "re.Match") -> str:
        raw = m.group(1)
        # 尾随标点不属于引用名（"@S01," 的名字是 S01）：剥离后保留在文本里
        mt = re.search(r"[,.，。;；:：!！?？)）'\"》]+$", raw)
        name, punct = (raw[:mt.start()], raw[mt.start():]) if mt else (raw, "")
        for kind in ("character", "scene", "prop"):
            p = _resolve_asset(root, kind, name)
            if p is not None:
                key = str(p.resolve())
                if key not in seen:
                    seen.add(key)
                    refs.append({"kind": kind, "name": name, "file": str(p.resolve())})
                return name + punct                # 剥 @ 只留名称
        return m.group(0)                       # 解析不到：诚实保留 @名称
    out = _AT_MENTION_RE.sub(_sub, text)
    return out, refs[:16]


_AT_MENTION_RE = re.compile(r"@([^\s@<]+)")


def run(project_root: Path, kind: str, *, base: int | None = None,
        unload_after: bool = True, progress=None, only_id: str | None = None,
        prompt_override: str | None = None,
        ratio: str | None = None, seed: int | None = None, count: int = 1,
        megapixels: float | None = None,
        extra_refs: list | None = None,
        cancel_check=None) -> dict:
    """一段一段生成 + 逐张回填 file 字段（P4：出图走 h3-image-service）。

    only_id：编排库单卡「点击即生成」——只跑这一条；已有图的条目按重生成处理
    （新图落新文件名，回填覆盖 file）。prompt/ratio/seed 为本次运行覆盖
    （编排库详情面板参数行下发，只随本次生效，不写回契约声明）。
    count：每条目生成张数（批量队列同样生效，总量=条目数×count）。
    - 1：单张回填 file，契约条目不加任何新键；
    - >1：同一提示词出 N 张，种子互不相同（seed 未指定时随机取一次基种子，
      变体 n 用 基种子+n-1；指定 seed 时 v1 恰好=seed），产物前缀 {id}_v{n}，
      file=最新一张，全部版本 append 进契约条目 history=[{file, seed, ts},...]。
    执行：h3-image-service 串行逐张（服务内部 GPU 互斥）；采样参数由服务冻结图固定。
    base：遗留签名兼容参数（面积档位）——尺寸决定权已移交服务端目标模型档案
    （h3_shared/profile.py 按 ratio 官方表解析），本参数不再参与解析。
    grid 条目自动携带 refs（段级场景/人物/道具设定图，恒读 image.file 当前指针）走图生图。
    """
    count = max(1, int(count if count is not None else 1))   # 旧调用方不传 count → 旧路径单张（兼容）
    items = collect(project_root, kind, include_done=bool(only_id), count=count)
    # 画风锚点图不再注入 refs（2026-11-30 设计定案见文件头「画风锚定设计定案」）
    # ——画风由 style.anchor 文本承载（_engine_gen 里统一画风后缀），refs 只含实体设定图。
    # GW @ 引用（2026-11-28）：提示词里 @ 的资产 → 显式 refs 前置（用户点名 > 剧情派生，
    # 与 cut.refs 显式声明同语义）；按文件去重合并。
    extra = _normalize_extra_refs(project_root, extra_refs)
    if extra:
        for it in items:
            merged = list(extra)
            have = {r.get("file") for r in merged}
            for r in (it.get("refs") or []):
                if r.get("file") not in have:
                    merged.append(r)
                    have.add(r.get("file"))
            it["refs"] = merged[:16]
    if only_id:
        items = [it for it in items if it["id"] == only_id]
        if not items:
            return {"kind": kind, "total": 0, "ok": 0, "failed": 0, "results": [],
                    "message": f"队列里没有 id={only_id} 的条目（检查源契约文件）"}
    if not items:
        return {"kind": kind, "total": 0, "ok": 0, "failed": 0, "results": []}

    # P4 新版执行模式（2026-11-28）：出图走 h3-image-service（HTTP 客户端）。
    # 中性契约：prompt + ratio + refs（+ seed）——尺寸解析与 <Picture n> 编译在
    # 服务端目标模型档案（h3_shared/profile.py），契约层永不含模型语法。
    from media.media_service_supervisor import ensure_service
    # 引擎装载期上报（2026-11-29）：ensure_service 冷拉起/装载可达 180s+，
    # 期间没有进度点会被调度中心误判「排队」——先报一步再拉起
    try:
        wb_jobs.report("imgqueue", "启动引擎", 0, 1,
                       f"拉起图片服务/装载模型（冷启动可达数分钟）· kind={kind}")
    except Exception:                                  # noqa: BLE001 —— 无 job 上下文静默
        pass
    client = ensure_service("image")                # 没起就拉起（vendor/fixture 跟配置）
    # 分辨率面积 MP：请求级覆盖 > 项目出生设定（project.json resolution.image_mp）> None（服务端默认）
    if megapixels is None:
        _pj = project_root / "project.json"
        if _pj.is_file():
            megapixels = ((_read(_pj) or {}).get("resolution") or {}).get("image_mp")
        # 资产档微调（2026-11-30 用户定案：资产=视频参考，1MP 基准；角色三视图例外）：
        # 角色图是身份锚定源且 16:9 三等分面板预算小（1MP 时仅 ~437×736/面板），
        # 抬到 2MP 保证面板细节；场景/道具/宫格整帧消费，跟项目默认即可。
        if kind == "character":
            try:
                megapixels = max(float(megapixels or 0), 2.0)
            except (TypeError, ValueError):
                megapixels = 2.0

    style_text = _style_anchor_text(project_root)

    def _engine_gen(item_id: str, prompt_: str, ratio_: str, vseed,
                    vpfx: str, refs: list[dict] | None = None) -> dict:
        if style_text and style_text.lower() not in str(prompt_).lower():
            prompt_ = prompt_ + "\n\n统一画风（项目锚定，必须遵守）: " + style_text
        if refs:
            payload = client.build_image_edit(prompt_, refs, ratio=ratio_, seed=vseed,
                                              megapixels=megapixels)
        else:
            payload = client.build_text_to_image(prompt_, ratio=ratio_, seed=vseed,
                                                 megapixels=megapixels)
        payload["_tag"] = (wb_jobs.current_job() or {}).get("jobId") or ""   # 引擎卡任务追溯
        result = _execute_with_busy_wait(client, payload)
        src = client.artifact_file(result)
        # 服务产物 → 项目 images/<kind>/（项目相对路径回填，产物不留在服务暂存区）
        dst = out_dir / f"{Path(vpfx).name}{src.suffix.lower()}"
        shutil.copyfile(src, dst)
        out = {"ok": True, "file": dst.relative_to(project_root).as_posix()}
        # P3 诚实原则（2026-11-29）：generic 档案没有参考图注入通道——refs 只计数
        # 不生效。服务端 compiled 遥测带 refs_effect="ignored" → 逐字面上报 UI。
        compiled = ((result.get("artifact") or {}).get("compiled") or {})
        if refs and compiled.get("refs_effect") == "ignored":
            out["refs_note"] = (f"当前模型档案 {compiled.get('profile', 'generic')} "
                                "不支持参考图注入——本次参考图未生效（提示词直通）")
        return out

    out_dir = project_root / "images" / kind
    out_dir.mkdir(parents=True, exist_ok=True)
    results = []
    for i, it in enumerate(items, 1):
        if cancel_check:
            cancel_check()                      # 停止安全点：条目边界（已完成条目保留）
        if progress:
            progress(i, len(items), it["id"])
        prompt = prompt_override if prompt_override else it["prompt"]
        # 角色图默认三视图（2026-11-29 用户定案）：契约默认提示词后拼三视图要求全文
        # （与前端生成台预填显示同源）；prompt_override 是用户在生成台看到的全文——不再重复拼
        if kind == "character" and not prompt_override \
                and "THREE-VIEW CHARACTER MODEL SHEET" not in prompt:
            _tv = char_sheet_template(project_root)
            if _tv:
                prompt = prompt.rstrip() + "\n\n" + _tv
        # 服务端 @ 兜底解析（@ 永不发给模型）：契约默认/保存的提示词里也可能有 @
        if "@" in prompt:
            prompt, _at_refs = resolve_at_mentions(project_root, prompt)
            if _at_refs:
                _have = {str(Path(r["file"]).resolve()) for r in (it.get("refs") or [])}
                _add = [r for r in _at_refs
                        if str(Path(r["file"]).resolve()) not in _have]
                if _add:
                    it["refs"] = (_add + list(it.get("refs") or []))[:16]
        # 版本化重生成（2026-11-30 用户反馈「重新生成只看到老图」）：目标位已有图时
        # 同名覆盖 → URL 不变 + 浏览器缓存 → UI 永远显示旧图，且旧图丢失违背
        # 「历史版本」承诺。修复：凡重生成（file 指针已存在）一律 _v{n} 递增命名 +
        # history append（n=已有版本链长度+1，count>1 连号不覆盖旧版本文件）。
        prev_n = int(it.get("history_n") or 0)
        if count <= 1 and it.get("file"):
            _seed1 = seed if seed is not None else random.getrandbits(53)
            variant_specs = [(f"{kind}/{it['id']}_v{prev_n + 1}", _seed1)]
        elif count <= 1:
            variant_specs = [(f"{kind}/{it['id']}", seed)]       # (prefix, seed)：旧路径原样
        else:
            base_seed = seed if seed is not None else random.getrandbits(53)
            variant_specs = [(f"{kind}/{it['id']}_v{prev_n + v}", base_seed + v - 1)
                             for v in range(1, count + 1)]
        variants, errors, result = [], [], None
        for v, (vpfx, vseed) in enumerate(variant_specs, 1):
            if cancel_check:
                cancel_check()                  # 停止安全点：每张边界（×N 中断已完成张保留，file 回填不变）
            # meta.project_root 必带（项目化隔离）：适配层引擎产出后搬进 projects/<pid>/images/<kind>/，
            # 回填 file 记项目相对路径——产物永不留在全局 output 暂存区
            attempt, r = 0, None
            while attempt <= 1:
                attempt += 1
                try:
                    r = _engine_gen(it["id"], prompt,
                                    it.get("ratio") or ratio or RATIO[kind], vseed, vpfx,
                                    refs=it.get("refs"))
                    r = {**r, "attempts": attempt}
                    break
                except NotImplementedError:
                    raise
                except wb_jobs.JobCancelled:
                    raise                        # 用户停止：透传（job 终态=cancelled，2026-11-29 修复——曾被逐条 except 吞成「失败」）
                except Exception as e:  # noqa: BLE001
                    r = {"ok": False, "error": f"{type(e).__name__}: {e}", "attempts": attempt}
                    log.error("出图失败 %s(第%d张/第%d次): %s", it["id"], v, attempt, r["error"])
            if count <= 1:
                result = r                        # count=1：引擎结果原样透传（含 attempts/size）
            elif r and r.get("ok"):
                variants.append({"file": r["file"], "seed": vseed, "ts": _now()})
            elif r and r.get("error"):
                errors.append(f"v{v}: {r['error']}")
        if count <= 1:
            if result and result.get("ok"):
                if it.get("file"):
                    # 重生成：版本链 append（file=新版本文件，旧版本留在 history）
                    _hist = backfill_one(it, result["file"], history_add=[
                        {"file": result["file"], "seed": variant_specs[0][1],
                         "ts": _now()}])
                else:
                    _hist = backfill_one(it, result["file"])
                # history=回填后的完整链（含基础版本）——前端单张生成也能立即刷新版本计数
                results.append({"id": it["id"], **(result or {}), "history": _hist or []})
            else:
                results.append({"id": it["id"], **(result or {})})
        else:
            if variants:                          # 有成功就回填（部分失败不丢已出图，断点续跑语义）
                _hist = backfill_one(it, variants[-1]["file"], history_add=variants)
            entry = {"id": it["id"], "count": count, "ok": len(variants) == count,
                     "file": variants[-1]["file"] if variants else None,
                     "history": _hist if _hist else variants}
            if errors:
                entry["error"] = "；".join(errors)
            results.append(entry)
        # grid 条目附 refs 溯源（用了哪些参考图 / 缺了哪些）——UI 与产物审计可查证
        if kind == "grid" and results:
            last = results[-1]
            if it.get("refs"):
                last["refs"] = [r["name"] for r in it["refs"]]
            if it.get("refs_missing"):
                last["refs_missing"] = it["refs_missing"]

    n_ok = sum(1 for r in results if r.get("ok"))
    return {"kind": kind, "total": len(results), "ok": n_ok,
            "failed": len(results) - n_ok, "results": results}


_BACKFILL_LOCK = threading.Lock()      # 契约读-改-写串行化（2026-11-30 丢失更新教训：
                                       # 并发 backfill 用旧快照覆盖 file 指针——同进程内必须串行）


def backfill_one(item: dict, file: str, *, history_add: list[dict] | None = None) -> list | None:
    """把产物路径写回源 JSON 的 file 字段（宫格=segment.gridImage）。

    history_add=None（count=1 旧语义）：只回填 file，契约条目不加任何新键；
    history_add=[{file, seed, ts},...]（count>1 版本链语义）：append 进契约条目
    的 history 数组（每次生成追加，file 始终=最新一张）。
    返回值：回填后该条目的**完整** history 链（含基础版本兜底入链的记录）——
    job results 透传给前端，单张生成也能立即刷新版本计数（2026-11-30 用户反馈
    「生成完成 UI 一直显示共 1 版」：count=1 结果此前不含 history，前端无从回填）；
    条目没找到时返回 None。
    """
    with _BACKFILL_LOCK:               # 读-改-写原子：并发 job 线程的回填不互相覆盖
        return _backfill_one_locked(item, file, history_add=history_add)


def _backfill_one_locked(item: dict, file: str, *, history_add=None) -> list | None:
    src_path: Path = item["src_path"]
    obj = _read(src_path)
    root = src_path.parent
    matched_hist: list | None = None      # 命中条目回填后的完整版本链（透传给前端）
    if item["src_path"].name == "storyboard.json":
        for ep in obj.get("episodes", []):
            for seg in ep.get("segments", []):
                if seg.get("id") == item["id"]:
                    _archive_displaced(seg, seg.get("gridImage"), root)
                    seg["gridImage"] = file
                    if history_add:
                        _append_history(seg, history_add)
                    matched_hist = seg.get("history") if isinstance(seg.get("history"), list) else []
    elif "characters" in obj:
        for ch in obj["characters"]:
            if ch["name"] == item["id"]:
                _archive_displaced(ch, (ch.get("image") or {}).get("file"), root)
                ch.setdefault("image", {})["file"] = file
                if history_add:
                    _append_history(ch, history_add)
                matched_hist = ch.get("history") if isinstance(ch.get("history"), list) else []
    elif "scenes" in obj or "props" in obj:
        # art.json 双清单：场景与道具共用一个契约文件（按 id 在两清单里定位）
        hit = None
        for sc in obj.get("scenes", []):
            if sc.get("id") == item["id"]:
                hit = sc
                break
        if hit is None:
            for pr in obj.get("props", []):
                if pr.get("id") == item["id"]:
                    hit = pr
                    break
        if hit is not None:
            _archive_displaced(hit, (hit.get("image") or {}).get("file"), root)
            hit.setdefault("image", {})["file"] = file
            if history_add:
                _append_history(hit, history_add)
            matched_hist = hit.get("history") if isinstance(hit.get("history"), list) else []
    _write(src_path, obj)
    log.info("回填 %s → %s%s", item["id"], file,
             f"（history +{len(history_add)}）" if history_add else "")
    return matched_hist
