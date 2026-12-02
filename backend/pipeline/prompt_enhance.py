# -*- coding: utf-8 -*-
"""Prompt Enhancer（Rev.3.2 · D2-#3，借鉴 Director prompt_enhancer 思路）：
采样前把参考图（base64）+ 当前提示词喂给 GLM 视觉模型，按任务模板改写——
把简短导演意图扩写成 H3 友好的多镜头描述；参考图作为视觉事实来源（不虚构图外内容）。

边界（用户定稿）：
- 只改写文字提示词；不生成新图、不动工作流、不改采样参数。
- 增强是可选步骤（params.enhance=true 才走）；失败给出明确错误，不静默用原文顶替。
- 模板按任务类型（H3 分镜段/角色设定图/场景图）区分，输出语言可切。
"""

import base64
import json
import logging
from pathlib import Path

from robust import errors as wb_errors

log = logging.getLogger("workbench.prompt_enhance")

OUTPUT_LANGUAGE = ("中文", "English")

# 任务模板：system 角色定位 + 改写目标（与 H3 六段契约兼容——只扩写 detailed_description 语义层）
TEMPLATES = {
    "h3_segment": (
        "你是 MiniMax H3 视频提示词增强器。把用户的分镜段提示词扩写为更适合 H3 全能参考模型"
        "的版本：保持六段结构标记（subject_definitions:/summary:/retention_analysis:/"
        "detailed_description:/overall_soundscape:/non_diegetic_music:）不变，只丰富 "
        "detailed_description 里每个 [Shot k] 的动作细节、镜头衔接（handoff）和画面层次。"
        "参考图提供视觉事实（场景布局/人物外观）——描述必须与图一致，不得虚构图外的人物或道具。"
        "台词 <d>[Chinese]…</d> 原样保留，一个字不动。输出语言：{language}。"),
    "grid": (
        "你是分镜宫格图提示词增强器。把用户的宫格图 prompt 扩写：保持格数、每格景别与"
        "镜头顺序不变，只丰富每格的画面细节、人物姿态和格间动作衔接。角色一致性约束"
        "（同一人/同一服装/同一场景）必须保留。输出语言：{language}。"),
    "character": (
        "你是角色设定图提示词增强器。把用户的角色参考图 prompt 扩写：保持正面全身/三视图/"
        "A-pose 结构不变，只丰富服装材质细节、发型层次和辨识特征。不新增服饰件或道具。"
        "输出语言：{language}。"),
}


def collect_ref_images_b64(image_paths, *, max_images: int = 4, max_px: int = 768):
    """参考图 → base64（GLM 视觉消息格式）；超 max_px 等比缩小（控制 token）。"""
    import base64
    import io
    from PIL import Image
    out = []
    for p in (image_paths or [])[:max_images]:
        fp = Path(p)
        if not fp.is_file():
            continue
        try:
            img = Image.open(fp).convert("RGB")
            w, h = img.size
            if max(w, h) > max_px:
                scale = max_px / max(w, h)
                img = img.resize((int(w * scale), int(h * scale)))
            buf = io.BytesIO()
            img.save(buf, format="JPEG", quality=88)
            out.append("data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode())
        except Exception as e:  # noqa: BLE001
            log.warning("参考图读取失败 %s: %s", p, e)
    return out


def enhance_prompt_sync(*, prompt: str, task_type: str = "h3_segment",
                        image_paths=None, provider: dict | None = None,
                        language: str = "English",
                        max_images: int = 4, qa_loop: bool = True) -> tuple:
    """增强入口：返回 (enhanced_prompt, error)。失败不静默——error 非空时调用方决策。

    2026-12-01 QA 回环（吸收官方 H3 契约）：改写 → 确定性 QA → 有 error 则带问题
    清单做**一次**修复改写 → 复核；复核仍不过诚实报错（不静默用原文顶替）。
    建议级（advisory）只随结果记日志，不阻断生成。"""
    if not (prompt or "").strip():
        return None, "空提示词无可增强"
    tpl = TEMPLATES.get(task_type)
    if tpl is None:
        return None, f"未知任务类型 {task_type!r}（可选：{'/'.join(TEMPLATES)}）"
    system = tpl.format(language=language)
    images = collect_ref_images_b64(image_paths, max_images=max_images)

    provider = provider or {}
    base_url = (provider.get("base_url") or "").rstrip("/")
    model = provider.get("model") or ""
    api_key = provider.get("api_key") or ""
    if not base_url or not model:
        return None, "LLM 档案未配置（base_url/model 为空）"

    def _chat(sys_text: str, user_text: str) -> tuple:
        # GLM/OpenAI 兼容 chat completions；有图走 vision content 数组，无图纯文本
        import urllib.request
        user_content = [{"type": "text", "text": user_text}]
        for b64 in images:
            user_content.append({"type": "image_url",
                                 "image_url": {"url": b64}})
        body = json.dumps({"model": model, "stream": False,
                           "messages": [{"role": "system", "content": sys_text},
                                        {"role": "user", "content": user_content}],
                           "max_tokens": 4096}).encode("utf-8")
        req = urllib.request.Request(
            base_url + "/chat/completions", data=body, method="POST",
            headers={"Content-Type": "application/json",
                     **({"Authorization": f"Bearer {api_key}"} if api_key else {})})
        try:
            with urllib.request.urlopen(req, timeout=120) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            text = ((data.get("choices") or [{}])[0].get("message") or {}).get("content")
            if not (text or "").strip():
                return None, "增强返回为空"
            return text.strip(), None
        except Exception as e:  # noqa: BLE001
            return None, f"增强请求失败：{type(e).__name__}: {e}"

    text, err = _chat(system, prompt)
    if err:
        return None, err
    if not qa_loop:
        return text, None
    from pipeline import h3_prompt_qa as _qa
    issues = [i for i in _qa.check_prompt(text) if i["severity"] == "error"]
    if not issues:
        for i in _qa.check_prompt(text):
            if i["severity"] == "advisory":
                log.info("增强 QA 建议（不阻断）：%s %s", i["code"], i["message"])
        return text, None
    detail = "\n".join(f"- {i['code']}: {i['message']}" for i in issues[:8])
    repair_sys = (system + "\n\n【修复任务】上一轮改写触发了 H3 确定性 QA 错误。只修正列出的问题，"
                  "其余内容（台词、参考标签、时间码、六段字段）保持原样；不要重写整段风格。")
    fixed, err2 = _chat(repair_sys,
                        "以下是上一轮改写结果和必须修复的 QA 问题：\n\n"
                        + text + "\n\n【QA 问题】\n" + detail)
    if err2:
        return None, f"增强 QA 修复请求失败：{err2}（原草稿不静默采用）"
    again = [i for i in _qa.check_prompt(fixed) if i["severity"] == "error"]
    if again:
        codes = ", ".join(i["code"] for i in again[:6])
        return None, f"增强 QA 复核未过：{codes}（原草稿不静默采用）"
    return fixed, None


def enhance_or_raise(*, prompt: str, task_type: str = "h3_segment", image_paths=None,
                     provider: dict | None = None, language: str = "English") -> str:
    """严格版：失败抛 CONFIG（调用方=生成台明确报错，不静默用原文）。"""
    text, err = enhance_prompt_sync(prompt=prompt, task_type=task_type,
                                    image_paths=image_paths, provider=provider,
                                    language=language)
    if err:
        raise wb_errors.WorkbenchError("CONFIG", f"提示词增强失败：{err}")
    return text
