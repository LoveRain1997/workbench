# -*- coding: utf-8 -*-
"""Model Hub（改造方案 §6.8）：Provider / Adapter / Model Profile / Capability / Role Binding。

- 模型注册表与 submissions/registry.json **分开**（前者管模型怎么调用，后者管业务阶段生产什么）
- 迁移期：Provider/Profile 继续读 llm.yaml（LLM）与 generators.yaml（生图）——迁移完成并验证后
  才统一持久化；迁移期不允许新旧两套配置分别成为权威（这里只读两份既有配置作为唯一来源）
- Role Binding 优先级：**系统默认（config/model_bindings.yaml）→ 项目级绑定
  （projects/<pid>/model_bindings.json）→ 单次任务临时覆盖（TaskRequest.model_binding）**
- 用户主动选择模型；能力不兼容在生成前阻止（validate），不静默替代（D7/§9.3）
- Capability 有效值 = Adapter 静态声明 ∩ Profile 配置约束 ∩ Runtime Probe（§6.4）
"""

from __future__ import annotations

import json
import logging
import time
from pathlib import Path

log = logging.getLogger("workbench.glue.hub")

BACKEND = Path(__file__).resolve().parents[1]
BINDINGS_GLOBAL = BACKEND / "config" / "model_bindings.yaml"
HUB_CACHE: dict = {"probe": {}, "ts": 0.0}

# 角色默认绑定（系统默认层）：LLM 各写作角色 → 活跃 LLM 档案；生图/视频 → 摄影机档案/H3
ROLE_DEFAULT_ADAPTER = {
    "outline_writer": "llm", "cast_writer": "llm", "art_writer": "llm",
    "script_writer": "llm", "storyboard_writer": "llm", "h3_prompt_writer": "llm",
    "repair_writer": "llm",
    "image_generator": "media", "video_generator": "media",
    "video_chain_generator": "media",
}

# media 档案（P4 定稿）：生图/视频唯一执行路线 = h3-image-service / h3-video-service
MEDIA_PROFILES = (
    {"profile_id": "media:image", "adapter_id": "media",
     "name": "H3 图像服务（h3-image-service）", "model": "minimax_h3_image",
     "active": True, "source": "media-services", "raw": {}},
    {"profile_id": "media:video", "adapter_id": "media",
     "name": "H3 视频服务（h3-video-service）", "model": "minimax_h3_video_ref2va",
     "active": True, "source": "media-services", "raw": {}},
)


def _read_yaml(p: Path) -> dict:
    if not p.is_file():
        return {}
    import yaml
    return yaml.safe_load(p.read_text(encoding="utf-8")) or {}


def _read_json(p: Path) -> dict:
    if not p.is_file():
        return {}
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return {}


# ---------------- Profiles（迁移期 = 两份既有配置的统一视图） ----------------

def list_profiles() -> list[dict]:
    """统一 Model Profile 视图：llm.yaml providers + generators.yaml providers + H3 内建档。"""
    out = []
    llm = _read_yaml(BACKEND / "config" / "llm.yaml")
    for p in llm.get("providers", []):
        out.append({"profile_id": f"llm:{p.get('id')}", "adapter_id": "llm",
                    "name": p.get("name") or p.get("id"),
                    "model": p.get("model"), "format": p.get("format", "openai_compatible"),
                    "active": p.get("id") == llm.get("active_id"),
                    "source": "llm.yaml", "raw": {k: v for k, v in p.items() if k != "api_key"}})
    out.extend(dict(p) for p in MEDIA_PROFILES)
    return out


def get_profile(profile_id: str) -> dict | None:
    return next((p for p in list_profiles() if p["profile_id"] == profile_id), None)


def resolve_profile(profile_id: str | None, adapter_id: str) -> dict:
    """按 profile_id 取迁移期 provider dict；None → 该 adapter 的活跃档案。"""
    from config import settings as _s
    if profile_id:
        p = get_profile(profile_id)
        if p is None:
            raise KeyError(f"模型档案不存在：{profile_id}")
        if p["adapter_id"] != adapter_id:
            raise ValueError(f"档案 {profile_id} 是 {p['adapter_id']} 适配器，任务需要 {adapter_id}")
        if adapter_id == "llm":
            provs = {x.get("id"): x for x in (_read_yaml(BACKEND / "config" / "llm.yaml").get("providers", []))}
            return provs.get(p["raw"].get("id"), p["raw"])
        return p["raw"]
    if adapter_id == "llm":
        act = _s.load_active() if hasattr(_s, "load_active") else None
        if act:
            return act
        llm = _read_yaml(BACKEND / "config" / "llm.yaml")
        provs = {x.get("id"): x for x in llm.get("providers", [])}
        return provs[llm["active_id"]]
    return {}                      # media 内建档（配置在 media-services.yaml，无 provider dict）


# ---------------- Capability（声明 ∩ Profile 约束 ∩ Probe） ----------------

