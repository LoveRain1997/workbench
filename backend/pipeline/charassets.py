# -*- coding: utf-8 -*-
"""角色图片资产系统（Rev.3.2 · P1-A）：任务模板编译 / views[] 辅助视图 / 主图切换。

产品定稿（用户拍板）：
- image.file 仍是 H3 当前主参考图（Full-reference 契约不变）；三视图/头像/表情为辅助
  视图存 characters[].views[]，只有用户主动「设为主图」才更新 image.file。
- 任务模板（内置英文 Prompt，导演可改默认值）：正面全身 2:3 / 三视图横向 / 面部 3:4 /
  表情表；头身比预设（真人/写实动画/日漫 7-8/少年 6-7/Q 版 3-4）——画幅比例与
  人物头身比是两个独立控件。
"""

import json
import logging
import time
from pathlib import Path

from robust import errors as wb_errors

log = logging.getLogger("workbench.charassets")

SCHEMA_VERSION = 1

TEMPLATES = {
    "primary": {
        "label": "正面全身设定图",
        "ratio": "2:3",
        "prompt": (
            "One full-body character reference of {subject}, standing front-facing directly "
            "toward the camera, head-to-toe complete in frame: face clearly visible, costume "
            "details complete, both hands and shoes visible. Neutral relaxed A-pose with arms "
            "slightly apart so sleeves, waist, garment construction, hands, legs and shoes stay "
            "visible. Clean neutral studio background, soft even lighting, consistent exposure. "
            "Single character design reference - no props, no scenery, no text.{proportion}"),
    },
    "turnaround": {
        "label": "三视图设定图",
        "ratio": "16:9",
        "prompt": (
            "PROFESSIONAL CHARACTER TURNAROUND SHEET — SINGLE GENERATION. Generate one complete "
            "professional three-view character turnaround sheet in a single image-generation "
            "operation, using the supplied character reference image as the authoritative source "
            "for the character's identity and design. Subject: {subject}.\n\n"
            "1) VISUAL STYLE AND IDENTITY — high-end photorealistic live-action character design "
            "for a cinematic fantasy film production. Translate the reference character into a "
            "believable real human while preserving the recognizable original design: facial "
            "identity and proportions, hairstyle, hair color, eye color and signature visual "
            "characteristics; reconstruct the costume faithfully including silhouette, layered "
            "construction, fabric, embroidery, patterns, accessories, fasteners, ornaments and "
            "color distribution. Realistic human anatomy, natural skin texture, physically "
            "believable materials, realistic hair strands, detailed fabric construction, "
            "cinematic-quality studio rendering. Anime or illustrated source material defines "
            "identity and design information only; the final image uses a consistent "
            "photorealistic live-action visual language.\n\n"
            "2) CANVAS — exactly one finished turnaround sheet with three equal-sized vertical "
            "panels arranged horizontally on one continuous canvas, the exact same character in "
            "the exact same costume: LEFT PANEL FRONT VIEW — straight-on frontal orthographic "
            "view facing the camera, showing face, front hairstyle, shoulders, costume front "
            "construction, waist, sleeves, legs, footwear and all front-facing accessories; "
            "CENTER PANEL STRICT SIDE PROFILE — true 90-degree side-profile orthographic view "
            "facing screen-left (never a three-quarter view), head, neck, torso, pelvis, arms "
            "and legs all in the same side-facing orientation, showing the real facial profile, "
            "head silhouette, hairstyle depth, costume thickness and side silhouette; RIGHT "
            "PANEL BACK VIEW — direct rear orthographic view facing completely away, revealing "
            "rear hairstyle, hair ornaments, back of the costume, rear fastenings, waist "
            "construction, rear skirt or coat panels and footwear.\n\n"
            "3) IDENTICAL POSE — one consistent neutral character-design A-pose in all three "
            "panels: upright balanced stance, natural shoulder alignment, both arms slightly "
            "away from the torso, elbows naturally extended, hands relaxed with anatomically "
            "correct fingers, legs straight in a symmetrical stance, feet fully visible on the "
            "same ground baseline, head naturally aligned with the body. The three views are "
            "different camera orientations of the same unchanged character and pose. No handheld "
            "object, no weapon, no action pose — handheld props belong to separate prop or "
            "detail sheets, never the turnaround.\n\n"
            "4) STRICT ORTHOGRAPHIC ACCURACY — a professional character-modeling reference sheet, "
            "not a cinematic promotional illustration. Orthographic projection with consistent "
            "camera distance, scale, framing and vertical alignment: identical overall body "
            "height, head-to-body ratio, shoulder width, waist position, hip width, leg "
            "proportions, costume dimensions, hairstyle volume, accessory placement, lighting "
            "and color appearance across all three views. Each character shown completely from "
            "the highest point of the hair to the soles of the footwear with a small consistent "
            "margin; matching vertical positions and comparable image areas. The side view "
            "remains a genuine profile; the back view reveals the actual rear design.\n\n"
            "5) COSTUME AND MATERIAL CONSISTENCY — one physically coherent costume system: "
            "neckline and collar, shoulder and sleeve construction, chest ornaments, waistbands, "
            "belts and hanging accessories, skirt/coat/robe/trouser structure, side seams and "
            "layered fabric, back panels and fastening details, stockings, shoes, boots and leg "
            "accessories must stay physically consistent across all three views. Silk, cotton, "
            "leather, metal, embroidery and translucent fabrics remain distinguishable under "
            "the same neutral studio lighting.\n\n"
            "6) PRESENTATION — clean neutral light-gray studio background across the entire "
            "canvas, three equally sized vertical panels with subtle consistent separation, "
            "small clean technical labels below each figure: FRONT | SIDE | BACK. Clean "
            "professional production-design presentation, no decorative framing, no watermark.{proportion}"),
    },
    "face": {
        "label": "面部头像参考",
        "ratio": "3:4",
        "prompt": (
            "One close-up portrait reference of {subject}: head and shoulders, face clearly "
            "visible from the front with a slight three-quarter alternative expression. Focus "
            "on facial identity - eyes, brows, nose, mouth, skin texture, hairstyle and hair "
            "color, plus any distinctive identifying features. Neutral plain background, soft "
            "even lighting, sharp focus on the face. Single character portrait - no hands, no "
            "full body, no props, no text.{proportion}"),
    },
    "expression": {
        "label": "表情参考表",
        "ratio": "3:4",
        "prompt": (
            "One character expression reference sheet for {subject}: a grid of six head "
            "shots showing six distinct emotions - neutral, joyful, angry, sad, surprised, "
            "determined. The SAME individual in every panel with identical facial identity, "
            "hairstyle and clothing; only the expression changes between panels. Even grid "
            "spacing, identical head scale and alignment across panels, neutral plain "
            "background, soft even lighting. No full body, no props, no titles or text in "
            "the image.{proportion}"),
    },
}

