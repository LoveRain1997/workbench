"""JSON 输出保障组合拳（借鉴 Shinsekai dialog_repair / yovoice ExtractJSON）。

1. ExtractJSON：截取首个 `{` 到最后一个 `}`，容忍 Markdown 围栏
2. 修复重试 ≤2：原回复回填对话 + 修复指令（措辞升级）
3. 诊断日志：是否含围栏/是否合法 JSON，不记内容
"""

import json
import logging
import re
import time
from pathlib import Path

from config import settings

log = logging.getLogger("workbench.llm.json")

DIAG_LOG = Path(__file__).parent.parent / "logs" / "llm_diag.log"

REPAIR_PROMPT_1 = ("That reply is not valid JSON. Reformat your immediately preceding "
                   "answer as a single JSON object. Return only the JSON object — "
                   "no prose, no Markdown fences, no extra text.")
REPAIR_PROMPT_2 = ("That reply is STILL not valid JSON. Return the complete JSON object "
                   "only. No explanations, no markdown, no code fences.")


def extract_json(text: str) -> dict | list | None:
    """从容错角度提取 JSON 对象/数组：容忍围栏/前后缀文本。"""
    if text is None:
        return None
    s = text.strip()
    # 剥 <think>...</think>（推理模型常见）
    s = re.sub(r"<think>.*?</think>", "", s, flags=re.S).strip()
    # 剥 ```json ... ``` 围栏
    fence = re.search(r"```(?:json)?\s*(.*?)\s*```", s, flags=re.S)
    if fence:
        s = fence.group(1).strip()
    for open_ch, close_ch in (("{", "}"), ("[", "]")):   # 对象优先，数组兜底（eps 裸数组契约）
        start, end = s.find(open_ch), s.rfind(close_ch)
        if start != -1 and end > start:
            try:
                obj = json.loads(s[start:end + 1])
                if isinstance(obj, (dict, list)):
                    return obj
            except json.JSONDecodeError:
                continue
    return None


def diag(provider_id: str, raw: str, ok: bool, phase: str) -> None:
    """诊断日志：只记形态，不记内容。"""
    try:
        settings.ensure_log_dir()
        has_fence = "```" in (raw or "")
        valid = (raw or "").strip().startswith("{") and raw.strip().endswith("}")
        with open(DIAG_LOG, "a", encoding="utf-8") as f:
            f.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} provider={provider_id} "
                    f"phase={phase} ok={ok} fenced={has_fence} looks_json={valid} "
                    f"len={len(raw or '')}\n")
    except OSError:
        log.warning("诊断日志写入失败", exc_info=True)


def parse_with_repair(provider_id: str, raw: str,
                      retry_call) -> dict | list:
    """解析 + 修复重试。

    retry_call(repair_prompt) -> str：由 client 注入，把修复指令追加进对话再问一次。
    两次修复后仍失败 → ValueError（消息给 AI/用户看，不暴露 key）。
    """
    obj = extract_json(raw)
    diag(provider_id, raw, obj is not None, "first")
    if obj is not None:
        return obj
    last_raw = raw
    for attempt, repair in enumerate((REPAIR_PROMPT_1, REPAIR_PROMPT_2), 1):
        raw2 = retry_call(repair)
        last_raw = raw2
        obj = extract_json(raw2)
        diag(provider_id, raw2, obj is not None, f"repair{attempt}")
        if obj is not None:
            return obj
    settings.sanitize_error(last_raw[:120])  # 脱敏预热（确保 key 不进异常）
    raise ValueError("LLM 未返回合法 JSON（已自动重试 2 次）；原始输出见 logs/llm_diag.log 上下文")
