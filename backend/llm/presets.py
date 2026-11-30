"""内置 LLM 预设（全 API 接入，进程内直调已移除）。

endpoint 分档控制可编辑字段：
- local  ：本机 API 服务（llama-server / Ollama / LM Studio），可改地址，模型名必填，无需 key
- fixed  ：地址固定，填 key + 模型名
- custom ：全部可填

对齐 Open WebUI「Connections」范式：本地 gguf 也经 API（llama-server --port 8080），
工作台不再 import llama_cpp、不加载权重——所有服务商统一走 HTTP Chat Completions。
"""

PRESETS = {
    "local_qwen": {
        "preset": "local_qwen",
        "name": "本地模型 API（llama-server）",
        "format": "openai_compatible",
        "base_url": "http://127.0.0.1:8080/v1",
        "model": "",                       # 必填：服务侧模型 ID（不是 gguf 路径）
        "endpoint": "local",
        "needs_key": False,
    },
    "glm_zhipu": {
        "preset": "glm_zhipu",
        "name": "智谱 GLM（Coding Plan）",
        "format": "openai_compatible",
        "base_url": "https://open.bigmodel.cn/api/coding/paas/v4",
        "model": "",
        "endpoint": "fixed",
        "needs_key": True,
        "context": 1048576,               # 在线模型默认 1M：正本小说直接全本塞入
    },
    "deepseek": {
        "preset": "deepseek", "name": "DeepSeek", "format": "openai_compatible",
        "base_url": "https://api.deepseek.com/v1", "model": "deepseek-chat",
        "endpoint": "fixed", "needs_key": True,
        "context": 1048576,               # 在线模型默认 1M：正本小说直接全本塞入
    },
    "kimi_moonshot": {
        "preset": "kimi_moonshot", "name": "Kimi（月之暗面）", "format": "openai_compatible",
        "base_url": "https://api.moonshot.cn/v1", "model": "moonshot-v1-32k",
        "endpoint": "fixed", "needs_key": True,
        "context": 1048576,               # 在线模型默认 1M：正本小说直接全本塞入
    },
    "qwen_dashscope": {
        "preset": "qwen_dashscope", "name": "通义千问（百炼）", "format": "openai_compatible",
        "base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1", "model": "qwen-plus",
        "endpoint": "fixed", "needs_key": True,
        "context": 1048576,               # 在线模型默认 1M：正本小说直接全本塞入
    },
    "doubao_volc": {
        "preset": "doubao_volc", "name": "豆包（火山方舟）", "format": "openai_compatible",
        "base_url": "https://ark.cn-beijing.volces.com/api/v3", "model": "",
        "endpoint": "fixed", "needs_key": True,
        "context": 1048576,               # 在线模型默认 1M：正本小说直接全本塞入
    },
    "openrouter": {
        "preset": "openrouter", "name": "OpenRouter（聚合）", "format": "openai_compatible",
        "base_url": "https://openrouter.ai/api/v1", "model": "",
        "endpoint": "fixed", "needs_key": True,
        "context": 1048576,               # 在线模型默认 1M：正本小说直接全本塞入
    },
    "ollama_local": {
        "preset": "ollama_local", "name": "Ollama（本机）", "format": "openai_compatible",
        "base_url": "http://127.0.0.1:11434/v1", "model": "",
        "endpoint": "local", "needs_key": False,
    },
    "lmstudio_local": {
        "preset": "lmstudio_local", "name": "LM Studio（本机）", "format": "openai_compatible",
        "base_url": "http://127.0.0.1:1234/v1", "model": "",
        "endpoint": "local", "needs_key": False,
    },
    "anthropic_claude": {
        "preset": "anthropic_claude", "name": "Claude（Anthropic 协议）", "format": "anthropic",
        "base_url": "https://api.anthropic.com/v1", "model": "claude-sonnet-4-5",
        "endpoint": "fixed", "needs_key": True,
        "context": 1048576,               # 在线模型默认 1M：正本小说直接全本塞入
    },
    "custom_openai": {
        "preset": "custom_openai",
        "name": "自定义（OpenAI 兼容）",
        "format": "openai_compatible",
        "base_url": "",
        "model": "",
        "endpoint": "custom",
        "needs_key": False,
        "context": 1048576,               # 在线模型默认 1M：正本小说直接全本塞入
    },
}


def apply_preset(provider: dict) -> dict:
    """新建档案时从预设补齐默认字段（用户已填的字段不覆盖）。"""
    p = PRESETS.get(provider.get("preset"), PRESETS["custom_openai"])
    out = dict(provider)
    for k in ("format", "base_url", "endpoint", "needs_key"):
        out.setdefault(k, p.get(k))
    # 上下文：在线预设默认 1M（正本小说全本塞入）；本地预设未声明 → 8192 兜底
    out.setdefault("context", p.get("context", 8192))
    # 模型名一律由用户填写（fixed 预设可能带了示例模型，仍需在保存前确认）——不允许留空后补
    out.setdefault("temperature", 0.2)   # 低温度：JSON 输出稳定性优先
    # 输出默认 16k：思维模型推理 token 与正文共享 max_tokens，4k 会被思考吃光（本地/在线一致）
    out.setdefault("max_tokens", 16384)
    return out