PROPORTIONS = {
    "none": "",
    "realistic": " Natural realistic human body proportions.",
    "anime-standard": " Anime style with natural-to-slightly-elongated body proportions.",
    "anime-8head": " Anime adult character, about 7-8 heads tall.",
    "anime-teen": " Anime teen character, about 6-7 heads tall.",
    "chibi": " Chibi style, about 3-4 heads tall.",
}


def compile_template(template: str, *, subject: str, proportion: str = "none") -> tuple:
    """模板 + 头身比 → (prompt, ratio)。非法模板/头身比 CONFIG 拒绝。"""
    t = TEMPLATES.get(template)
    if t is None:
        raise wb_errors.WorkbenchError(
            "CONFIG", f"未知角色图模板 {template!r}（可选：{'/'.join(TEMPLATES)}）")
    prop = PROPORTIONS.get(proportion)
    if prop is None:
        raise wb_errors.WorkbenchError(
            "CONFIG", f"未知头身比预设 {proportion!r}（可选：{'/'.join(PROPORTIONS)}）")
    prompt = t["prompt"].format(subject=subject, proportion=prop)
    return prompt, t["ratio"]


def append_view(cast_path: Path, char_name: str, view: dict) -> dict:
    """characters[].views[] append（纯增量：image.file 主参考不动）。返回该角色完整卡。"""
    cast = json.loads(cast_path.read_text(encoding="utf-8"))
    for c in cast.get("characters", []):
        if c.get("name") == char_name:
            views = c.setdefault("views", [])
            view.setdefault("schema_version", SCHEMA_VERSION)
            view.setdefault("ts", time.strftime("%Y-%m-%d %H:%M:%S"))
            views.append(view)
            cast_path.write_text(json.dumps(cast, ensure_ascii=False, indent=1), encoding="utf-8")
            return c
    raise wb_errors.WorkbenchError("FILE", f"cast.json 里没有角色 {char_name!r}")


def load_views(cast_path: Path, char_name: str) -> list:
    cast = json.loads(cast_path.read_text(encoding="utf-8"))
    for c in cast.get("characters", []):
        if c.get("name") == char_name:
            return c.get("views") or []
    return []


def set_primary_from_view(cast_path: Path, char_name: str, view_file: str) -> dict:
    """用户主动「设为主图」：views 辅助视图 → image.file（H3 主参考唯一变更入口）。"""
    cast = json.loads(cast_path.read_text(encoding="utf-8"))
    for c in cast.get("characters", []):
        if c.get("name") == char_name:
            for v in c.get("views") or []:
                if v.get("file") == view_file:
                    c.setdefault("image", {})["file"] = view_file
                    cast_path.write_text(json.dumps(cast, ensure_ascii=False, indent=1),
                                         encoding="utf-8")
                    return c
            raise wb_errors.WorkbenchError("FILE", f"views 里没有 {view_file}")
    raise wb_errors.WorkbenchError("FILE", f"cast.json 里没有角色 {char_name!r}")
