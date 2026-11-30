# -*- coding: utf-8 -*-
"""图片目标模型档案（ImageModelProfile）· 2026-11-28 设计定稿。

契约层（imgqueue → /v1/execute）只发**中性请求**：中文指令 + 有序 refs + ratio + seed，
永远不含目标模型语法。``<Picture n>`` 编译、尺寸解析、参数白名单全部发生在
image 服务的适配层（本档案）——换模型 = 换 plan JSON + 换 profile，契约/UI 零改动。

内置档案：
- ``h3_image``     ：MiniMax-H3-Image（官方 Edit 语义：参考图按注入顺序即
                     ``<Picture 1..n>``；无 negative/steps/cfg；官方比例表按
                     megapixels 缩放）。plan JSON 顶层 ``"profile": "h3_image"`` 声明。
- ``generic_snap16``：通用家族兜底（MOSS 等）——透传 width/height（16 对齐），
                     不动 prompt、不过滤参数。plan 声明 ``"profile": "generic"``。

本模块零第三方依赖（服务进程与测试环境都可直接 import）。
"""

from __future__ import annotations

import math
import os

# MiniMax-H3-Image 官方比例表（HF 模型页「最佳 ~16MP」档）。
# 实际生成尺寸 = 表内尺寸按 megapixels 等比缩放后 32 对齐（官方 multiple）。
H3_SIZE_TABLE: dict[str, tuple[int, int]] = {
    "1:1": (4096, 4096),
    "4:3": (4736, 3552),
    "3:4": (3552, 4736),
    "3:2": (5024, 3360),
    "2:3": (3360, 5024),
    "16:9": (5472, 3072),
    "9:16": (3072, 5472),
    "21:9": (6272, 2688),
}

CANVAS_MULTIPLE = 32
DEFAULT_MEGAPIXELS = 1          # 官方调优区是 4MP（2048²）；默认 1MP 速度优先，yaml/env 可调
MAX_MEGAPIXELS = 16


def parse_ratio(ratio) -> tuple[float, float] | None:
    """``"9:16"`` → (9.0, 16.0)；非法/缺失返回 None。"""
    try:
        a, b = (float(x) for x in str(ratio).split(":"))
        if a <= 0 or b <= 0:
            return None
        return a, b
    except (ValueError, AttributeError):
        return None


def snap32(w: float, h: float) -> tuple[int, int]:
    return max(CANVAS_MULTIPLE, int(w / CANVAS_MULTIPLE + 0.5) * CANVAS_MULTIPLE), \
        max(CANVAS_MULTIPLE, int(h / CANVAS_MULTIPLE + 0.5) * CANVAS_MULTIPLE)


def size_from_ratio(ratio, megapixels: float = DEFAULT_MEGAPIXELS) -> tuple[int, int]:
    """ratio → (w, h)：官方比例表按目标 MP 缩放；表外比例按原生数学派生。

    32 网格上在目标尺寸 ±1 档候选里挑**比例误差最小**的组合（两维独立取整
    会放大比例失真——16:9 曾偏到 1.83）。"""
    mp = min(max(float(megapixels or DEFAULT_MEGAPIXELS), 0.05), MAX_MEGAPIXELS)
    target = mp * 1_000_000
    r = parse_ratio(ratio)
    if str(ratio) in H3_SIZE_TABLE:
        w0, h0 = H3_SIZE_TABLE[str(ratio)]
        scale = math.sqrt(target / (w0 * h0))
        w0, h0 = w0 * scale, h0 * scale
    elif r is not None:
        a, b = r
        w0 = math.sqrt(target * a / b)
        h0 = math.sqrt(target * b / a)
    else:
        w0 = h0 = math.sqrt(target)
    want = w0 / h0
    grid = CANVAS_MULTIPLE
    cands: list[tuple[int, int]] = []
    for dw in (-grid, 0, grid):
        for dh in (-grid, 0, grid):
            w, h = snap32(w0 + dw, h0 + dh)
            if w * h >= target * 0.55:               # 面积下探太多的一律不要
                cands.append((w, h))
    w, h = snap32(w0, h0)
    best = min(cands, key=lambda c: abs(c[0] / c[1] - want))
    return best


def _snap16_size(ratio, base: int = 512) -> tuple[int, int]:
    """旧 ``imgqueue._snap_size`` 数学（面积≈base²，16 对齐）——generic 档案兜底用。"""
    try:
        a, b = (float(x) for x in str(ratio).split(":"))
        if a <= 0 or b <= 0:
            raise ValueError
    except Exception:                                      # noqa: BLE001 —— 缺省 1:1
        a, b = 1.0, 1.0
    w = max(16, int(round(((base * base * a / b) ** 0.5) / 16)) * 16)
    h = max(16, int(round(((base * base * b / a) ** 0.5) / 16)) * 16)
    return w, h


