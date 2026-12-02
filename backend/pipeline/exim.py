# -*- coding: utf-8 -*-
"""外部物料往返（导出/导入物料包）。

用户需求：网页展示提示词和 JSON → 用户在外部模型生成全部物料 → 导入一段完整 JSON 回来。

导出 export_bundle(pid)：把本项目全部契约（outline / cast / art / script / storyboard /
voice manifest）合并成一段完整 JSON，附 pending 待生成物料清单（类型/提示词/比例）——
一段拿走就能在外部模型把物料全部生成的完整包。

导入 import_bundle(pid, bundle)：**白名单回填**（用户定稿原则：外部数据不覆盖门内权威字段）：
- 只接受产物引用字段：角色/场景/道具 image.file、分镜段 gridImage、配音行 file，
  以及随包 base64 物料（解码写入 projects/<pid>/imports/<类型>/，引用指向它）
- 可选内容覆盖（cast_override / art_override / storyboard_override = 完整契约对象）：
  剥掉引用字段后与磁盘内容一致 → 直接采用（内容没变，不折腾质量门）；
  不一致 → 必须先过本项目对应质量门（shuohao skill 原版 validate），过门才落盘
- project.json 出生设定（aspect/tier/maxShotSeconds）与 outline / script 永不从包导入
- 逐项校验：引用文件必须存在且在项目目录内（禁绝对路径 / .. / 越权）；base64 解码失败即拒；
  引用目标（name / id / idx）必须能在本项目契约里对上号
- 先全量校验、后一次性落盘（原子）；返回回填统计

导入包结构（与导出包同构；引用段只读白名单字段，其余字段一律忽略）：
{
  "version": 1,
  "project": {"pid": "项目名"},                     # 可选；携带且与目标不符 → 拒收
  "characters":   [{"name": "白素贞", "image": {"file": "images/character/x.png",
                                              "data": "<base64 可选>"}}],
  "art":     {"scenes": [{"id": "S01", "image": {"file": ..., "data": ...}}],
              "props":  [{"id": "P01", "image": {"file": ..., "data": ...}}]},
  "storyboard":   {"episodes": [{"ep": 1, "segments": [{"id": "E01-01",
                    "segments": [{"gridImage": "images/grid/x.png", "data": null}]}]}]},
  "voice_manifest": {"episodes": [{"ep": 1, "lines": [{"idx": "E01-L0001",
                     "file": "voice/ep01/E01-L0001.mp3", "data": "<base64>"}]}]},
  "cast_override" / "art_override" / "storyboard_override": {完整契约对象，内容覆盖需过质量门}
}
"""

import base64
import copy
import json
import logging
import os
import re
import tempfile
from pathlib import Path

from robust import errors as wb_errors

PROJECTS_DIR = Path(os.environ.get("WB_PROJECTS_DIR") or Path(__file__).parent.parent.parent / "projects")
from pipeline import novel
from pipeline import project as pj

log = logging.getLogger("workbench.exim")

BUNDLE_VERSION = 1

# 各物料类型的出图比例（与 imgqueue 对齐；道具参考图内部队列不产，给 1:1 参考图默认值）
RATIO = {"character": "2:3", "scene": "16:9", "prop": "1:1"}

# base64 物料允许的扩展名（条目 ext 字段可显式指定；否则按字节魔数嗅探）
ALLOWED_EXT = {"png", "jpg", "jpeg", "webp", "gif", "bmp", "mp3", "wav", "m4a", "ogg"}

# 引用条目白名单字段（用户定稿原则：除此之外的字段一律忽略，永不落盘）
REF_FIELDS = ("file", "gridImage", "data", "ext")

_STATS_KEYS = {"character_image": "characters", "scene_image": "scenes",
               "prop_image": "props", "grid": "grids", "voice": "voice_lines"}

_UNSAFE_RE = re.compile(r'[\\/:*?"<>|\x00-\x1f]')


def _read(path: Path):
    return json.loads(path.read_text(encoding="utf-8"))


def _write(path: Path, obj) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(obj, ensure_ascii=False, indent=1), encoding="utf-8")


def _load_or_none(path: Path):
    return _read(path) if path.is_file() else None


# ================================================================ 导出

# 用户定稿：物料包 = zip（bundle.json + 物料按相对路径摆放）；
# JSON 里所有产物引用必须是相对路径——该约束进系统提示词与导入校验
PATH_RULE = ("所有产物引用字段（file/frameFile/audio 等）一律使用相对路径"
             "（相对本 JSON 所在目录，如 images/character/C01.png），禁止绝对路径与盘符。")


