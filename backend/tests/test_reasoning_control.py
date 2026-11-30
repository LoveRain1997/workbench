# -*- coding: utf-8 -*-
"""推理控制（Rev.1.0）定向验收：模拟请求参数映射检查（不烧真实模型）。

覆盖 §14 验收 1/2/3/4/6/7（5 Anthropic 属第三批）：
1. Basalt off → 关闭参数正确发送
2. Basalt high/medium_high → SDK 主调用发送开启参数与映射档位
3. ProviderIn：保存/读取/部分更新不丢失推理配置（PATCH 省略语义）
4. 在线 Generic Adapter：不混用 Basalt 参数；厂商方言按声明
6. Repair：low 档 + 按被修复对象规模给预算
7. Checkpoint：推理策略变化 → 输入指纹变化
"""
import json
from pathlib import Path

import pytest

from llm.reasoning import (resolve_reasoning_policy, calculate_reasoning_budget,
                           DEFAULT_OPERATION_LEVELS)
from llm.reasoning_adapters import build_request

BASEALT = {"id": "p02-local_qwen", "preset": "local_qwen",
           "model": "Qwen3.8-Flash-Next", "base_url": "http://127.0.0.1:8080/v1"}
GLM = {"id": "glm", "format": "openai_compatible", "model": "glm-5.3-flash",
       "base_url": "https://open.bigmodel.cn/api/paas/v4",
       "reasoning": {"disable_param": "glm"}}


def test_a_basalt_off_sends_disable():
    """验收1：Basalt off——无任务声明时旧 disable_thinking 兼容生效（旧行为不变）。"""
    prov = {**BASEALT, "disable_thinking": True}
    pol = resolve_reasoning_policy(prov)              # 无 operation=任务意图未声明 → 旧行为
    assert pol.effective_level == "off" and pol.source == "legacy.disable_thinking"
    req = build_request(prov, pol)
    assert req.extra_params == {"chat_template_kwargs": {"enable_thinking": False}}
    # 冲突禁止：off 不得携带 reasoning_effort
    assert "reasoning_effort" not in json.dumps(req.extra_params)


def test_b_basalt_levels_mapped():
    """验收2：Basalt 任务档位映射——思维链不关（用户定调）。"""
    for op, want in (("storyboard_generation", "medium_high"),
                     ("storyboard_planning", "high"),
                     ("rule_planning", "medium"), ("repair", "low")):
        pol = resolve_reasoning_policy({**BASEALT, "disable_thinking": True},
                                       operation=op)
        # 任务声明（builtin 操作默认）压过旧 disable_thinking 布尔
        assert pol.requested_level == want, op
        assert pol.fallback_reason == "LEGACY_THINKING_CONFIG_OVERRIDDEN", op
        req = build_request(BASEALT, pol)
        ctk = req.extra_params["chat_template_kwargs"]
        assert ctk["enable_thinking"] is True, op
        assert ctk["reasoning_effort"] == {"medium_high": "xhigh", "high": "xhigh",
                                           "medium": "medium", "low": "low"}[want], op


def test_c_providerin_patch_keeps_reasoning(tmp_path, monkeypatch):
    """验收3：部分更新不丢推理配置（Rev.1.0 §11.2）。"""
    import config.settings as settings
    monkeypatch.setenv("WB_LLM_CONFIG", str(tmp_path / "llm.yaml"))
    import importlib
    importlib.reload(settings)
    saved = settings.upsert({"id": "p99-t", "name": "t", "base_url": "http://x",
                             "model": "m", "disable_thinking": True,
                             "reasoning": {"adapter": "basalt_qwen", "default_level": "off"}})
    assert saved["disable_thinking"] is True and saved["reasoning"]["adapter"] == "basalt_qwen"
    # 更新其他字段（不提交推理字段）→ 推理配置保留
    upd = settings.upsert({"id": "p99-t", "name": "t2", "base_url": "http://x2", "model": "m",
                           "max_tokens": 1234, "temperature": 0.5, "context": 4096})
    assert upd["disable_thinking"] is True, "未提交 disable_thinking 不得被重置"
    assert upd["reasoning"]["adapter"] == "basalt_qwen", "未提交 reasoning 不得被重置"
    assert upd["max_tokens"] == 1234


def test_d_generic_no_basalt_params():
    """验收4：在线 Generic Adapter 不混用 Basalt 参数；GLM 方言按声明。"""
    # GLM off → thinking.disabled（历史实证方言），绝不出现 chat_template_kwargs
    pol = resolve_reasoning_policy(GLM, operation="generate")
    req = build_request(GLM, pol)
    assert "chat_template_kwargs" not in json.dumps(req.extra_params)
    # 未声明方言的厂商 → 不发猜测参数
    pol2 = resolve_reasoning_policy({"id": "x", "model": "m"}, operation="generate")
    req2 = build_request({"id": "x", "model": "m"}, pol2)
    assert req2.extra_params == {}
    assert req2.diagnostics.get("code") == "REASONING_ADAPTER_UNKNOWN"


def test_e_budget_answer_first():
    """预算分离：正文空间优先，推理预算被裁剪并如实报告。"""
    b = calculate_reasoning_budget(context_window=131072, input_tokens=114000,
                                   provider_output_limit=24000,
                                   answer_min_tokens=12288, reasoning_target=40000)
    assert b["output_cap"] == 12976            # min(remaining 12976, 档案 24000)
    assert b["reasoning_budget_tokens"] == 12976 - 12288
    assert b["sufficient"] is True
    # 空间不足：output_cap 不足以保正文 → sufficient=False（适配层明确报告）
    b2 = calculate_reasoning_budget(context_window=8192, input_tokens=8000,
                                    answer_min_tokens=12288, reasoning_target=4000)
    assert b2["sufficient"] is False


def test_f_repair_budget_by_size():
    """验收6：shuohao 修复预算按被修复对象规模计算，不再固定 131072。"""
    import inspect
    from pipeline import shuohao
    src = inspect.getsource(shuohao)
    assert "max_tokens=131072" not in src
    assert 'operation="repair"' in src


def test_g_fingerprint_senses_reasoning_change():
    """验收7：推理策略变化 → 输入指纹变化（Checkpoint 复用判定依据）。"""
    from pipeline.submissions.runner import _submission_input_fp
    decl = {"id": "storyboard"}
    p1 = {"id": "p", "model": "m", "reasoning": {"adapter": "basalt_qwen"}}
    p2 = {"id": "p", "model": "m", "reasoning": {"adapter": "openai_generic"},
          "disable_thinking": True}
    fp1 = _submission_input_fp(decl, {}, {}, 1000, p1)
    fp2 = _submission_input_fp(decl, {}, {}, 1000, p2)
    assert fp1 != fp2, "adapter/legacy 开关变化必须使旧产物指纹失效"
    fp3 = _submission_input_fp(decl, {}, {}, 1000, p1)
    assert fp1 == fp3, "相同输入指纹必须稳定（断点复用不受影响）"


def test_h_operation_levels_table():
    """两条路线的全部任务类型都有档位声明（用户修正版映射表）。"""
    need = {"nce_understand", "nce_retrieval", "nce_context", "script_scenes",
            "rule_planning", "storyboard_planning", "storyboard_generation",
            "repair", "deterministic", "generate"}
    assert need <= set(DEFAULT_OPERATION_LEVELS)
    assert DEFAULT_OPERATION_LEVELS["nce_context"] == "off"
    assert DEFAULT_OPERATION_LEVELS["deterministic"] == "off"
