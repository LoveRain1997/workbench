# -*- coding: utf-8 -*-
"""模型设置（设置页「模型设置」区块的唯一权威源）。

设计定案（2026-11-30）：
- 模型根目录默认 ``<workbench>/models``（相对安装目录，跟着包走，不写 E:/D: 绝对路径）；
  子目录沿用 ComfyUI models 约定，引擎 wf_runtime 会自动注册所有一级子目录。
- **每个工作流 plan 各自保存一套模型/LoRA 配置**（per_plan），切换工作流时前端联动加载。
  「默认值」= 该工作流 plan JSON 出厂自带的 model_files + LoRA 节点值（读 .bak 原始快照），
  点「恢复默认」即清掉该 plan 的覆盖并把 plan JSON 还原为出厂配置。
- 保存时回写 engine/graph_plan*.json（首次自动留 .bak），服务重启后真实生效。
- media_services.yaml 仅保留服务传输层（端口/解释器/plan/MP/GPU）；模型根与输入根由本模块覆盖。
"""
from __future__ import annotations

import json
import logging
import os
import shutil
import subprocess
import tempfile
from pathlib import Path

import yaml

log = logging.getLogger("workbench.model_settings")

BACKEND_ROOT = Path(__file__).resolve().parents[1]
WORKBENCH_ROOT = BACKEND_ROOT.parent
CONFIG_PATH = Path(os.environ.get("WB_MODEL_SETTINGS") or
                   WORKBENCH_ROOT / "config" / "model-settings.yaml")

COMFY_FOLDERS = (
    "diffusion_models", "checkpoints", "unet", "text_encoders", "clip", "clip_vision",
    "vae", "audio_encoders", "loras", "controlnet", "upscale_models", "embeddings",
    "model_patches", "style_models", "hypernetworks", "gligen", "latent_upscale_models",
    "photomaker", "refmods", "sams", "configs", "llm",
)
MODEL_EXTS = (".safetensors", ".gguf", ".bin", ".pt", ".pth", ".ckpt", ".sft")

# 工作流无法解析时的兜底默认（正常情况下默认值直接读 plan JSON 的出厂快照）
FALLBACK = {
    "image": {
        "diffusion": "minimax_h3_image_pruned_bf16.safetensors",
        "text_encoder": "qwen3vl_32b_minimax_h3_int8_convrot.safetensors",
        "vae": "minimax_h3_image_vae_fp16.safetensors",
        "lora": "KOOK-Minimax-H3-image-尘星 .safetensors",
        "lora_strength": 1.0,
    },
    "video": {
        "diffusion": "minimax_h3_hybrid_fl2va_ref2va_b25-49-int8.safetensors",
        "text_encoder": "qwen3vl_32b_minimax_h3_int8_convrot.safetensors",
        "vae": "minimax_h3_video_vae_fp16.safetensors",
        "audio_vae": "minimax_h3_audio_vae_fp32.safetensors",
        "loras": [
            {"name": "MysticXXX_MMH3-V1.safetensors", "strength": 0.3},
            {"name": "minimax_h3_dmad_full_dareties_v4_step600_comfy_fro.safetensors", "strength": 0.75},
            {"name": "电影感loraV1.0正式版.safetensors", "strength": 0.55},
        ],
    },
}


def _blank(kind: str) -> dict:
    d = dict(FALLBACK[kind])
    if kind == "video":
        d["loras"] = [dict(x) for x in FALLBACK["video"]["loras"]]
    return d


def default_settings() -> dict:
    return {
        "model_assets_root": "models",
        "extra_roots": [],          # 多目录模型仓（2026-11-30）：主仓之外合并检索的目录
        "input_root": "input",
        "image": {"plan": "graph_plan.json", "per_plan": {}},
        "video": {"plan": "graph_plan.json", "per_plan": {}},
    }