def _norm_rel(p: str) -> str:
    """统一相对路径（正斜杠、剥前导 ./）。"""
    return str(p).replace("\\", "/").lstrip("./") if p else p


def import_zip(pid: str, zip_path: Path) -> dict:
    """导入物料包 zip：解包 → bundle.json 路径校验 → 物料拷进 projects/<pid>/ → 回填。"""
    import shutil
    import zipfile
    if not zipfile.is_zipfile(zip_path):
        raise wb_errors.WorkbenchError("FILE", "不是有效的 zip 物料包")
    issues = []
    with zipfile.ZipFile(zip_path) as zf:
        names = zf.namelist()
        if "bundle.json" not in names:
            raise wb_errors.WorkbenchError("FILE", "zip 缺 bundle.json")
        bundle = json.loads(zf.read("bundle.json").decode("utf-8"))
        # 解包物料（bundle.json 之外全部按声明相对路径落位）
        root = Path(PROJECTS_DIR) / pid
        root.mkdir(parents=True, exist_ok=True)
        for n in names:
            if n == "bundle.json":
                continue
            target = root / _norm_rel(n)
            if target.resolve().as_posix().find(str(root.resolve()).replace("\\", "/")) != 0 and not target.resolve().is_relative_to(root.resolve()):
                issues.append(f"zip 内越界路径: {n}")
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            with zf.open(n) as src, open(target, "wb") as dst:
                dst.write(src.read())
        # 校验引用完整性
        issues += validate_bundle_paths(bundle)
        # 回填 JSON
        r = import_bundle(pid, bundle)
    return {"ok": not issues, "issues": issues[:10], "backfill": r}


def validate_bundle_paths(bundle: dict) -> list[str]:
    """校验 bundle 内所有引用路径合法且文件存在（若附带物料）。"""
    issues = []
    def _check(label, f):
        if not f:
            return
        rel = _norm_rel(f)
        if os.path.isabs(rel) or (":" in rel):
            issues.append(f"{label}: 绝对路径禁止（{f}）")
            return
        p = Path(rel)
        if not p.is_file():
            issues.append(f"{label}: 文件缺失 {rel}")
    for ch in bundle.get("characters", []):
        _check(f"角色 {ch.get('name')}", (ch.get("image") or {}).get("file"))
    for sc in (bundle.get("art") or {}).get("scenes", []):
        _check(f"场景 {sc.get('id')}", (sc.get("image") or {}).get("file"))
    board = bundle.get("storyboard") or {}
    for ep in board.get("episodes", []):
        for seg in ep.get("segments", []):
            if isinstance(seg, dict):
                _check(f"宫格 {seg.get('id')}", seg.get("gridImage"))
    return issues


def export_bundle(pid: str) -> dict:
    """导出完整物料包 JSON：合并全部契约（outline/cast/art/script/storyboard/voice）
    + pending 待生成清单（类型/提示词/比例）。引用字段为当前记录值。"""
    root = Path(PROJECTS_DIR) / pid
    cfg = json.loads((root / "project.json").read_text(encoding="utf-8")) if (root / "project.json").is_file() else {}
    cast = _load_or_none(root / "cast.json")
    art = _load_or_none(root / "art.json")
    outline = _load_or_none(root / "outline.json")
    script = _load_or_none(root / "script.json")
    board = _load_or_none(root / "storyboard.json")
    voice_manifest = _load_or_none(root / "voice" / "manifest.json")
    bundle = {
        "version": BUNDLE_VERSION,
        "project": {"pid": pid, **cfg},
        "outline": outline,
        "characters": (cast or {}).get("characters", []),
        "art": art or {},
        "script": script,
        "storyboard": board,
        "voice_manifest": voice_manifest,
        "grid_template": _grid_template_text(),   # 宫格出图分析要求/铁律（随包同步）
    }
    bundle["pending"] = _pending_items(root, cfg, cast, art, voice_manifest)
    return bundle