# -------------------------------------------------------------------- 档案

class ImageModelProfile:
    """目标模型档案基类：把中性请求编译成目标模型输入。

    compile() 输入（中性契约字段）：
      prompt   中文生成指令（可能含上游已编译的 ``<Picture n>`` —— 档案必须原样保留）
      refs     有序参考声明 ``[{"kind": "scene|character|...", "name": str}]``（文件由
               服务层另行校验/注入；本层只做语法与声明编译）
      ratio    画幅比例（如 ``"9:16"``）；width/height 为遗留 size_hint（可选）
    输出：
      {"prompt", "width", "height", "size_source", "syntax", "dropped", "refs_used"}
    """

    name = "base"

    def compile(self, *, prompt: str, refs: list[dict] | None = None,
                ratio=None, width: int = 0, height: int = 0,
                megapixels: float = DEFAULT_MEGAPIXELS) -> dict:
        raise NotImplementedError

    # ---- 公共工具 ----
    @staticmethod
    def _hint_size(width: int, height: int) -> tuple[int, int] | None:
        """遗留 size_hint（两值都 >0 才有效）。"""
        try:
            w, h = int(width), int(height)
        except (TypeError, ValueError):
            return None
        if w > 0 and h > 0:
            return snap32(w, h)
        return None


class H3ImageProfile(ImageModelProfile):
    """MiniMax-H3-Image 官方语义档案。

    - 尺寸：ratio → 官方比例表 × megapixels（32 对齐）；无 ratio 用 size_hint；
      都没有 → 表 1:1 缩放。
    - 语法：prompt 已含 ``<Picture`` → 原样（上游 h3_prompt 已编译）；
      否则按 refs 注入顺序追加**参考声明块**（Picture 1..n = 场景在前人物在后，
      与视频管线 seg_ref_plan 注入顺序严格一致）。
    - 参数白名单：negative/steps/cfg 官方拒收 → 剔除并如实记录 dropped。
    """

    name = "h3_image"

    def compile(self, *, prompt: str, refs=None, ratio=None,
                width: int = 0, height: int = 0,
                megapixels: float = DEFAULT_MEGAPIXELS) -> dict:
        refs = refs or []
        # --- 尺寸 ---
        hint = self._hint_size(width, height)
        if ratio is not None and parse_ratio(ratio) is not None:
            w, h = size_from_ratio(ratio, megapixels)
            size_source = f"ratio:{ratio}@{megapixels}MP"
        elif hint:
            w, h = hint
            size_source = "size_hint"
        else:
            w, h = size_from_ratio("1:1", megapixels)
            size_source = f"default-1:1@{megapixels}MP"
        # --- 语法 ---
        prompt = str(prompt or "").strip()
        if "<Picture" in prompt:
            syntax = "verbatim"                      # 上游已编译（h3_prompt 精修产物）
        elif refs:
            prompt = prompt + "\n\n" + self._declaration(refs)
            syntax = "declared"
        else:
            syntax = "plain"
        return {"prompt": prompt, "width": w, "height": h,
                "size_source": size_source, "syntax": syntax,
                "dropped": [], "refs_used": len(refs),
                "refs_effect": "none" if syntax == "plain" else "declared"}

    @staticmethod
    def _declaration(refs: list[dict]) -> str:
        """参考声明块：Picture n 按注入顺序编号（官方语义：上传顺序即编号）。

        2026-11-29 P1：措辞改官方英文（提示词单语言规则——声明块随英文提示词
        下发，不再中文混排）。kind=style 的锚点图特殊措辞：只做画风/调色/质感
        迁移（visual-style reference，与视频管线 Subject 语义对齐），禁转内容构图。
        2026-11-29 P2：道具（prop）设定图接入声明。
        """
        label = {"scene": "Scene design sheet", "character": "Character design sheet",
                 "prop": "Prop design sheet", "style": "Global style anchor image"}
        lines = ["Reference images (Picture numbering matches the injection order):"]
        for i, r in enumerate(refs, 1):
            kind = str((r or {}).get("kind") or "").strip()
            name = str((r or {}).get("name") or "").strip() or "reference"
            lines.append(f"<Picture {i}> = {label.get(kind, 'Reference image')}: {name}")
        if any(str((r or {}).get("kind")) == "style" for r in refs):
            lines.append("The style anchor Picture transfers rendering medium, brushwork, "
                         "palette, lighting ratio and texture only — never its content, "
                         "composition, character identity, or text.")
        lines.append("The reference images above are the sole authority for appearance: "
                     "character faces, hairstyles and outfits, and scene layout and color "
                     "grading must stay consistent with the corresponding Picture. "
                     "Do not reinvent them.")
        return "\n".join(lines)