def _read_yaml() -> dict:
    if CONFIG_PATH.is_file():
        try:
            d = yaml.safe_load(CONFIG_PATH.read_text(encoding="utf-8")) or {}
            return d if isinstance(d, dict) else {}
        except (OSError, yaml.YAMLError) as e:
            log.warning("模型设置读取失败，回退默认：%s", e)
    return {}


def load() -> dict:
    """读配置（含旧格式迁移：早期单套模型字段 → per_plan[当前plan]）。"""
    raw = _read_yaml()
    out = default_settings()
    for k in ("model_assets_root", "input_root"):
        if raw.get(k):
            out[k] = str(raw[k])
    for kind in ("image", "video"):
        sec = raw.get(kind) or {}
        if not isinstance(sec, dict):
            continue
        plan = str(sec.get("plan") or out[kind]["plan"])
        out[kind]["plan"] = Path(plan).name
        per = sec.get("per_plan") or {}
        if isinstance(per, dict):
            out[kind]["per_plan"] = {str(k): v for k, v in per.items() if isinstance(v, dict)}
        elif any(k in sec for k in FALLBACK[kind]):       # 旧格式迁移
            old = {k: v for k, v in sec.items() if k in FALLBACK[kind] or k == "plan"}
            old.pop("plan", None)
            out[kind]["per_plan"][plan] = old
    # 多目录自动识别（2026-11-30 用户定案「自动识就填进去」）：media-services.yaml
    # 的 legacy_root 若真实存在且与主仓不同源（junction 链接也算已覆盖），自动并入
    # extra_roots——用户不再需要手工填旧仓路径。
    legacy = str((((_read_yaml() or {}).get("media_services") or {})
                  .get("model_assets") or {}).get("legacy_root") or "")
    if legacy:
        lp = Path(legacy)
        main = resolve_dir(out["model_assets_root"])
        covered = _root_covered(lp, main)
        if lp.is_dir() and not covered and str(lp) not in [str(x) for x in out.get("extra_roots") or []]:
            out.setdefault("extra_roots", []).append(str(lp))
    return out


def _root_covered(candidate: Path, main: Path) -> bool:
    """candidate 是否已被主仓覆盖（同盘路径或 junction 已链回）。"""
    try:
        if candidate.resolve() == main.resolve():
            return True
        if main.is_dir():
            for sub in COMFY_FOLDERS:
                link = main / sub
                if link.exists() and link.resolve() == (candidate / sub).resolve():
                    return True
    except OSError:
        pass
    return False


def model_roots(data: dict | None = None) -> list[Path]:
    """主仓 + 附加仓（存在且去重的绝对路径，检索顺序 = 列表顺序，主仓优先）。"""
    data = data or load()
    out = [resolve_dir(data["model_assets_root"])]
    for x in data.get("extra_roots") or []:
        p = Path(str(x))
        if p.is_absolute() and p.is_dir() and p not in out:
            out.append(p)
    return out


def resolve_dir(value: str) -> Path:
    p = Path(value or "")
    return p if p.is_absolute() else WORKBENCH_ROOT / p


def _atomic_yaml(data: dict) -> None:
    CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix="model-settings-", suffix=".yaml", dir=str(CONFIG_PATH.parent))
    os.close(fd)
    try:
        Path(tmp).write_text(yaml.safe_dump(data, allow_unicode=True, sort_keys=False),
                             encoding="utf-8")
        os.replace(tmp, CONFIG_PATH)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def plan_path(kind: str, name: str) -> Path:
    base = WORKBENCH_ROOT / "services" / f"h3-{kind}-service" / "engine"
    name = Path(name or "").name
    if not name.endswith(".json"):
        raise ValueError(f"plan 必须是 engine/ 下的 .json 文件：{name}")
    p = base / name
    if not p.is_file():
        raise ValueError(f"找不到工作流 plan：{p}")
    return p


def list_plans(kind: str) -> list[str]:
    base = WORKBENCH_ROOT / "services" / f"h3-{kind}-service" / "engine"
    return sorted(p.name for p in base.glob("*.json") if ".bak" not in p.name)