def export_zip(pid: str) -> Path:
    """导出物料包 zip：bundle.json（引用全相对路径）+ 物料文件按声明路径摆放。"""
    import shutil
    bundle = export_bundle(pid)
    # 规范化所有 file 引用为相对路径并收集物料文件
    mat_files = []
    for ch in bundle.get("characters", []):
        f = (ch.get("image") or {}).get("file")
        if f:
            rel = _norm_rel(f)
            ch["image"]["file"] = rel
            mat_files.append((f, rel))
    for sc in (bundle.get("art") or {}).get("scenes", []):
        f = (sc.get("image") or {}).get("file")
        if f:
            rel = _norm_rel(f)
            sc["image"]["file"] = rel
            mat_files.append((f, rel))
    for ep in (bundle.get("storyboard") or {}).get("episodes", []):
        for seg in ep.get("segments", []):
            f = seg.get("gridImage")
            if f:
                rel = _norm_rel(f)
                seg["gridImage"] = rel
                mat_files.append((f, rel))
    pkg = Path(PROJECTS_DIR) / pid / f"{pid}-bundle"
    if pkg.exists():
        shutil.rmtree(pkg)
    pkg.mkdir(parents=True)
    (pkg / "bundle.json").write_text(json.dumps(bundle, ensure_ascii=False, indent=1), encoding="utf-8")
    for src, rel in mat_files:
        sp = Path(src) if Path(src).is_absolute() else (PROJECTS_DIR / pid / src)
        dp = pkg / rel
        if sp.is_file():
            dp.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(sp, dp)
    zip_path = pkg.with_suffix(".zip") if False else Path(str(pkg) + ".zip")
    import zipfile
    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as zf:
        for f in pkg.rglob("*"):
            zf.write(f, f.relative_to(pkg))
    return zip_path
    """合并全部契约为一段完整 JSON + pending 待生成物料清单。只读，不落盘。"""
    root = novel.project_dir(pid)
    cfg = pj.load(root)
    cast = _load_or_none(root / "cast.json")
    art = _load_or_none(root / "art.json")
    manifest = _load_or_none(root / "voice" / "manifest.json")
    bundle = {
        "version": BUNDLE_VERSION,
        "project": {"pid": pid, "aspect": cfg.get("aspect"),
                    "tier": cfg.get("tier"), "maxShotSeconds": cfg.get("maxShotSeconds")},
        "outline": _load_or_none(root / "outline.json"),
        "characters": (cast or {}).get("characters", []),
        "art": art,
        "script": _load_or_none(root / "script.json"),
        "storyboard": _load_or_none(root / "storyboard.json"),
        "voice_manifest": manifest,
        "grid_template": _grid_template_text(),   # 宫格出图分析要求/铁律（随包同步）
        "pending": _pending_items(root, cfg, cast, art, manifest),
    }
    log.info("导出物料包 %s：characters=%d pending=%d", pid,
             len(bundle["characters"]), len(bundle["pending"]))
    return bundle


def _grid_template_text() -> str | None:
    """宫格出图全局模板（分析要求 + 铁律全文；2026-11-30 用户定案随包导出）。

    projects/_overrides/storyboard-grid-template.txt 存在 → 导出用户定制版；
    不存在 → None（导入端用内置默认，不写文件）。
    """
    p = Path(PROJECTS_DIR) / "_overrides" / "storyboard-grid-template.txt"
    try:
        if p.is_file() and p.read_text(encoding="utf-8").strip():
            return p.read_text(encoding="utf-8")
    except OSError:
        pass
    return None


def _pending_items(root: Path, cfg: dict, cast: dict | None, art: dict | None,
                   manifest: dict | None) -> list[dict]:
    """待生成物料清单：有提示词但还没有产物引用的项（用户在外部生成后回填的目标）。

    slot 字段告诉用户生成物应该回填到导入包的哪个位置。
    """
    pending: list[dict] = []
    for ch in (cast or {}).get("characters", []):
        img = ch.get("image") or {}
        if img.get("prompt") and not img.get("file"):
            pending.append({"type": "character", "id": ch.get("name"),
                            "prompt": img["prompt"], "negative": img.get("negativePrompt", ""),
                            "ratio": RATIO["character"], "slot": "characters[].image"})
    for kind, items in (("scene", (art or {}).get("scenes", [])),
                        ("prop", (art or {}).get("props", []))):
        for it in items:
            img = it.get("image") or {}
            if img.get("prompt") and not img.get("file"):
                pending.append({"type": kind, "id": it.get("id"), "prompt": img["prompt"],
                                "negative": img.get("negativePrompt", ""),
                                "ratio": RATIO[kind], "slot": f"art.{kind}s[].image"})
    board = _load_or_none(root / "storyboard.json")
    for ep in (board or {}).get("episodes", []):
        for seg in ep.get("segments", []):
            if not isinstance(seg, dict) or not seg.get("cuts"):
                continue
            if not seg.get("gridImage"):
                # 段级宫格（2026-11-30 关键帧退役）：提示词由全局模板 + 分镜内容
                # 在生成端组装（铁律在 bundle.grid_template）——这里给导演摘要
                cuts = [c for c in seg.get("cuts", []) if isinstance(c, dict)]
                brief = " / ".join((c.get("frameBrief") or c.get("frame") or c.get("action") or "").strip()
                                   for c in cuts[:3])[:200]
                pending.append({"type": "grid", "id": seg.get("id", ""),
                                "prompt": brief, "negative": "worst quality, blurry",
                                "ratio": "16:9", "ep": ep.get("ep"),
                                "segment": seg.get("id"),
                                "slot": "storyboard segments[].gridImage"})
    # 配音：voiceplan 里有、manifest 还没合成出文件的行（外部 TTS 生成后按 idx 回填）
    plan = _load_or_none(root / "voice" / "voiceplan.json")
    if plan:
        done = {(m.get("ep"), ln.get("idx")) for m in (manifest or {}).get("episodes", [])
                for ln in m.get("lines", []) if ln.get("file")}
        for e in plan.get("episodes", []):
            for ln in e.get("lines", []):
                if (e.get("ep"), ln.get("idx")) not in done:
                    pending.append({"type": "voice", "id": ln.get("idx"), "text": ln.get("line"),
                                    "voice": ln.get("voice"), "ep": e.get("ep"),
                                    "slot": "voice_manifest lines[].file"})
    return pending


