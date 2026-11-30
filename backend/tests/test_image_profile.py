# -*- coding: utf-8 -*-
"""目标模型档案（h3_shared/profile.py）+ image 服务档案编译接线测试。

不启动任何模型/服务：profile 纯函数单测 + EngineState（simulate 模式）
_parse_request 编译 + simulate execute 端到端（零 GPU）。
"""

import json
import sys
from pathlib import Path

import pytest

WORKBENCH = Path(__file__).resolve().parents[2]
SERVICES = WORKBENCH / "services"
for p in (str(SERVICES / "h3-image-service"), str(SERVICES)):
    if p not in sys.path:
        sys.path.insert(0, p)

from h3_shared.profile import (GenericProfile, H3ImageProfile,          # noqa: E402
                               get_profile, size_from_ratio)


# ---------------------------------------------------------------- 尺寸解析

def test_size_from_ratio_official_table():
    """ratio → 官方比例表缩放：32 对齐、比例保持、面积落在目标 MP 附近。"""
    w, h = size_from_ratio("9:16", 1)
    assert w % 32 == 0 and h % 32 == 0
    assert abs(w / h - 9 / 16) < 0.03                    # 比例保持
    assert 0.8e6 < w * h < 1.3e6                         # 面积 ≈1MP
    w16, h16 = size_from_ratio("16:9", 1)
    assert abs(w16 / h16 - 16 / 9) < 0.03 and w16 > h16


def test_size_from_ratio_unknown_ratio_derived():
    """表外比例（如 2.35:1）按原生数学派生，同样 32 对齐。"""
    w, h = size_from_ratio("2.35:1", 1)
    assert w % 32 == 0 and h % 32 == 0 and abs(w / h - 2.35) < 0.05


# ---------------------------------------------------------------- H3 档案编译

def test_h3_declaration_order_is_picture_order():
    """参考声明块：Picture 1..n 按注入顺序编号（场景在前人物在后由调用方保证）。"""
    c = H3ImageProfile().compile(
        prompt="女孩走进房间", ratio="9:16",
        refs=[{"kind": "scene", "name": "SC01"},
              {"kind": "character", "name": "王小明"}])
    assert c["syntax"] == "declared"
    assert "<Picture 1> = Scene design sheet: SC01" in c["prompt"]
    assert "<Picture 2> = Character design sheet: 王小明" in c["prompt"]
    assert c["prompt"].index("<Picture 1>") < c["prompt"].index("<Picture 2>")
    assert c["size_source"].startswith("ratio:9:16")


def test_h3_verbatim_prompt_untouched():
    """prompt 已含 <Picture（上游 h3_prompt 已编译）→ 档案原样保留，不追加声明。"""
    raw = "Edit <Picture 1>: 女孩转身"
    c = H3ImageProfile().compile(prompt=raw, refs=[{"kind": "character", "name": "x"}])
    assert c["prompt"] == raw and c["syntax"] == "verbatim"


def test_h3_no_refs_plain():
    c = H3ImageProfile().compile(prompt="纯净风景", ratio="16:9", refs=[])
    assert c["syntax"] == "plain" and c["refs_used"] == 0


def test_h3_size_hint_fallback():
    """无 ratio 时遗留 width/height 作 size_hint（32 对齐修正）。"""
    c = H3ImageProfile().compile(prompt="x", width=1000, height=2000)
    assert (c["width"], c["height"]) == (992, 2016)      # snap32
    assert c["size_source"] == "size_hint"


# ---------------------------------------------------------------- generic 档案

def test_generic_passthrough_and_snap16():
    g = GenericProfile()
    c = g.compile(prompt="x", width=1024, height=1536)
    assert (c["width"], c["height"]) == (1024, 1536)     # hint 透传
    c2 = g.compile(prompt="x", ratio="2:3")
    assert abs(c2["width"] / c2["height"] - 2 / 3) < 0.05


def test_get_profile_dispatch():
    assert isinstance(get_profile("h3_image"), H3ImageProfile)
    assert isinstance(get_profile("minimax_h3"), H3ImageProfile)   # 别名
    assert get_profile(None).name == "h3_image"                    # image 服务缺省
    assert isinstance(get_profile("generic"), GenericProfile)
    with pytest.raises(ValueError):
        get_profile("不存在档案")


# ---------------------------------------------------------------- 服务接线（simulate 端到端）

SVC = SERVICES / "h3-image-service"


def _state():
    from engine.main import EngineState
    return EngineState(mode="simulate", vendor_root=SVC, service="image",
                       models_root=None, service_root=SVC)


def _tmp_png(tmp_path: Path, name: str) -> str:
    p = tmp_path / name
    p.write_bytes(b"png")
    return str(p.resolve())


def test_engine_parse_request_compiles(tmp_path):
    """EngineState._parse_request：refs 校验（缺失跳过）+ 档案编译 + 遥测。"""
    st = _state()
    good = _tmp_png(tmp_path, "a.png")
    kw = st._parse_request({"prompt": "女孩走进房间", "ratio": "9:16", "seed": 7,
                            "refs": [{"kind": "scene", "name": "SC01", "file": good},
                                     {"kind": "character", "name": "路人", "file": "X:\\不存在.png"}]})
    assert len(kw["refs"]) == 1                          # 缺失 ref 跳过
    assert "<Picture 1> = Scene design sheet: SC01" in kw["prompt"]
    assert kw["width"] % 32 == 0 and kw["height"] % 32 == 0
    assert st._last_compiled["profile"] == "h3_image"
    assert st._last_compiled["skipped_refs"] == 1
    assert st._last_compiled["size_source"].startswith("ratio:9:16")


def test_engine_execute_simulate_with_refs(tmp_path):
    """simulate 端到端：refs 编译 → provider → artifact（含 compiled 遥测），零 GPU。

    注意 EngineKernel.execute 直接返回 artifact 字典（HTTP {status, artifact} 包装
    在 build_handler——进程内直调拿到的就是 artifact 本体）。"""
    st = _state()
    good = _tmp_png(tmp_path, "b.png")
    art = st.execute({"prompt": "测试", "ratio": "2:3", "seed": 1,
                      "refs": [{"kind": "character", "name": "王小明", "file": good}]})
    assert art["simulated"] is True
    assert art["refs"] == 1
    assert art["compiled"]["profile"] == "h3_image"
    assert art["compiled"]["syntax"] == "declared"


def test_engine_plan_profile_declaration():
    """plan JSON 顶层 profile 键 = 档案唯一权威源（graph_plan=h3_image / moss=generic）。"""
    for plan_file, expected in (("graph_plan.json", "h3_image"),
                                ("graph_plan_moss.json", "generic")):
        data = json.loads((SVC / "engine" / plan_file).read_text(encoding="utf-8"))
        assert data.get("profile") == expected
        assert get_profile(data.get("profile")).name == expected