def _extract_models(kind: str, d: dict) -> dict:
    """从 plan JSON 提取模型字段（只读）。"""
    out = _blank(kind)
    mf = d.get("model_files") or {}
    for role in ("diffusion", "text_encoder", "vae", "audio_vae", "lora"):
        if mf.get(role):
            out[role] = mf[role]
    nodes = d.get("nodes")
    if isinstance(nodes, dict):
        if kind == "image":
            for node in nodes.values():
                if not isinstance(node, dict) or node.get("class_type") != "LoraLoaderModelOnly":
                    continue
                ins = node.get("inputs") or {}
                if isinstance(ins.get("lora_name"), dict) and ins["lora_name"].get("v"):
                    out["lora"] = ins["lora_name"]["v"]
                if isinstance(ins.get("strength_model"), dict) and ins["strength_model"].get("v") is not None:
                    try:
                        out["lora_strength"] = float(ins["strength_model"]["v"])
                    except (TypeError, ValueError):
                        pass
                break
        else:
            loras = []
            for node in nodes.values():
                if not isinstance(node, dict) or node.get("class_type") != "LoraLoaderModelOnly":
                    continue
                ins = node.get("inputs") or {}
                name = (ins.get("lora_name") or {}).get("v") if isinstance(ins.get("lora_name"), dict) else ""
                strength = (ins.get("strength_model") or {}).get("v") if isinstance(ins.get("strength_model"), dict) else 1.0
                if name:
                    try:
                        strength = float(strength)
                    except (TypeError, ValueError):
                        strength = 1.0
                    loras.append({"name": name, "strength": strength})
            if loras:
                out["loras"] = loras
    return out


def plan_default(kind: str, plan: str) -> dict:
    """某工作流的出厂默认 = .bak 原始快照（无 .bak 则读当前 plan JSON）。"""
    try:
        path = plan_path(kind, plan)
        backup = path.with_suffix(".json.bak")
        src = backup if backup.is_file() else path
        return _extract_models(kind, json.loads(src.read_text(encoding="utf-8")))
    except (ValueError, OSError, json.JSONDecodeError) as e:
        log.warning("读取 %s/%s 默认失败：%s", kind, plan, e)
        return _blank(kind)


def active(kind: str, data: dict | None = None) -> dict:
    """当前工作流生效的模型配置 = 用户覆盖 per_plan[plan] 或出厂默认。"""
    data = data or load()
    sec = data.get(kind) or {}
    plan = sec.get("plan") or "graph_plan.json"
    v = (sec.get("per_plan") or {}).get(plan)
    return dict(v) if isinstance(v, dict) else plan_default(kind, plan)


def reset_plan(kind: str, plan: str) -> dict:
    """重置某工作流：清掉用户覆盖 + 把 plan JSON 还原为出厂 .bak。"""
    if kind not in ("image", "video"):
        raise ValueError(f"未知类型：{kind}")
    data = load()
    (data[kind].get("per_plan") or {}).pop(plan, None)
    _atomic_yaml(data)
    path = plan_path(kind, plan)
    backup = path.with_suffix(".json.bak")
    if backup.is_file():
        shutil.copyfile(backup, path)             # 还原出厂 plan，不覆盖 .bak
    return view()


def ensure_dirs(root: str | None = None) -> list[str]:
    base = resolve_dir(root or load()["model_assets_root"])
    made = []
    for name in COMFY_FOLDERS:
        d = base / name
        if not d.is_dir():
            d.mkdir(parents=True, exist_ok=True)
            made.append(name)
    return made