# ================================================================ 导入

def import_bundle(pid: str, bundle) -> dict:
    """校验 → 白名单收集 → 全量校验 → 原子落盘 → 返回回填统计。"""
    if not isinstance(bundle, dict):
        raise wb_errors.WorkbenchError(
            "FILE", f"导入包必须是 JSON 对象（收到 {type(bundle).__name__}）",
            hint="物料包是一个 JSON 对象：确认粘贴的是完整包而不是数组或别的文本。")
    if bundle.get("version") != BUNDLE_VERSION:
        raise wb_errors.WorkbenchError(
            "FILE", f"不支持的包版本：{bundle.get('version')!r}（本版本只认 {BUNDLE_VERSION}）",
            hint="包版本不对：请用本项目「导出」按钮产出的 JSON 作为模板重新打包。")
    bp = bundle.get("project")
    if bp is not None and (not isinstance(bp, dict) or bp.get("pid") not in (None, pid)):
        got = bp.get("pid") if isinstance(bp, dict) else type(bp).__name__
        raise wb_errors.WorkbenchError(
            "FILE", f"包 project.pid={got!r} 与目标项目 {pid!r} 不符",
            hint="这个包是别的项目导出的，为防串项目拒收。")

    root = novel.project_dir(pid)
    stats = {"ok": True,
             "applied": {"characters": 0, "scenes": 0, "props": 0, "grids": 0,
                         "voice_lines": 0},
             "files_written": [], "overrides": {"cast": False, "art": False, "storyboard": False},
             "gates_run": []}

    # ---------- 1) 内容覆盖：剥离引用字段与磁盘比对；变了就先过质量门 ----------
    overrides: dict[str, dict] = {}                # name → 最终采用的契约对象（引用待并入）
    for name, skill in (("cast", "characters"), ("art", "art"), ("storyboard", "storyboard")):
        obj = bundle.get(f"{name}_override")
        if obj is None:
            continue
        if not isinstance(obj, dict):
            raise wb_errors.WorkbenchError("FILE", f"{name}_override 必须是完整契约 JSON 对象")
        disk = _load_or_none(_contract_path(root, name))
        if disk is not None and _strip_refs(name, obj) == _strip_refs(name, disk):
            overrides[name] = copy.deepcopy(disk)          # 内容没变：不折腾质量门（引用稍后统一并入）
            continue
        issues = _run_gate(root, name, skill, obj)
        stats["gates_run"].append(name)
        if issues:
            raise wb_errors.WorkbenchError(
                "GATE_FAIL", f"[{name}_override] " + "\n".join(issues[:10]),
                hint="导入包里的契约内容改动未过本项目质量门：按违规修内容后重新导入"
                     "（产物引用回填不受影响，可先删掉 *_override 只回填引用）。")
        overrides[name] = copy.deepcopy(_strip_refs(name, obj))   # 采用过门内容（引用统一走 plan）

    errors: list[str] = []
    plan: list[dict] = []     # 引用计划：{kind, label, contract_name, contract, target, field, ref}

    # ---------- 2) 白名单收集产物引用（只读 file / frameFile / data / ext） ----------
    cast_obj = overrides.get("cast") or _load_or_none(root / "cast.json")
    art_obj = overrides.get("art") or _load_or_none(root / "art.json")
    board_obj = overrides.get("storyboard") or _load_or_none(root / "storyboard.json")
    manifest = _load_or_none(root / "voice" / "manifest.json")

    # 2a. 覆盖对象自带的产物引用也并入（引用取自原始包对象；统一走 plan，落盘只此一路）
    for name in ("cast", "art", "storyboard"):
        orig = bundle.get(f"{name}_override")
        if orig is None or name not in overrides:
            continue
        if name == "cast":
            _collect_cast_refs(root, orig.get("characters", []), overrides[name], plan, errors)
        elif name == "art":
            _collect_art_refs(orig, overrides[name], plan, errors)
        else:
            _collect_grid_refs(orig, overrides[name], plan, errors)

    # 2b. 引用段：characters（按 name / outline id 对号）
    _collect_cast_refs(root, bundle.get("characters"), cast_obj, plan, errors)

    # 2c. 引用段：art（场景/道具按 id 对号）
    if isinstance(bundle.get("art"), dict):
        _collect_art_refs(bundle["art"], art_obj, plan, errors)

    # 2d. 引用段：storyboard（首帧按 ep + segment.id + 切序号对号）
    if isinstance(bundle.get("storyboard"), dict):
        _collect_grid_refs(bundle["storyboard"], board_obj, plan, errors)

    # 2e. 引用段：voice_manifest（配音按 idx 对号；seconds 由本机 ffprobe 重测）
    if isinstance(bundle.get("voice_manifest"), dict):
        _collect_voice_refs(bundle["voice_manifest"], manifest, plan, errors)

    # ---------- 3) 解析引用物：base64 备写 imports/；直引文件必须存在于项目内 ----------
    for p in plan:
        ref = p["ref"]
        data = ref.get("data")
        if data:
            try:
                raw = base64.b64decode(str(data), validate=True)
                if not raw:
                    raise ValueError("解码结果为空")
                ext = _resolve_ext(ref.get("ext"), raw, p["kind"])
            except Exception as e:  # noqa: BLE001
                errors.append(f"{p['kind']}({p['label']}) base64 物料不合法：{e}")
                continue
            rel = root / "imports" / _imports_subdir(p["kind"]) / f"{_safe_name(p['label'])}.{ext}"
            p["write"] = (rel, raw)
            p["value"] = rel.relative_to(root).as_posix()
        else:
            val = ref.get(p["field"])
            try:
                target_abs = _resolve_inside(root, val)
            except wb_errors.WorkbenchError as e:
                errors.append(f"{p['kind']}({p['label']}) 引用非法：{e.detail}")
                continue
            if not target_abs.is_file():
                errors.append(f"{p['kind']}({p['label']}) 引用文件不存在：{val!r}"
                              "（文件先放进项目目录用相对路径引用，或用 data 内嵌 base64）")
                continue
            p["value"] = target_abs.relative_to(root.resolve()).as_posix()

    if errors:
        raise wb_errors.WorkbenchError(
            "FILE", "导入校验未通过（未写盘）：\n" + "\n".join(errors[:20]),
            hint="逐条修正后重新导入；生成物可直接放进项目目录用相对路径引用，或内嵌 base64 随包带来。")

    # ---------- 4) 原子落盘：契约对象（覆盖+并入引用）逐个写盘 + imports 物料 ----------
    dirty: dict[Path, dict] = {}
    for name in ("cast", "art", "storyboard"):
        if name in overrides:
            dirty[_contract_path(root, name)] = overrides[name]
            stats["overrides"][name] = True
            log.info("导入覆盖契约 %s（过质量门）", name)

    for p in plan:
        if "write" in p:
            out, raw = p["write"]
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_bytes(raw)
            stats["files_written"].append(out.relative_to(root).as_posix())

    for p in plan:
        target, field, value = p["target"], p["field"], p["value"]
        if p["kind"] == "voice":
            if target.get(field) == value:
                continue                       # 已是同一引用：幂等跳过
            target[field] = value
            target["seconds"] = _voice_seconds(root, value)
        else:
            cur = target.get(field) if p["kind"] == "grid" \
                else (target.get("image") or {}).get(field)
            if cur == value:
                continue                       # 已是同一引用：幂等跳过
            if p["kind"] == "grid":
                target[field] = value
            else:
                target.setdefault("image", {})[field] = value
        stats["applied"][_STATS_KEYS[p["kind"]]] += 1
        dirty[_contract_path(root, p["contract_name"])] = p["contract"]

    for path, obj in dirty.items():
        _write(path, obj)

    # ---------- 宫格模板随包同步（2026-11-30 用户定案：LLM 流水分析改动同步导出包）----------
    # 铁律/分析要求是全局模板（projects/_overrides）——本地无定制时采用包内版本；
    # 本地已有定制则尊重本地（不静默覆盖，包内版本在 bundle.grid_template 可查）。
    gt = bundle.get("grid_template")
    if isinstance(gt, str) and gt.strip():
        ov = root.parent / "_overrides" / "storyboard-grid-template.txt"
        if not ov.is_file():
            ov.parent.mkdir(parents=True, exist_ok=True)
            ov.write_text(gt.strip() + "\n", encoding="utf-8")
            stats["grid_template_restored"] = True
            log.info("宫格出图模板随包恢复（本地无定制，采用包内版本）")
    log.info("导入完成 %s：%s；imports 写入 %d 个文件；覆盖 %s",
             pid, stats["applied"], len(stats["files_written"]),
             [k for k, v in stats["overrides"].items() if v] or "无")
    return stats


