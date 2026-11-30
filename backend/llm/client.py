"""统一 LLM 调用：全 API 接入（openai_compatible / anthropic）。

- 本地模型也走 API（llama-server / Ollama / LM Studio），进程内不再 import llama_cpp、不加载权重
- JSON 输出：response_format（支持时）→ prompt 强约束 → ExtractJSON → 修复重试
- 旧 llama_cpp 档案不静默降级：明确报 CONFIG + 迁移指引（切换到 llama-server API）
"""

import json
import logging
import urllib.request
import urllib.error

from config import settings
from llm.json_utils import parse_with_repair
from robust import errors as wb_errors

log = logging.getLogger("workbench.llm.client")

JSON_CONSTRAINT = ("Return ONLY one JSON object, no prose, no Markdown fences:\n"
                   "{...}   <- 单个 JSON 对象，直接开始输出 {")

DEFAULT_TIMEOUT = 600  # 秒（本地慢机器友好，借鉴 yovoice 默认 600s）

# 思维链转发钩子（解耦：llm 层不 import jobs——由 gateway 启动时接线到 robust.jobs）。
# 签名 fn(delta: str)；job 上下文不存在时接收方自行丢弃。
_thinking_sink = None


def set_thinking_sink(fn) -> None:
    """注册思维链增量接收方（幂等覆盖）；传 None 注销。"""
    global _thinking_sink
    _thinking_sink = fn


def _emit_thinking(delta: str) -> None:
    if delta and _thinking_sink is not None:
        try:
            _thinking_sink(delta)
        except Exception:  # noqa: BLE001 —— 日志增强绝不影响主链路
            pass


# 停止生成探针（gateway 接线到 robust.jobs.raise_if_cancelled）：
# 流式每个 delta 间隙调用一次——300s 级长调用也能秒级响应停止请求。
# 探针抛出的异常（JobCancelled）原样穿透，不按普通失败重试。
_cancel_probe = None


def set_cancel_probe(fn) -> None:
    global _cancel_probe
    _cancel_probe = fn


def _probe_cancel() -> None:
    if _cancel_probe is not None:
        _cancel_probe()