def link_from(source: str, root: str | None = None) -> dict:
    """把外部 ComfyUI 模型仓的子目录零拷贝链接（Windows junction）到项目模型根。"""
    src, dst_root = Path(source), resolve_dir(root or load()["model_assets_root"])
    if not src.is_dir():
        raise ValueError(f"来源模型仓不存在：{src}")
    dst_root.mkdir(parents=True, exist_ok=True)
    linked, skipped = [], []
    for name in COMFY_FOLDERS:
        s, d = src / name, dst_root / name
        if not s.is_dir():
            skipped.append(name)
            continue
        if d.exists():
            try:
                if d.is_dir() and not d.is_symlink() and not any(d.iterdir()):
                    d.rmdir()
                else:
                    skipped.append(name)
                    continue
            except OSError:
                skipped.append(name)
                continue
        command = 'cmd /c mklink /J "' + str(d) + '" "' + str(s) + '"'
        r = subprocess.run(command, capture_output=True, shell=True, text=True, errors="replace")
        (linked if r.returncode == 0 else skipped).append(name)
    return {"source": str(src), "root": str(dst_root), "linked": linked, "skipped": skipped}


def list_files(root: str | None = None) -> dict[str, list[str]]:
    """全部模型根合并列出（2026-11-30 多目录定案）：主根优先，同名文件去重——
    设置页展示的就是「合并后的全集」，等价于 ComfyUI extra_model_paths 多仓。"""
    data = load()
    roots = [resolve_dir(root or data["model_assets_root"])] +         [r for r in model_roots(data)[1:]]
    out: dict[str, list[str]] = {}
    for base in roots:
        if not base.is_dir():
            continue
        for d in sorted(p for p in base.iterdir() if p.is_dir()):
            files = sorted(f.name for f in d.iterdir()
                           if f.is_file() and f.name.lower().endswith(MODEL_EXTS))
            merged = set(out.get(d.name) or []) | set(files)
            if merged:
                out[d.name] = sorted(merged)
    return out


def _file_exists(base: Path, name: str) -> bool:
    """模型文件在任一模型根（主根/附加根）里都算在位。"""
    if not name:
        return False
    for root in model_roots():
        if root.is_dir():
            for folder in root.iterdir():
                if folder.is_dir() and (folder / name).is_file():
                    return True
    return False


def check_models(data: dict | None = None) -> dict:
    data = data or load()
    roots = model_roots(data)
    base = roots[0] if roots else resolve_dir(data["model_assets_root"])
    missing = []
    for kind in ("image", "video"):
        cur = active(kind, data)
        roles = ("diffusion", "text_encoder", "vae") + (("lora",) if kind == "image" else ("audio_vae",))
        for role in roles:
            name = cur.get(role)
            if name and not _file_exists(base, str(name)):
                missing.append(f"{kind}.{role}: {name}")
        if kind == "video":
            for i, lora in enumerate(cur.get("loras") or []):
                name = lora.get("name") if isinstance(lora, dict) else ""
                if name and not _file_exists(base, str(name)):
                    missing.append(f"video.lora[{i}]: {name}")
    return {"root": str(base), "root_exists": base.is_dir(), "missing": missing,
            "roots": [str(r) for r in roots], "ok": not missing}


def view() -> dict:
    data = load()
    files = list_files(data["model_assets_root"])
    out = {
        "model_assets_root": data["model_assets_root"],
        "extra_roots": [str(x) for x in (data.get("extra_roots") or [])],
        "input_root": data["input_root"],
        "root_abs": str(resolve_dir(data["model_assets_root"])),
        "input_abs": str(resolve_dir(data["input_root"])),
        "plans": {"image": list_plans("image"), "video": list_plans("video")},
        "files": files,
        "check": check_models(data),
    }
    for kind in ("image", "video"):
        plans = out["plans"][kind]
        cur = active(kind, data)
        out[kind] = {
            "plan": data[kind]["plan"],
            **cur,                                              # 当前生效字段（前端表单直接绑定）
            "per_plan": data[kind].get("per_plan") or {},       # 各工作流已保存覆盖
            "defaults": {p: plan_default(kind, p) for p in plans},  # 各工作流出厂默认
        }
    return out