# ---------------------------------------------------------------- 校验/工具小件

def _contract_path(root: Path, name: str) -> Path:
    if name == "voice":
        return root / "voice" / "manifest.json"
    return root / f"{name}.json"


def _strip_refs(name: str, obj) -> dict:
    """剥离产物引用字段后的内容视图（与磁盘比对 / 过质量门都用它，不动原对象）。"""
    obj = copy.deepcopy(obj)
    if name == "cast":
        for ch in obj.get("characters", []):
            _pop_image_refs(ch.get("image"))
    elif name == "art":
        for key in ("scenes", "props"):
            for it in obj.get(key, []):
                _pop_image_refs(it.get("image"))
    elif name == "storyboard":
        for ep in obj.get("episodes", []):
            for seg in ep.get("segments", []):
                for cut in seg.get("cuts", []):
                    cut.pop("frameFile", None)
                    cut.pop("data", None)
    return obj


def _pop_image_refs(img) -> None:
    if isinstance(img, dict):
        for k in ("file", "data"):
            img.pop(k, None)


def _run_gate(root: Path, name: str, skill: str, obj: dict) -> list[str]:
    """内容覆盖过本项目质量门（shuohao skill 原版 validate；临时候选文件跑，不改项目）。"""
    from pipeline import shuohao
    clean = _strip_refs(name, obj)
    with tempfile.TemporaryDirectory(prefix="wb-exim-") as td:
        cand = Path(td) / f"{name}.json"
        cand.write_text(json.dumps(clean, ensure_ascii=False, indent=1), encoding="utf-8")
        if name == "cast":
            book = root / "book.txt"
            if not book.is_file():
                raise wb_errors.WorkbenchError("FILE", "项目缺 book.txt：cast_override 质量门需要小说原文")
            # 人读字段语言固定中文（2026-11-29「只有提示词是英语」定案：名称/摘要/voice 六项
            # 等给人读的一律中文；机器提示词字段的英文约束由 skill 校验内置 MACHINE_FIELDS 检查）
            return shuohao.validate(skill, "validate", cand, book, "--lang", "zh")
        if name == "art":
            cast_path = _contract_path(root, "cast")
            if not cast_path.is_file():
                raise wb_errors.WorkbenchError("FILE", "项目缺 cast.json：art_override 质量门需要角色契约")
            return shuohao.validate(skill, "validate", cand, "--cast", str(cast_path))
        script, outline = root / "script.json", root / "outline.json"
        if not (script.is_file() and outline.is_file()):
            raise wb_errors.WorkbenchError("FILE", "项目缺 script.json / outline.json：storyboard_override 质量门需要上游契约")
        return shuohao.validate(skill, "validate", cand, "--script", str(script),
                                "--outline", str(outline))


