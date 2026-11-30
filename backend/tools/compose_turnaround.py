#!/usr/bin/env python3
"""Compose three separately generated orthographic views into a fixed 16:9 turnaround board.

Requires Pillow:
    python compose_turnaround.py --front front.png --left-profile left.png --back back.png --out turnaround.png

Inputs should be single-character, full-body images on a plain white or transparent background.
This script does not generate or correct views; it only normalizes their placement and adds labels.
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

try:
    from PIL import Image, ImageChops, ImageDraw, ImageFont
except ImportError as exc:  # pragma: no cover - depends on runtime environment
    raise SystemExit(
        "Pillow is required for deterministic sheet composition. "
        "Install it in the tool environment or compose the three PNGs manually."
    ) from exc


LABELS = ("FRONT", "LEFT PROFILE", "BACK")


def subject_bbox(image: Image.Image, threshold: int = 18):
    """Find a rough foreground box on white/transparent backgrounds."""
    rgba = image.convert("RGBA")
    alpha = rgba.getchannel("A")
    if alpha.getextrema() != (255, 255):
        mask = alpha.point(lambda v: 255 if v > 8 else 0)
    else:
        rgb = rgba.convert("RGB")
        white = Image.new("RGB", rgb.size, (255, 255, 255))
        diff = ImageChops.difference(rgb, white).convert("L")
        mask = diff.point(lambda v: 255 if v > threshold else 0)
    return mask.getbbox()


def load_subject(path: Path, threshold: int):
    if not path.is_file():
        raise FileNotFoundError(f"Input view does not exist: {path}")
    image = Image.open(path).convert("RGBA")
    bbox = subject_bbox(image, threshold)
    if bbox is None:
        raise ValueError(f"No visible subject detected in {path}; check the white background/threshold.")
    left, top, right, bottom = bbox
    pad_x = max(8, int((right - left) * 0.045))
    pad_y = max(8, int((bottom - top) * 0.025))
    left = max(0, left - pad_x)
    top = max(0, top - pad_y)
    right = min(image.width, right + pad_x)
    bottom = min(image.height, bottom + pad_y)
    return image.crop((left, top, right, bottom))


def load_font(size: int):
    candidates = [
        "C:/Windows/Fonts/arial.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
        "/System/Library/Fonts/Supplemental/Arial.ttf",
    ]
    for candidate in candidates:
        try:
            return ImageFont.truetype(candidate, size=size)
        except OSError:
            pass
    return ImageFont.load_default()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--front", required=True, type=Path)
    parser.add_argument("--left-profile", required=True, type=Path)
    parser.add_argument("--back", required=True, type=Path)
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument("--width", type=int, default=2400)
    parser.add_argument("--height", type=int, default=1350)
    parser.add_argument("--threshold", type=int, default=18,
                        help="Foreground threshold against white; increase for near-white backgrounds.")
    parser.add_argument("--target-height-ratio", type=float, default=0.80,
                        help="Target figure height as a fraction of the body area.")
    args = parser.parse_args()

    if args.width < 900 or args.height < 500:
        parser.error("Output dimensions are too small for a readable three-view board.")
    if not 0.55 <= args.target_height_ratio <= 0.9:
        parser.error("--target-height-ratio must be between 0.55 and 0.90.")

    inputs = [args.front, args.left_profile, args.back]
    subjects = [load_subject(p, args.threshold) for p in inputs]

    W, H = args.width, args.height
    margin_x = int(W * 0.035)
    header_h = int(H * 0.105)
    baseline_y = int(H * 0.91)
    col_gap = int(W * 0.012)
    usable_w = W - 2 * margin_x - 2 * col_gap
    col_w = usable_w / 3
    body_top = header_h + int(H * 0.035)
    body_h = baseline_y - body_top
    target_h = int(body_h * args.target_height_ratio)
    max_w = int(col_w * 0.84)

    canvas = Image.new("RGB", (W, H), (255, 255, 255))
    draw = ImageDraw.Draw(canvas)
    title_font = load_font(max(28, int(H * 0.034)))
    line_color = (205, 207, 211)
    ink = (42, 45, 52)

    for index, (subject, label) in enumerate(zip(subjects, LABELS)):
        x0 = int(margin_x + index * (col_w + col_gap))
        x1 = int(x0 + col_w)
        ratio = min(target_h / subject.height, max_w / subject.width)
        new_size = (max(1, int(subject.width * ratio)), max(1, int(subject.height * ratio)))
        subject = subject.resize(new_size, Image.Resampling.LANCZOS)

        x = int(x0 + (col_w - subject.width) / 2)
        y = baseline_y - subject.height
        # Flatten transparent inputs onto white; white-background inputs remain clean.
        layer = Image.new("RGBA", subject.size, (255, 255, 255, 255))
        layer.alpha_composite(subject)
        canvas.paste(layer.convert("RGB"), (x, y))

        label_box = draw.textbbox((0, 0), label, font=title_font)
        label_x = int(x0 + (col_w - (label_box[2] - label_box[0])) / 2)
        label_y = int((header_h - (label_box[3] - label_box[1])) / 2)
        draw.text((label_x, label_y), label, fill=ink, font=title_font)

        if index < 2:
            divider_x = int(x1 + col_gap / 2)
            draw.line((divider_x, int(header_h * 0.7), divider_x, baseline_y), fill=line_color, width=max(2, W // 1200))

    # One shared ground line makes scale and foot placement easy to inspect.
    draw.line((margin_x, baseline_y, W - margin_x, baseline_y), fill=(225, 226, 229), width=max(2, W // 1200))

    args.out.parent.mkdir(parents=True, exist_ok=True)
    canvas.save(args.out, format="PNG", optimize=True)
    print(f"[TURNAROUND] wrote {args.out} ({W}x{H})")
    print("[TURNAROUND] visual review still required: verify true profile, identical costume and matching identity.")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (FileNotFoundError, ValueError, OSError) as exc:
        print(f"[TURNAROUND] ERROR: {exc}", file=sys.stderr)
        raise SystemExit(1)