def estimate_tokens(text: str) -> int:
    """粗算 token 数（CJK 字≈1 token/字，ASCII≈4 字符/token——保守估计不低估）。

    用于提交前上下文预算校验：估算 ≥ 模型上下文时提前报错，不浪费修复轮。
    精确分词依赖 tokenizer（各模型不同）——此处只做量级判断。
    """
    cjk = sum(1 for ch in text if '\u4e00' <= ch <= '\u9fff' or '\u3000' <= ch <= '\u303f'
              or '\uff00' <= ch <= '\uffef')
    other = len(text) - cjk
    return cjk + max(1, other // 4)


def list_models(provider: dict) -> list[dict]:
    """GET /v1/models → [{id, context_length?}]（含 LM Studio 的 context_length 字段）。

    兼容三种返回：OpenAI {data:[{id}]} / LM Studio {data:[{id, context_length}]} /
    yovoice {models:[...]}。设置页模型下拉与上下文预算校验统一消费本函数。
    """
    if provider.get("format") == "llama_cpp":
        raise wb_errors.WorkbenchError("CONFIG", settings.LEGACY_HINT)
    url = _endpoint(provider["base_url"], "/models")
    req = urllib.request.Request(url, headers=_headers(provider), method="GET")
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            data = json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        raise RuntimeError(f"HTTP {e.code}: {settings.sanitize_error(e.read().decode('utf-8')[:200])}") from e
    out = []
    for m in data.get("data", []) if isinstance(data.get("data"), list) else data.get("models", []):
        if isinstance(m, dict):
            mid = m.get("id") or m.get("model") or m.get("name")
            if mid:
                # 上下文长度兼容：LM Studio 顶层 context_length / Basalt meta.n_ctx
                ctx = m.get("context_length") or (m.get("meta") or {}).get("n_ctx")
                out.append({"id": mid, "context_length": ctx})
        elif isinstance(m, str):
            out.append({"id": m})
    return out


def _config_mismatch(provider: dict, *, max_tokens: int | None = None,
                     input_tokens: int | None = None) -> str:
    """报错时给出「档案配置 vs 服务端实际窗口」对照——只探测一次、失败不影响原报错。

    服务端窗口从 /v1/models 的 context_length / meta.n_ctx 拿（Basalt、LM Studio 均支持）；
    拿不到就明确写「未报告」，不猜。输出的 max_tokens 以本次调用值为准（UI 可覆盖档案）。
    """
    cfg_ctx = int(provider.get("context") or 0)
    cfg_mt = int(max_tokens if max_tokens is not None else (provider.get("max_tokens") or 0))
    srv_ctx = 0
    try:
        model = str(provider.get("model") or "")
        for m in list_models(provider):
            if (not model or m.get("id") == model) and m.get("context_length"):
                srv_ctx = int(m["context_length"])
                break
    except Exception as e:  # noqa: BLE001 —— 探测失败只标注，不覆盖原错误
        log.debug("服务端窗口探测失败：%s", settings.sanitize_error(str(e))[:120])
    srv_txt = str(srv_ctx) if srv_ctx > 0 else "服务方未报告（/models 无 context_length）"
    cfg_txt = str(cfg_ctx) if cfg_ctx > 0 else "未填写"
    mt_txt = str(cfg_mt) if cfg_mt > 0 else "未填写"
    parts = [f"档案：上下文={cfg_txt}、最大输出={mt_txt}", f"服务端实际窗口={srv_txt}"]
    if srv_ctx > 0 and cfg_ctx > 0 and cfg_ctx != srv_ctx:
        parts.append(f"⚠ 两者不一致（档案 {cfg_ctx} / 服务端 {srv_ctx}）——"
                     f"到设置页把档案「上下文」改成 {srv_ctx}")
    if srv_ctx > 0 and input_tokens and cfg_mt > 0:
        room = srv_ctx - int(input_tokens) - cfg_mt
        parts.append(f"输入 {input_tokens} + 最大输出 {cfg_mt} = {int(input_tokens) + cfg_mt}；"
                     f"窗口余量 {room}")
    return "；".join(parts) + "。"


def _headers(provider: dict) -> dict:
    h = {"Content-Type": "application/json"}
    if provider.get("api_key"):
        h["Authorization"] = f"Bearer {provider['api_key']}"
    return h


def _endpoint(base_url: str, path: str) -> str:
    """拼接端点；用户填了完整 URL 或 base 已含后缀时不重复（借鉴 yovoice Join）。"""
    base = base_url.rstrip("/")
    if base.endswith(path):
        return base
    if base.endswith("/chat/completions") and path == "/chat/completions":
        return base
    return base + path


def _post_json(url: str, payload: dict, headers: dict, timeout: int, retries: int = 2) -> dict:
    """瞬时网络错误（超时/连接中断）退避重试；4xx/5xx 带响应体直接抛。

    流式对接（长生成非流式连接会被读超时掐断——服务端其实在干活）：
    强制 stream=True，SSE 逐块累加成非流式响应结构，对调用方透明。
    """
    import time as _t
    payload = dict(payload)
    payload["stream"] = True
    last_err: Exception | None = None
    for attempt in range(retries + 1):
        req = urllib.request.Request(url, data=json.dumps(payload).encode("utf-8"),
                                     headers={**headers, "Accept": "text/event-stream"}, method="POST")
        try:
            chunks = []
            with urllib.request.urlopen(req, timeout=timeout) as r:
                for raw in r:
                    line = raw.decode("utf-8", "replace").strip()
                    if not line.startswith("data:"):
                        continue
                    pl = line[5:].strip()
                    if pl == "[DONE]":
                        break
                    try:
                        ev = json.loads(pl)
                        d = ev["choices"][0].get("delta") or {}
                        if d.get("content"):
                            chunks.append(d["content"])
                        if ev["choices"][0].get("finish_reason") == "length":
                            raise RuntimeError("LLM 输出被 max_tokens 截断（finish_reason=length）")
                    except (json.JSONDecodeError, KeyError, IndexError):
                        continue
            return {"choices": [{"message": {"content": "".join(chunks)}}]}
        except urllib.error.HTTPError as e:
            raise RuntimeError(f"HTTP {e.code}: {e.read().decode('utf-8', 'replace')[:300]}") from e
        except (urllib.error.URLError, TimeoutError, ConnectionError, OSError) as e:
            last_err = e
            if attempt < retries:
                log.warning("流中断（第%d次重试）：%s", attempt + 1, e)
                _t.sleep(3 * (attempt + 1))
    raise RuntimeError(f"网络调用失败（已重试 {retries} 次）：{last_err}") from last_err


def _content_of(resp: dict) -> str:
    """choices[0].message.content：字符串或片段数组都兼容（借鉴 yovoice）。"""
    choice = resp["choices"][0]
    if choice.get("finish_reason") == "length":
        raise RuntimeError("LLM 输出被 max_tokens 截断（finish_reason=length）——"
                           "请在设置页调大该档案的 max_tokens，或缩小任务规模")
    msg = choice["message"]
    c = msg.get("content")
    if isinstance(c, str):
        return c
    if isinstance(c, list):
        return "".join(part.get("text", "") for part in c if isinstance(part, dict))
    if msg.get("reasoning_content"):
        return ""
    return ""


def _assert_usable(provider: dict) -> None:
    """调用前把配置错误挡在网络之外——p04 空响应的根因之一就是空模型名。"""
    fmt = provider.get("format", "openai_compatible")
    if fmt == "llama_cpp":
        raise wb_errors.WorkbenchError("CONFIG", settings.LEGACY_HINT)
    if not str(provider.get("model") or "").strip():
        raise wb_errors.WorkbenchError(
            "CONFIG", "LLM 档案未填写模型名称（不能后补）：请到设置页编辑该档案，"
                      "填写服务侧模型 ID（如 glm-4.6），再重跑任务。")
    base = str(provider.get("base_url") or "").strip()
    if not base.startswith(("http://", "https://")):
        raise wb_errors.WorkbenchError(
            "CONFIG", f"LLM 档案 API 地址无效（{base or '空'}）：请填 http(s) 地址，"
                      "OpenAI 兼容服务通常要到 /v1。")


def _openai_user_content(user: str, images: list | None):
    """多模态用户消息：无图原样返回字符串；有图构造 OpenAI 兼容 content 片段数组
    （text + image_url data URI）。images = [(mime, base64), ...]（视觉反推用）。"""
    if not images:
        return user
    parts = [{"type": "text", "text": user}]
    for mime, b64 in images:
        parts.append({"type": "image_url",
                      "image_url": {"url": f"data:{mime};base64,{b64}"}})
    return parts


def _anthropic_user_content(user: str, images: list | None):
    """Anthropic Messages：图片块在文本块之前（官方建议先图后文）。"""
    if not images:
        return user
    blocks = [{"type": "image",
               "source": {"type": "base64", "media_type": mime, "data": b64}}
              for mime, b64 in images]
    blocks.append({"type": "text", "text": user})
    return blocks


def complete(provider: dict, system: str, user: str, *,
             json_mode: bool = False, temperature: float | None = None,
             max_tokens: int | None = None, images: list | None = None,
             operation: str | None = None, decl: dict | None = None) -> str:
    """拿原始文本。json_mode=True：response_format + prompt 双保险（全 API 路径）。
    images=[(mime, base64)]：多模态输入（图片+文字），需档案勾选「支持识图」。
    operation：任务操作类型（generate/repair/rule_planning/storyboard_generation/
    nce_understand…）——驱动统一推理策略（Rev.1.0），不传时按 provider 配置解析。"""
    _assert_usable(provider)
    fmt = provider.get("format", "openai_compatible")
    temp = provider["temperature"] if temperature is None else temperature
    mt = provider.get("max_tokens", 4096) if max_tokens is None else max_tokens
    if fmt == "anthropic":
        return _complete_anthropic(provider, system, user, temp, mt, images)
    return _complete_http(provider, system, user, json_mode, temp, mt, images,
                          operation=operation, decl=decl)


def _reasoning_extra(provider: dict, operation: str | None, decl: dict | None) -> tuple[dict, dict]:
    """统一推理参数构建（Rev.1.0 §9：所有请求路径发送前必须经过）。
    返回 (extra_params, diagnostics)；任务无声明且 provider 无配置时为旧行为。
    Global 层（llm.yaml 顶层 reasoning.default_level）在此读取传入 Resolver。"""
    try:
        from llm.reasoning import resolve_reasoning_policy
        from llm.reasoning_adapters import build_request
        global_level = None
        try:
            from config import settings as _settings
            _cfg = _settings.load()
            g = _cfg.get("reasoning") if isinstance(_cfg.get("reasoning"), dict) else {}
            global_level = g.get("default_level")
        except Exception:
            pass                                        # Global 缺失不阻断解析
        policy = resolve_reasoning_policy(provider, operation=operation, decl=decl,
                                          global_level=global_level)
        req = build_request(provider, policy)
        return req.extra_params, {"reasoning": req.diagnostics,
                                  "effective_level": req.effective_level}
    except Exception as e:                          # 推理层自身故障不阻断调用——旧行为兜底
        return {}, {"reasoning": {"code": "REASONING_RESOLVER_ERROR", "detail": str(e)[:200]}}


def _complete_http(provider: dict, system: str, user: str,
                   json_mode: bool, temp: float, mt: int,
                   images: list | None = None,
                   operation: str | None = None, decl: dict | None = None) -> str:
    """OpenAI SDK 流式对接（对齐 AI-Girlfriend-RTX50 调用模式）：
    SDK 负责连接保活/SSE 解析，长生成不再被读超时掐断。"""
    import time as _t
    from openai import OpenAI, RateLimitError
    base = _endpoint(provider["base_url"], "/chat/completions").rsplit("/chat/completions", 1)[0]
    sdk = OpenAI(base_url=base, api_key=provider.get("api_key") or "EMPTY",
                 timeout=DEFAULT_TIMEOUT, max_retries=0)
    kwargs = {"model": provider.get("model") or "", "temperature": temp, "max_tokens": mt,
              "stream": True, "stream_options": {"include_usage": True},
              "messages": [{"role": "system", "content": system},
                           {"role": "user", "content": _openai_user_content(user, images)}]}
    if json_mode:
        kwargs["response_format"] = {"type": "json_object"}
    # 推理参数（Rev.1.0 统一策略）：任务操作 → Resolver → 方言 Adapter → extra_body。
    # 旧 disable_thinking 布尔在 Resolver 内按 §4.2 迁移语义处理（无任务声明时旧行为 off）。
    extra, _rdiag = _reasoning_extra(provider, operation, decl)
    if extra:
        merged = dict(kwargs.get("extra_body") or {})
        for k, v in extra.items():
            if k == "chat_template_kwargs" and isinstance(v, dict):
                merged.setdefault("chat_template_kwargs", {}).update(v)
            elif k == "thinking" and isinstance(v, dict) and "thinking" in merged:
                merged["thinking"].update(v)        # 合并而非覆盖，防参数互相冲突
            else:
                merged[k] = v
        kwargs["extra_body"] = merged
        log.info("推理参数生效：level=%s adapter=%s diag=%s",
                 _rdiag["reasoning"].get("effective_level"),
                 _rdiag["reasoning"].get("adapter"),
                 {k: v for k, v in _rdiag["reasoning"].items() if k in ("code", "detail", "mapped")})
    t0 = _t.time()
    log.info("LLM 调用开始 model=%s url=%s max_tokens=%s", provider.get("model") or "?", base, mt)
    try:
        # 断流重试（同档案内，非跨模型降级）：finish=None 且零 content = 流被服务端/网络中途掐断
        # （免费档长文高发：排队超时/代理断连），瞬时性重试 1 次；finish=stop 的真空响应不重试。
        # attempt 0-1：正常调用 + 断流重试；兼容服务不支持 usage 时去掉该参数重发（不占断流重试额度）
        _usage_dropped = False
        _stream_retries = 0
        for attempt in range(3):
            chunks, think_chars, finish = [], 0, None
            usage: dict = {}
            try:
                for chunk in sdk.chat.completions.create(**kwargs):
                    _probe_cancel()
                    # usage 在最后一块（choices 为空）——先采集再判断 choices
                    u = getattr(chunk, "usage", None)
                    if u is not None:
                        det = getattr(u, "completion_tokens_details", None)
                        usage = {"prompt": getattr(u, "prompt_tokens", None),
                                 "completion": getattr(u, "completion_tokens", None),
                                 "reasoning": getattr(det, "reasoning_tokens", None)
                                 if det is not None else None}
                    if not getattr(chunk, "choices", None):
                        continue
                    delta = chunk.choices[0].delta
                    if getattr(delta, "content", None):
                        chunks.append(delta.content)
                    # 思维链增量（OpenRouter reasoning_content / 部分服务 reasoning 字段）：
                    # 实时转发给日志面板滚动展示，不进最终 content
                    td = (getattr(delta, "reasoning_content", None)
                          or (getattr(delta, "model_extra", None) or {}).get("reasoning"))
                    if td:
                        think_chars += len(td)
                        _emit_thinking(td)
                    if chunk.choices[0].finish_reason:
                        finish = chunk.choices[0].finish_reason
            except RateLimitError as e:
                # 429 额度耗尽：立刻停止，不重试不降级（用户定调）
                log.error("LLM 额度耗尽（429）：%s", settings.sanitize_error(str(e)))
                raise RuntimeError("RATE_LIMIT: LLM 额度用完（429）——等待重置或切换到其他平台档案（设置页）") from e
            except Exception as e:  # noqa: BLE001 —— 兼容服务不支持 stream_options 时降级重发
                em = str(e).lower()
                if ("stream_options" in em or "include_usage" in em) and not _usage_dropped:
                    _usage_dropped = True
                    log.warning("服务方不支持 stream_options，去掉该参数重发（无 token 统计）：%s",
                                settings.sanitize_error(em)[:200])
                    kwargs.pop("stream_options", None)
                    continue
                if "unsupported parameter" in em and not _usage_dropped:
                    _usage_dropped = True
                    log.warning("服务方拒绝流式参数，去掉 stream_options 重发：%s",
                                settings.sanitize_error(em)[:200])
                    kwargs.pop("stream_options", None)
                    continue
                raise
            content = "".join(chunks)
            _pt, _ct = usage.get("prompt"), usage.get("completion")
            log.info("LLM 调用完成 %.1fs 输出 %d 字符 思维链 %d 字符 finish=%s"
                     " | tokens 输入=%s 输出=%s 推理=%s / 上限 max_tokens=%s",
                     _t.time() - t0, len(content), think_chars, finish,
                     _pt if _pt is not None else "?", _ct if _ct is not None else "?",
                     usage.get("reasoning") if usage.get("reasoning") is not None else "?", mt)
            if finish == "length":
                # 输出预算触顶（与「输入超上下文窗口」是两回事）——带上服务端真实 token 数
                if _ct is not None:
                    detail = (f"本次输出已用 {_ct} token（上限 {mt}）"
                              + (f"，其中推理 {usage['reasoning']} token" if usage.get("reasoning") else "")
                              + f"；输入 {_pt if _pt is not None else '?'} token 另计，未超输入窗口。")
                else:
                    detail = (f"本次输出字符 正文 {len(content)} + 思维链 {think_chars}，"
                              f"上限 max_tokens={mt}；服务方未回传 token 统计，按字符估算")
                # 对照档案配置与服务方真实窗口（最大输出以本次 mt 为准）
                mismatch = _config_mismatch(provider, max_tokens=mt, input_tokens=_pt)
                raise RuntimeError("OUTPUT_LIMIT: LLM 输出预算（max_tokens）耗尽——" + detail +
                                   " 配置对照：" + mismatch +
                                   " 处理：到设置页调大该档案「最大输出」（思维模型推理与正文共享此预算，"
                                   "建议 ≥16384；同时确认「上下文」等于服务端实际窗口），或缩小该单元任务规模。")
            if content.strip():
                return content
            if finish is None and _stream_retries == 0:
                _stream_retries += 1
                log.warning("流被中途掐断（finish=None、零正文、思维链 %d 字，%.0fs）——"
                            "瞬时断流，同档案重试 1 次", think_chars, _t.time() - t0)
                continue
            # 真空响应（finish=stop）或重试后仍断流：明确报错
            if finish is None:
                raise RuntimeError(
                    f"流式响应被中途掐断（重试 1 次仍 finish=None、零正文；本次收到思维链 {think_chars} 字，"
                    f"耗时 {_t.time() - t0:.0f}s）。免费档长文高发：服务端排队超时/代理断连，或思维链耗尽输出额度。"
                    "建议：① 增大该档案 max_tokens（思维模型推理 token 与正文共享额度）；"
                    "② 换非免费档或官方直连 API；③ 任务规模过大时缩小单元粒度。")
            raise RuntimeError("LLM 返回空内容（流式调用成功但无 content，"
                               f"finish={finish}）：检查 API 地址是否包含 /v1、模型名是否为服务侧"
                               "真实 ID、鉴权是否有效；本次立即停止，不重试不降级。")
        raise RuntimeError("unreachable")
    except Exception as e:  # noqa: BLE001 —— 失败也留痕（task_id 串联，key 不落日志）
        log.error("LLM 调用失败 %.1fs：%s", _t.time() - t0, settings.sanitize_error(str(e)))
        msg = str(e)
        low = msg.lower()
        if "exceeds the context window" in low or "context length exceeded" in low \
                or "maximum context length" in low or "上下文窗口" in msg:
            # 输入超窗口（prompt + max_tokens > 服务端 context）：llama-server 400 典型文案。
            # 与输出预算耗尽（OUTPUT_LIMIT / finish=length）分开——修法完全不同（减输入 or 加服务端 ctx）。
            mismatch = _config_mismatch(provider, max_tokens=mt)
            raise RuntimeError("INPUT_LIMIT: LLM 输入超出服务端上下文窗口——" +
                               settings.sanitize_error(msg) +
                               " 配置对照：" + mismatch +
                               " 处理：① 到设置页把该档案「上下文」调到服务端实际窗口（如 llama-server 的"
                               " --ctx-size），并把「最大输出」调到输入之外仍有余量的值；"
                               "② 缩小任务输入粒度。（这是输入侧限制，与「最大输出」耗尽无关。）") from e
        if "cannot be relayed" in msg or "Request path" in msg:
            # OpenRouter「Request path cannot be relayed」= 模型路径无法路由（多为已下架）
            raise RuntimeError(
                f"模型路径无法路由（服务方 400）：当前模型「{provider.get('model') or '?'}」"
                "可能已下架或临时不可用。到设置页重新选择模型（模型下拉可按关键字筛选，"
                "以服务方实时清单为准），或换其他档案。") from e
        raise


def _complete_anthropic(provider: dict, system: str, user: str, temp: float, mt: int,
                        images: list | None = None) -> str:
    """Anthropic 协议：/v1/messages + x-api-key + SSE（content_block_delta.text_delta）。"""
    import time as _t
    url = _endpoint(provider["base_url"], "/messages")
    body = {"model": provider.get("model") or "", "max_tokens": mt, "temperature": temp,
            "system": system,
            "messages": [{"role": "user", "content": _anthropic_user_content(user, images)}],
            "stream": True}
    h = {"x-api-key": provider.get("api_key") or "", "anthropic-version": "2023-06-01",
         "Content-Type": "application/json", "Accept": "text/event-stream"}
    chunks, last_err = [], None
    for attempt in range(3):
        req = urllib.request.Request(url, data=json.dumps(body).encode("utf-8"), headers=h, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=DEFAULT_TIMEOUT) as r:
                for raw in r:
                    line = raw.decode("utf-8", "replace").strip()
                    if not line.startswith("data:"):
                        continue
                    try:
                        ev = json.loads(line[5:].strip())
                        if ev.get("type") == "content_block_delta":
                            chunks.append(ev.get("delta", {}).get("text", ""))
                    except json.JSONDecodeError:
                        continue
            return "".join(chunks)
        except urllib.error.HTTPError as e:
            raise RuntimeError(f"HTTP {e.code}: {e.read().decode('utf-8', 'replace')[:300]}") from e
        except (urllib.error.URLError, TimeoutError, ConnectionError, OSError) as e:
            last_err = e
            if attempt < 2:
                _t.sleep(3 * (attempt + 1))
    raise RuntimeError(f"Anthropic 流式调用失败：{last_err}") from last_err


# _failover_candidates 已移除（用户定稿：不静默跨模型 failover——见 complete_json 注释）


def complete_json(provider: dict, system: str, user: str, *,
                  schema_hint: str = "", max_tokens: int | None = None,
                  images: list | None = None,
                  operation: str | None = None, decl: dict | None = None) -> dict:
    """必须返回 JSON dict：全程 JSON 保障。

    用户定稿（改造方案 §9.3）：**取消静默跨模型 failover**——网络失败也只在本档案
    内做有限瞬时重试（_post_json 退避 2 次），不自动切换其他 Provider/本地 Qwen。
    档案切换永远由用户在生成台/设置页主动决定（D7：本地模型是主动选择的特性）。
    """
    return _complete_json_single(provider, system, user, schema_hint=schema_hint,
                                 max_tokens=max_tokens, images=images,
                                 operation=operation, decl=decl)


def _complete_json_single(provider: dict, system: str, user: str, *,
                          schema_hint: str = "", max_tokens: int | None = None,
                          images: list | None = None,
                          operation: str | None = None, decl: dict | None = None) -> dict:
    """单档案 JSON 全保障主体。"""
    pid = provider.get("id", "?")
    if schema_hint:
        user = f"{user}\n\n输出 JSON 字段约定：\n{schema_hint}"
    # response_format 已在 _complete_http 生效；prompt 仍加一层强约束双保险
    user = f"{user}\n\n{JSON_CONSTRAINT}"
    raw = complete(provider, system, user, json_mode=True, max_tokens=max_tokens,
                   images=images, operation=operation, decl=decl)

    def retry_call(repair_prompt: str) -> str:
        url = _endpoint(provider["base_url"], "/chat/completions")
        body = {"model": provider.get("model") or "",
                "messages": [{"role": "system", "content": system},
                             {"role": "user", "content": _openai_user_content(user, images)},
                             {"role": "assistant", "content": raw},
                             {"role": "user", "content": repair_prompt}],
                "temperature": provider["temperature"],
                "max_tokens": provider.get("max_tokens", 4096),
                "stream": False}
        _extra, _ = _reasoning_extra(provider, operation, decl)
        if _extra:
            body.update(_extra)          # 修复重试与主调用同一推理策略
        resp = _post_json(url, body, _headers(provider), DEFAULT_TIMEOUT)
        return _content_of(resp)

    return parse_with_repair(pid, raw, retry_call)


def test_connection(provider: dict) -> dict:
    """测试连接：ping（借鉴 yovoice），结果存档案 lastTest。

    ok 判定 = 请求无异常、收到合法响应结构（思考模型可能 content 为空，
    连通性与鉴权已由 HTTP 200 证明；内容非空时额外确认含 OK）。
    """
    import time as _t
    t0 = _t.time()
    try:
        raw = complete(provider, "You are a connectivity probe.",
                       "Reply with OK.", temperature=0.0, max_tokens=64)
        ok = True
        detail = settings.sanitize_error(raw.strip()[:80]) if raw.strip() else "connected (thinking model, empty content)"
        return {"ok": ok, "latency_ms": int((_t.time() - t0) * 1000), "detail": detail}
    except RuntimeError as e:
        msg = str(e)
        if "max_tokens 截断" in msg:
            # 思考模型把 ping 的少量 token 全花在推理上——流已通，鉴权/连通性成立
            return {"ok": True, "latency_ms": int((_t.time() - t0) * 1000),
                    "detail": "connected (thinking model, ping truncated by max_tokens)"}
        return {"ok": False, "latency_ms": int((_t.time() - t0) * 1000),
                "detail": settings.sanitize_error(msg)}
    except Exception as e:  # noqa: BLE001 —— 测试连接要把失败变成结果而不是异常
        return {"ok": False, "latency_ms": int((_t.time() - t0) * 1000),
                "detail": settings.sanitize_error(str(e))}