def _ref_of(entry) -> dict | None:
    """条目里的引用白名单视图：没有 file / gridImage / data 视为无引用（None）。"""
    if not isinstance(entry, dict):
        return None
    ref = {k: entry[k] for k in REF_FIELDS if k in entry}
    if not ref.get("file") and not ref.get("gridImage") and not ref.get("data"):
        return None
    return ref


def _as_list(v, label: str, errors: list[str]) -> list:
    if v is None:
        return []
    if not isinstance(v, list):
        errors.append(f"{label} 必须是数组")
        return []
    return v


def _collect_cast_refs(root: Path, entries, cast_obj, plan: list, errors: list[str]) -> None:
    """characters 引用段（按 name / outline C 编号对号）→ plan。cast_obj=None 且带引用 → 记错。"""
    entries = _as_list(entries, "characters", errors)
    if any(_ref_of(e.get("image") if isinstance(e, dict) else None) for e in entries) \
            and cast_obj is None:
        errors.append("cast.json 不存在，无法回填角色图引用"
                      "（可用 cast_override 提供完整角色契约）")
        return
    for entry in entries:
        ref = _ref_of(entry.get("image") if isinstance(entry, dict) else None)
        if ref is None:
            continue
        target = _match_character(root, entry, cast_obj, errors)
        if target is not None:
            plan.append({"kind": "character_image", "label": target.get("name"),
                         "contract_name": "cast", "contract": cast_obj,
                         "target": target, "field": "file", "ref": ref})