class GenericProfile(ImageModelProfile):
    """通用家族兜底（MOSS 等）：透传 size_hint / ratio snap16，不干预 prompt。

    2026-11-29 P3 诚实原则：generic 家族没有参考图注入通道——refs 只计数不生效，
    compile 结果如实标记 ``refs_effect="ignored"``（下游可据此向用户提示，
    不静默假装参考图已生效）。"""

    name = "generic"

    def compile(self, *, prompt: str, refs=None, ratio=None,
                width: int = 0, height: int = 0,
                megapixels: float = DEFAULT_MEGAPIXELS) -> dict:
        hint = self._hint_size(width, height)
        if hint:
            w, h = hint
            size_source = "size_hint"
        elif ratio is not None and parse_ratio(ratio) is not None:
            w, h = _snap16_size(ratio)
            size_source = f"ratio:{ratio}@snap16"
        else:
            w, h = _snap16_size("1:1")
            size_source = "default"
        return {"prompt": str(prompt or "").strip(), "width": w, "height": h,
                "size_source": size_source, "syntax": "plain",
                "dropped": [], "refs_used": len(refs or []),
                "refs_effect": "ignored" if refs else "none"}


_PROFILES: dict[str, ImageModelProfile] = {
    H3ImageProfile.name: H3ImageProfile(),
    GenericProfile.name: GenericProfile(),
}

H3_PROFILE_KEYS = ("h3_image", "h3", "minimax_h3")          # plan 声明别名 → h3 档案


def get_profile(name: str | None) -> ImageModelProfile:
    """plan JSON ``profile`` 键 → 档案；未知声明诚实报错（不静默替代）。"""
    key = str(name or "").strip()
    if not key:
        return _PROFILES[H3ImageProfile.name]                # image 服务缺省 = h3 家族
    key = key.lower()
    if key in H3_PROFILE_KEYS:
        return _PROFILES[H3ImageProfile.name]
    if key in _PROFILES:
        return _PROFILES[key]
    raise ValueError(f"未知图片模型档案：{name!r}（可选：{'/'.join(_PROFILES)}）")


def detect_vram_gb() -> float | None:
    """本机最大独显显存（GB）；无 NVIDIA 卡/检测失败返回 None。

    torch 优先（引擎运行时必有），nvidia-smi 兜底（backend venv 无 torch 也能测）。"""
    try:                                                     # noqa: SIM105
        import torch
        if torch.cuda.is_available():
            return max(torch.cuda.get_device_properties(i).total_memory / (1024 ** 3)
                       for i in range(torch.cuda.device_count()))
    except Exception:                                        # noqa: BLE001
        pass
    try:
        import subprocess
        out = subprocess.run(
            ["nvidia-smi", "--query-gpu=memory.total", "--format=csv,noheader,nounits"],
            capture_output=True, timeout=6)
        vals = [float(x) / 1024 for x in out.stdout.decode(errors="ignore").split() if x.strip().isdigit()]
        return max(vals) if vals else None
    except Exception:                                        # noqa: BLE001
        return None


def vram_default_megapixels() -> float:
    """按显存选默认 MP 档（2026-11-30 社区共识 + 批量出图场景权衡）。

    H3 Image 有效区间 4MP-20MP、低分辨率表现不佳；但批量链路（资产图/宫格）
    单张时长随像素线性涨，16MP 只适合单张精修：
      >=24GB → 8MP（进阶档） / >=16GB → 4MP（日常甜点） / >=12GB → 2MP / 其余 1MP
    显式配置（yaml megapixels / 请求级 megapixels / env）优先级更高。"""
    gb = detect_vram_gb()
    if gb is None:
        return DEFAULT_MEGAPIXELS
    if gb >= 23.5:
        return 8
    if gb >= 15.5:
        return 4
    if gb >= 11.5:
        return 2
    return 1


def default_megapixels() -> float:
    """服务进程 megapixels 档位：env 显式值 > 本机显存自动档 > 1MP 兜底。"""
    raw = os.environ.get("MEDIA_IMAGE_MEGAPIXELS")
    if raw:
        try:
            return float(raw)
        except ValueError:
            pass
    return vram_default_megapixels()