def effective_capabilities(adapter_id: str, profile_id: str | None = None) -> dict:
    if adapter_id == "media":
        cap = {"gpu_required": True, "notes": ["生图/视频唯一执行路线：h3 双服务（media-services.yaml）"]}
    else:
        from glue.adapters import create_adapter
        prof_raw = resolve_profile(profile_id, adapter_id)
        ad = create_adapter(adapter_id, prof_raw if isinstance(prof_raw, dict) else None)
        cap = ad.describe_capabilities().model_dump()
    probe = runtime_probe(adapter_id)
    # Profile 约束层：llama_cpp 无流式取消等（当前无额外约束项，保留扩展位）
    # Runtime Probe 层：GPU 适配器在 CPU Torch 下有效能力收窄（GPU 任务不可执行，但能力仍在——生成前阻断）
    if cap.get("gpu_required") and not probe.get("cuda"):
        cap["notes"] = list(cap.get("notes") or []) + [f"运行时探测：{probe.get('note')}（GPU 任务将被生成前校验阻止）"]
    cap["runtime"] = probe
    cap["probed_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
    return cap


def runtime_probe(adapter_id: str) -> dict:
    """运行时探测（缓存 60s）：GPU 环境体检 + LLM 连通最近测试结果（不主动打外网）。"""
    now = time.time()
    if now - HUB_CACHE["ts"] < 60 and adapter_id in HUB_CACHE["probe"]:
        return HUB_CACHE["probe"][adapter_id]
    from glue import resources
    rep = resources.manager.runtime_report()
    out = {"cuda": rep.get("cuda", False), "vram_free_gb": rep.get("vram_free_gb"),
           "note": rep.get("note", "")}
    if adapter_id == "llm":
        llm = _read_yaml(BACKEND / "config" / "llm.yaml")
        provs = {x.get("id"): x for x in llm.get("providers", [])}
        act = provs.get(llm.get("active_id"), {})
        out["last_test"] = act.get("lastTest")           # 设置页测活时间（不在这里打外网）
    HUB_CACHE["probe"][adapter_id] = out
    HUB_CACHE["ts"] = now
    return out


# ---------------- Role Binding（三级优先） ----------------

def _global_bindings() -> dict:
    return _read_yaml(BINDINGS_GLOBAL)


def project_bindings(root: Path) -> dict:
    """项目级绑定（projects/<pid>/model_bindings.json）：{roles: {role: profile_id}}"""
    return _read_json(root / "model_bindings.json")


def resolve_binding(task_role: str, root: Path | None = None,
                    override: dict | None = None) -> dict:
    """角色 → {adapter_id, profile_id}。优先级：任务覆盖 > 项目级 > 系统默认（§6.8）。"""
    adapter_id = ROLE_DEFAULT_ADAPTER.get(task_role)
    if not adapter_id:
        raise ValueError(f"未知任务角色 {task_role}（可选：{sorted(ROLE_DEFAULT_ADAPTER)}）")
    profile_id = None
    if root is not None:
        profile_id = (project_bindings(root).get("roles") or {}).get(task_role)
    if override:
        adapter_id = override.get("adapter_id") or adapter_id
        profile_id = override.get("profile_id") or profile_id
    return {"adapter_id": adapter_id, "profile_id": profile_id}


def set_project_binding(root: Path, task_role: str, profile_id: str | None) -> dict:
    """项目级绑定写入（None=清除该项目该角色的覆盖，回落系统默认）。"""
    if task_role not in ROLE_DEFAULT_ADAPTER:
        raise ValueError(f"未知任务角色 {task_role}")
    if profile_id:
        prof = get_profile(profile_id)
        if prof is None:
            raise ValueError(f"模型档案不存在：{profile_id}")
        if prof["adapter_id"] != ROLE_DEFAULT_ADAPTER[task_role]:
            raise ValueError(f"角色 {task_role} 需要 {ROLE_DEFAULT_ADAPTER[task_role]} 适配器，"
                             f"档案 {profile_id} 是 {prof['adapter_id']}")
    p = root / "model_bindings.json"
    doc = _read_json(p) or {"roles": {}}
    if profile_id:
        doc.setdefault("roles", {})[task_role] = profile_id
    else:
        doc.get("roles", {}).pop(task_role, None)
    p.write_text(json.dumps(doc, ensure_ascii=False, indent=1), encoding="utf-8")
    return doc


def default_bindings_doc() -> dict:
    """系统默认绑定视图（yaml；缺省 = ROLE_DEFAULT_ADAPTER + 活跃档案）。"""
    doc = _global_bindings()
    if not doc.get("roles"):
        profs = list_profiles()
        active_llm = next((p["profile_id"] for p in profs if p["adapter_id"] == "llm" and p["active"]), None)
        active_img = next((p["profile_id"] for p in profs if p["adapter_id"] == "media"
                           and p["profile_id"].endswith(":image")), None)
        active_vid = next((p["profile_id"] for p in profs if p["adapter_id"] == "media"
                           and p["profile_id"].endswith(":video")), None)
        doc["roles"] = {r: (active_llm if v == "llm"
                            else active_img if r == "image_generator"
                            else active_vid if v == "media" else active_llm)
                        for r, v in ROLE_DEFAULT_ADAPTER.items()}
    doc["note"] = "权威 = llm.yaml（LLM）+ media-services.yaml（生图/视频双服务）；本文件只存角色→档案映射"
    return doc