def _collect_art_refs(art_section, art_obj, plan: list, errors: list[str]) -> None:
    """art 引用段（场景/道具按 id 对号）→ plan。art_obj=None 且带引用 → 记错。"""
    for kind, key in (("scene", "scenes"), ("prop", "props")):
        entries = _as_list(art_section.get(key), f"art.{key}", errors)
        if any(_ref_of(e.get("image") if isinstance(e, dict) else None) for e in entries) \
                and art_obj is None:
            errors.append(f"art.json 不存在，无法回填{key}引用"
                          "（可用 art_override 提供完整美术契约）")
            return
        for entry in entries:
            ref = _ref_of(entry.get("image") if isinstance(entry, dict) else None)
            if ref is None:
                continue
            items = art_obj.get(key, []) if isinstance(art_obj, dict) else []
            target = _match_by_id(entry, items, f"art.{key}", errors)
            if target is not None:
                plan.append({"kind": f"{kind}_image", "label": entry.get("id"),
                             "contract_name": "art", "contract": art_obj,
                             "target": target, "field": "file", "ref": ref})


def _collect_grid_refs(sb_section, board_obj, plan: list, errors: list[str]) -> None:
    """storyboard 引用段（宫格图按 ep + segment.id 段级对号，2026-11-30 关键帧退役）→ plan。"""
    eps = _as_list(sb_section.get("episodes"), "storyboard.episodes", errors)
    if any(_ref_of(seg) for ep in eps if isinstance(ep, dict)
           for seg in ep.get("segments", []) if isinstance(seg, dict)) and board_obj is None:
        errors.append("storyboard.json 不存在，无法回填宫格图引用"
                      "（可用 storyboard_override 提供完整分镜契约）")
        return
    for ep in eps:
        if not isinstance(ep, dict):
            continue
        disk_ep = next((e for e in (board_obj or {}).get("episodes", [])
                        if isinstance(e, dict) and e.get("ep") == ep.get("ep")), None)
        for si, seg in enumerate(_as_list(ep.get("segments"), "segments", errors)):
            if not isinstance(seg, dict):
                continue
            ref = _ref_of(seg)
            if ref is None:
                continue
            disk_segs = disk_ep.get("segments", []) if isinstance(disk_ep, dict) else []
            disk_seg = next((x for x in disk_segs if isinstance(x, dict)
                             and x.get("id") == seg.get("id")), None)
            if disk_seg is None and si < len(disk_segs) and isinstance(disk_segs[si], dict):
                disk_seg = disk_segs[si]
            if disk_seg is None:
                errors.append(f"分镜段对不上号：ep={ep.get('ep')} seg={seg.get('id')}")
                continue
            plan.append({"kind": "grid", "label": str(seg.get("id", "")),
                         "contract_name": "storyboard", "contract": board_obj,
                         "target": disk_seg, "field": "gridImage",
                         "ref": ref})


def _collect_voice_refs(voice_section, manifest, plan: list, errors: list[str]) -> None:
    """voice_manifest 引用段（配音按 idx 对号）→ plan；seconds 由本机 ffprobe 重测。"""
    lines = [ln for ep in _as_list(voice_section.get("episodes"),
                                   "voice_manifest.episodes", errors)
             if isinstance(ep, dict) for ln in ep.get("lines", []) if isinstance(ln, dict)]
    if any(_ref_of(ln) for ln in lines) and manifest is None:
        errors.append("voice/manifest.json 不存在，无法回填配音引用（先在流水线生成配音）")
        return
    disk_lines = [ln for m in (manifest or {}).get("episodes", [])
                  if isinstance(m, dict) for ln in m.get("lines", []) if isinstance(ln, dict)]
    for ln in lines:
        ref = _ref_of(ln)
        if ref is None:
            continue
        target = next((d for d in disk_lines if d.get("idx") == ln.get("idx")), None)
        if target is None:
            errors.append(f"配音行 {ln.get('idx')!r} 在本项目 manifest 里不存在")
            continue
        plan.append({"kind": "voice", "label": ln.get("idx"), "contract_name": "voice",
                     "contract": manifest, "target": target, "field": "file", "ref": ref})


