"""LLM 配置管理：多 provider 档案 + active 指针（借鉴 yovoice AIProviders）。

- 配置文件 config/llm.yaml，原子写（临时文件 + os.replace，借鉴 Shinsekai）
- api_key 只存本地文件；对外一律 KeyMask（首尾 4 位）+ Sanitize 错误脱敏
"""

import copy
import logging
import os
import tempfile
from pathlib import Path

import yaml

log = logging.getLogger("workbench.config")

# 桌面壳/分发模式：配置与日志写外部数据目录，安装目录只读也能运行
_DATA_DIR = Path(os.environ["WB_DATA_DIR"]) if os.environ.get("WB_DATA_DIR") else Path(__file__).parent.parent
CONFIG_PATH = Path(os.environ.get("WB_LLM_CONFIG") or _DATA_DIR / "config" / "llm.yaml")
LOG_DIR = _DATA_DIR / "logs"

API_FORMATS = ("openai_compatible", "anthropic")
LEGACY_HINT = ("内置 llama_cpp 直调已移除：请启动 llama-server（或 Ollama / LM Studio）"
               "的 OpenAI 兼容 API，把 base_url 填为 http://127.0.0.1:8080/v1 一类地址，"
               "模型名填服务侧模型 ID（不是 gguf 路径）。")


def validate_provider(provider: dict, *, existing: dict | None = None, probe: bool = False) -> dict:
    """保存前校验（前端「校验并测试」与后端 upsert 共用）。不读取密钥文件内容。"""
    p = dict(provider or {})
    if str(p.get("format") or "").strip() == "llama_cpp":
        return {"ok": False, "code": "PROVIDER_LEGACY_DIRECT", "hint": LEGACY_HINT}
    fmt = str(p.get("format") or "openai_compatible").strip()   # 旧档案缺 format 按默认 API 形态
    if fmt not in API_FORMATS:
        return {"ok": False, "code": "PROVIDER_FORMAT",
                "hint": f"接入方式只能是 OpenAI 兼容或 Anthropic API，收到：{fmt or '空'}"}
    if not str(p.get("name") or "").strip():
        return {"ok": False, "code": "PROVIDER_NAME_REQUIRED", "hint": "档案名称必填"}
    base = str(p.get("base_url") or "").strip()
    if not base.startswith(("http://", "https://")):
        return {"ok": False, "code": "PROVIDER_BASE_URL_INVALID",
                "hint": "API 地址必填且以 http:// 或 https:// 开头"}
    if not str(p.get("model") or "").strip() and not probe:
        return {"ok": False, "code": "PROVIDER_MODEL_REQUIRED",
                "hint": "模型名称必填（不能留空后补；本地服务也要填服务侧模型 ID）"}
    out = {"ok": True, "code": "OK", "hint": "", "models": []}
    if probe:
        from llm import client as llm_client               # 延迟导入避免环
        if not str(p.get("model") or "").strip():
            try:
                # 未选模型：连通性校验降级为只拉 /models——列表拉通即代表 Key/地址可用，
                # 模型留待用户从下拉选择（保存时才强校验）
                out["models"] = [{"id": m.get("id"), "context_length": m.get("context_length")}
                                 for m in llm_client.list_models(p) if m.get("id")]
            except Exception as e:  # noqa: BLE001
                out.update({"ok": False, "code": "PROVIDER_PROBE_FAILED",
                            "hint": sanitize_error(str(e))})
            return out
        try:
            result = llm_client.test_connection(p)
            out["result"] = result
            if not result.get("ok"):
                out.update({"ok": False, "code": "PROVIDER_PROBE_FAILED",
                            "hint": sanitize_error(str(result.get("detail") or "连接测试失败"))})
            else:
                try:
                    # 带上服务方报告的 context_length——前端选中模型时自动填入「上下文」
                    out["models"] = [{"id": m.get("id"), "context_length": m.get("context_length")}
                                     for m in llm_client.list_models(p) if m.get("id")]
                except Exception:  # noqa: BLE001 —— /models 不是所有服务都有，不阻断保存
                    pass
        except Exception as e:  # noqa: BLE001
            out.update({"ok": False, "code": "PROVIDER_PROBE_FAILED",
                        "hint": sanitize_error(str(e))})
    return out


def _default_config() -> dict:
    return {"providers": [], "active_id": ""}


def load() -> dict:
    if not CONFIG_PATH.is_file():
        return _default_config()
    with open(CONFIG_PATH, "r", encoding="utf-8") as f:
        data = yaml.safe_load(f) or {}
    data.setdefault("providers", [])
    data.setdefault("active_id", "")
    return data