def _patch_plan(kind: str, name: str, values: dict) -> None:
    """把配置回写到 plan JSON：model_files + 按 class_type 匹配节点值（不写死节点 id）。"""
    path = plan_path(kind, name)
    d = json.loads(path.read_text(encoding="utf-8"))
    mf = d.setdefault("model_files", {})
    for role in (("diffusion", "text_encoder", "vae", "lora") if kind == "image"
                 else ("diffusion", "text_encoder", "vae", "audio_vae")):
        if values.get(role):
            mf[role] = values[role]

    nodes = d.get("nodes")
    if isinstance(nodes, dict):
        vae_values = [str((mf.get("vae") or "")), str((mf.get("audio_vae") or ""))]
        loras = values.get("loras") or []
        lora_idx = 0
        for node in nodes.values():
            if not isinstance(node, dict):
                continue
            ins = node.get("inputs")
            if not isinstance(ins, dict):
                continue
            ct = node.get("class_type")
            if ct == "UNETLoader" and isinstance(ins.get("unet_name"), dict) and values.get("diffusion"):
                ins["unet_name"]["v"] = values["diffusion"]
            elif ct == "CLIPLoader" and isinstance(ins.get("clip_name"), dict) and values.get("text_encoder"):
                ins["clip_name"]["v"] = values["text_encoder"]
            elif ct == "VAELoader" and isinstance(ins.get("vae_name"), dict):
                cur = str(ins["vae_name"].get("v") or "")
                role = "audio_vae" if cur == vae_values[1] and vae_values[1] else "vae"
                if values.get(role):
                    ins["vae_name"]["v"] = values[role]
            elif ct == "LoraLoaderModelOnly" and isinstance(ins.get("lora_name"), dict):
                item = (loras[lora_idx] if lora_idx < len(loras) else None)
                if kind == "image":
                    if values.get("lora"):
                        ins["lora_name"]["v"] = values["lora"]
                    if values.get("lora_strength") is not None and isinstance(ins.get("strength_model"), dict):
                        ins["strength_model"]["v"] = float(values["lora_strength"])
                elif isinstance(item, dict) and item.get("name"):
                    ins["lora_name"]["v"] = item["name"]
                    if isinstance(ins.get("strength_model"), dict):
                        ins["strength_model"]["v"] = float(item.get("strength") or 1.0)
                lora_idx += 1

    backup = path.with_suffix(".json.bak")
    if not backup.exists():
        shutil.copyfile(path, backup)
    fd, tmp = tempfile.mkstemp(prefix="plan-", suffix=".json", dir=str(path.parent))
    os.close(fd)
    try:
        Path(tmp).write_text(json.dumps(d, ensure_ascii=False, indent=1), encoding="utf-8")
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def save(payload: dict) -> dict:
    """保存：根目录 + 当前工作流的模型覆盖；只回写当前选中的两个 plan。"""
    data = load()
    for k in ("model_assets_root", "input_root"):
        if payload.get(k):
            data[k] = str(payload[k]).strip()
    # 多目录模型仓（2026-11-30）：额外根目录列表（绝对路径，主仓之外的合并检索）
    if "extra_roots" in payload:
        extra = payload.get("extra_roots") or []
        if isinstance(extra, list):
            main = resolve_dir(data["model_assets_root"])
            seen, cleaned = set(), []
            for x in extra:
                xp = Path(str(x).strip())
                if not str(x).strip() or not xp.is_absolute() or not xp.is_dir():
                    continue
                if xp in seen or xp.resolve() == main.resolve():
                    continue
                seen.add(xp)
                cleaned.append(str(xp))
            data["extra_roots"] = cleaned
    for kind in ("image", "video"):
        sec = payload.get(kind) or {}
        if not isinstance(sec, dict):
            continue
        plan = Path(str(sec.get("plan") or data[kind]["plan"])).name
        data[kind]["plan"] = plan
        values = _blank(kind)
        for k, v in sec.items():
            if k in values:
                values[k] = v
        data[kind].setdefault("per_plan", {})[plan] = values
        plan_path(kind, plan)                       # 校验 plan 存在
    _atomic_yaml(data)
    for kind in ("image", "video"):
        plan = data[kind]["plan"]
        _patch_plan(kind, plan, active(kind, data))
    return view()