def _match_character(root: Path, entry, cast_obj, errors: list[str]):
    """按 name 或 outline C 编号对号到 cast.json 角色对象；对不上 → 记错误返回 None。"""
    want = entry.get("name")
    if not want and entry.get("id"):
        oc = _load_or_none(root / "outline.json") or {}
        want = next((c.get("name") for c in oc.get("characters", [])
                     if isinstance(c, dict) and c.get("id") == entry.get("id")), None)
    target = next((c for c in cast_obj.get("characters", [])
                   if isinstance(c, dict) and c.get("name") == want), None)
    if target is None:
        errors.append(f"角色对不上号：{entry.get('name') or entry.get('id')!r} "
                      "不在 cast.json 里（包可能已过期，请重新导出）")
    return target


def _match_by_id(entry, items: list, label: str, errors: list[str]):
    target = next((it for it in items if isinstance(it, dict) and it.get("id") == entry.get("id")),
                  None)
    if target is None:
        errors.append(f"{label} 对不上号：{entry.get('id')!r} 不在本项目里（包可能已过期，请重新导出）")
    return target


def _resolve_inside(root: Path, val) -> Path:
    """项目内相对路径守卫：禁绝对路径 / .. / 越出项目目录；返回解析后的绝对路径。"""
    if not isinstance(val, str) or not val.strip():
        raise wb_errors.WorkbenchError("FILE", "引用路径必须是项目内相对路径字符串")
    norm = val.strip().replace("\\", "/")
    pure = Path(norm)
    if pure.is_absolute() or re.match(r"^[A-Za-z]:", norm) or norm.startswith("/"):
        raise wb_errors.WorkbenchError("FILE", f"禁绝对路径：{val!r}（相对路径须相对项目目录）")
    if any(part == ".." for part in pure.parts):
        raise wb_errors.WorkbenchError("FILE", f"禁 .. 上跳：{val!r}")
    target = (root / pure).resolve()
    root_r = root.resolve()
    if target != root_r and not target.is_relative_to(root_r):
        raise wb_errors.WorkbenchError("FILE", f"引用越出项目目录：{val!r}")
    return target


def _resolve_ext(ext, raw: bytes, kind: str) -> str:
    if ext:
        e = str(ext).lstrip(".").lower()
        if e not in ALLOWED_EXT:
            raise ValueError(f"扩展名不允许：{e!r}（可选 {'/'.join(sorted(ALLOWED_EXT))}）")
        return "jpg" if e == "jpeg" else e
    if raw[:8] == b"\x89PNG\r\n\x1a\n":
        return "png"
    if raw[:3] == b"\xff\xd8\xff":
        return "jpg"
    if raw[:4] == b"RIFF" and raw[8:12] == b"WAVE":
        return "wav"
    if raw[:3] == b"ID3" or (raw[0:1] == b"\xff" and len(raw) > 1 and (raw[1] & 0xE0) == 0xE0):
        return "mp3"
    return "png" if kind != "voice" else "mp3"


def _safe_name(s) -> str:
    name = _UNSAFE_RE.sub("_", str(s or "item")).strip(". ")
    return name[:120] or "item"


def _imports_subdir(kind: str) -> str:
    return {"character_image": "character", "scene_image": "scene", "prop_image": "prop",
            "frame": "frame", "voice": "voice"}[kind]


def _voice_seconds(root: Path, rel_posix: str) -> float:
    """回填配音时用本机 ffprobe 重测时长（不信任包里的 seconds）。

    Rev.3.1：独立配音管线已废弃（H3 原生声音直出）——内联 ffprobe，
    不再依赖 pipeline.voice（edge-tts 管线已退役）。
    """
    try:
        import subprocess as _sp
        out = _sp.run(["ffprobe", "-v", "quiet", "-show_entries", "format=duration",
                       "-of", "csv=p=0", str(root / rel_posix)],
                      capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=30)
        return round(float(out.stdout.strip()), 2)
    except Exception:  # noqa: BLE001
        return 0.0