def save(data: dict) -> None:
    """原子写：写临时文件后 os.replace，避免半截文件。"""
    CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(CONFIG_PATH.parent), suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            yaml.safe_dump(data, f, allow_unicode=True, sort_keys=False)
        os.replace(tmp, CONFIG_PATH)
    finally:
        if os.path.exists(tmp):
            os.remove(tmp)


def get_provider(pid: str) -> dict | None:
    for p in load()["providers"]:
        if p.get("id") == pid:
            return p
    return None


def get_active() -> dict | None:
    data = load()
    for p in data["providers"]:
        if p.get("id") == data["active_id"]:
            return p
    return data["providers"][0] if data["providers"] else None


def upsert(provider: dict) -> dict:
    from llm.presets import apply_preset
    data = load()
    provider = dict(provider or {})
    existing = next((p for p in data["providers"] if p.get("id") == provider.get("id")), None) \
        if provider.get("id") else None
    if existing:
        if not provider.get("preset"):
            provider["preset"] = existing.get("preset") or "custom_openai"
        # 只写/未提交字段保留原值（掩码视图不回传 key；编辑不应静默重置采样参数）
        for k in ("api_key", "max_tokens", "temperature", "context",
                  # 推理配置（Rev.1.0 §11.2）：未提交≠重置——更新其他字段不得丢失推理配置
                  "disable_thinking", "reasoning"):
            if provider.get(k) in (None, ""):
                provider[k] = existing.get(k)
    provider = apply_preset(provider)
    verdict = validate_provider(provider, existing=existing)
    if not verdict["ok"]:
        raise ValueError(verdict["hint"])
    if not provider.get("id"):
        n = len(data["providers"]) + 1
        provider["id"] = f"p{n:02d}-{provider.get('preset', 'custom')}"
    hit = False
    for i, p in enumerate(data["providers"]):
        if p.get("id") == provider["id"]:
            # api_key 是只写字段：掩码视图不回传真值，UI 保存空 key = 保留原值
            if not provider.get("api_key"):
                provider["api_key"] = p.get("api_key") or ""
            provider["lastTest"] = p.get("lastTest") if (
                p.get("base_url") == provider.get("base_url")
                and p.get("model") == provider.get("model")) else None
            data["providers"][i] = provider
            hit = True
            break
    if not hit:
        provider.setdefault("lastTest", None)
        data["providers"].append(provider)
    if not data["active_id"]:
        data["active_id"] = provider["id"]
    save(data)
    return provider


def delete(pid: str) -> dict:
    """删除档案；删的是当前档案则自动回落第一个（yovoice 行为）。"""
    data = load()
    data["providers"] = [p for p in data["providers"] if p.get("id") != pid]
    if data["active_id"] == pid:
        data["active_id"] = data["providers"][0]["id"] if data["providers"] else ""
    save(data)
    return data


def set_active(pid: str) -> dict:
    data = load()
    if pid and not get_provider(pid):
        raise ValueError(f"provider 不存在: {pid}")
    data["active_id"] = pid
    save(data)
    return data


def mask(key: str) -> str:
    """KeyMask：只留首尾 4 位（借鉴 yovoice）。"""
    if not key:
        return ""
    if len(key) <= 8:
        return "*" * len(key)
    return key[:4] + "*" * (len(key) - 8) + key[-4:]


def sanitize_error(msg: str) -> str:
    """错误信息脱敏：去掉 Bearer、替换可能出现的 key、截断 300 字符。"""
    out = str(msg)
    for p in load()["providers"]:
        k = p.get("api_key") or ""
        if k and k in out:
            out = out.replace(k, mask(k))
    out = out.replace("Bearer ", "Bearer ***")
    return out[:300]


def masked_view(data: dict) -> dict:
    """对外输出：api_key → keyMask，其余原样（深拷贝，防误改真值）。"""
    view = copy.deepcopy(data)
    for p in view["providers"]:
        p["keyMask"] = mask(p.get("api_key") or "")
        p.pop("api_key", None)
        legacy = p.get("format") == "llama_cpp"
        p["deprecated"] = legacy
        p["migration_hint"] = LEGACY_HINT if legacy else ""
        verdict = validate_provider(p)
        p["valid"] = verdict["ok"]
        p["validation_hint"] = "" if verdict["ok"] else verdict["hint"]
        p["model_missing"] = verdict["code"] == "PROVIDER_MODEL_REQUIRED"
    return view


def ensure_log_dir() -> Path:
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    return LOG_DIR
