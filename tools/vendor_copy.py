# -*- coding: utf-8 -*-
"""H3 双服务剥离 · P2：Vendor Snapshot 复制器（实施文档 §2 / §14 P2）。

从闭包清单（P0 的 ``tools/vendor_closure/<service>-closure.json``）逐字复制
ComfyUI 模型执行代码到 ``services/<svc>/vendor/comfy/``，**保留原始包路径**
（禁止事项 1：绝不批量改名）；复制后逐文件 sha256 校验，并生成实施文档 §2.3
形状的 ``vendor-manifest.json``（含本机 GPL 决策记录）。

用法：
    python tools/vendor_copy.py --service image \
        --source "E:/comfycache/ComfyUI/ComfyUI" \
        --closure tools/vendor_closure/image-closure.json \
        --services-root services

只写 ``services/<svc>/vendor/``，不动源安装。
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import sys
from datetime import datetime, timezone
from pathlib import Path

UPSTREAM = "https://github.com/comfyanonymous/ComfyUI"
# 本机 GPL 决策（2026-11-27，项目所有者拍板）：内部私用，P2 vendor 放行；
# 闭源对外交付暂不允许——将来面向第三方交付前必须重做许可决策（§4）。
LICENSE_NOTE = (
    "GPL-3.0（ComfyUI 上游）。2026-11-27 决策：仅内部私用（组织内开发与运行，"
    "不对外分发）；vendor 保留上游版权与许可证，不得当作自有闭源代码；"
    "将来闭源对外交付前必须重做许可决策。")


def sha256_of(path: Path) -> str:
    return "sha256:" + hashlib.sha256(path.read_bytes()).hexdigest()


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--service", required=True, choices=("image", "video"))
    ap.add_argument("--source", required=True, help="完整 ComfyUI 安装根（含 comfy/）")
    ap.add_argument("--closure", required=True, help="P0 闭包清单 JSON")
    ap.add_argument("--services-root", default="services")
    args = ap.parse_args()

    source = Path(args.source)
    closure = json.loads(Path(args.closure).read_text(encoding="utf-8"))
    files = closure["closure"]
    # P0 的闭包 JSON 刻意不含 hash 清单（在配套的 <service>-vendor-manifest.json 里）
    manifest_path = Path(args.closure).with_name(f"{args.service}-vendor-manifest.json")
    p0_manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    expected = p0_manifest["file_hash_manifest"]
    if len(expected) != len(files):
        print(f"✗ P0 manifest 的 hash 数（{len(expected)}）≠ 闭包文件数（{len(files)}）——"
              "清单不同步，先重跑 vendor_closure_scan")
        return 1
    dest_root = Path(args.services_root) / f"h3-{args.service}-service"
    vendor = dest_root / "vendor"

    # ---- 逐字复制 + 目录结构（含命名空间包的空目录）----
    copied, missing = 0, []
    for rel in files:
        src = source / rel
        if not src.is_file():
            missing.append(rel)
            continue
        dst = vendor / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(src, dst)
        copied += 1
    if missing:
        print(f"✗ 源里缺 {len(missing)} 个闭包文件（vendor 不完整，拒绝生成 manifest）：")
        for m in missing[:10]:
            print("   ", m)
        return 1

    # 命名空间包目录：无 __init__.py，import 靠目录存在——补建空目录
    for pkg in closure.get("namespace_packages", []):
        (vendor / Path(*pkg.split("."))).mkdir(parents=True, exist_ok=True)

    # ---- 数据资产（P2 实测：tokenizer 目录只有 JSON 没有 .py，闭包扫描收不到，
    # 而 comfy/text_encoders/*.py 用 ``os.path.dirname(__file__)/qwen25_tokenizer``
    # 相对定位——缺了它 TE 加载直接挂）----
    # 规则（P2 实测教训：闭包目录 "." 会把 base 指到 ComfyUI **仓库根**，曾经的
    # 无差别递归把 .git/models(22GB checkpoint)/.venv(torch) 全拖进 vendor，
    # 撑爆磁盘——47GB 事故）：
    # - 根目录(".")：只收**非 .py 文件**，永不递归子目录；
    # - comfy 内闭包目录：非 .py 文件 + 无 .py 的数据子目录，但跳过链接/隐藏/
    #   已知框架与重目录（models/input/output/user/temp/custom_nodes/.venv/.git）；
    # - 全程跳过 junction/symlink（os.path.isjunction / islink）；
    # - 总量保险丝：数据资产 > 2GB 直接中止。
    closure_dirs = {str(Path(rel).parent) for rel in files}
    asset_files: dict[str, Path] = {}
    SKIP_DIRS = {"models", "input", "output", "user", "temp", "custom_nodes",
                 ".venv", "venv", ".git", "__pycache__", ".ci", ".github"}
    total_asset_bytes = 0

    def _is_link(p: Path) -> bool:
        return os.path.islink(p) or (hasattr(os.path, "isjunction") and os.path.isjunction(p))

    for d in sorted(closure_dirs):
        if d == ".":
            # 根目录：只收非 .py 的**文件**（node_helpers.py 的同层资产），
            # 绝不进子目录——models/.venv/.git 都在根上
            for child in source.iterdir():
                if child.is_file() and child.suffix != ".py" and not _is_link(child):
                    rel = child.relative_to(source).as_posix()
                    if rel not in expected:
                        asset_files[rel] = child
            continue
        base = source / d
        if not base.is_dir():
            continue
        for child in base.iterdir():
            if _is_link(child):
                continue
            if child.is_file() and child.suffix != ".py":
                rel = child.relative_to(source).as_posix()
                if rel not in expected:
                    asset_files[rel] = child
            elif child.is_dir() and child.name not in SKIP_DIRS \
                    and not child.name.startswith(".") \
                    and not any(child.glob("*.py")):
                # 无 .py 的数据子目录（tokenizer 等）：整个目录都是资产
                for f in child.rglob("*"):
                    if _is_link(f):
                        continue
                    if f.is_file():
                        rel = f.relative_to(source).as_posix()
                        if rel not in expected:
                            asset_files[rel] = f
    for rel, src in sorted(asset_files.items()):
        total_asset_bytes += src.stat().st_size
        if total_asset_bytes > 2 * 1024**3:
            print("✗ 数据资产超过 2GB 保险丝——扫描规则误收了大文件，中止"
                  f"（当前 {total_asset_bytes / 1024**3:.1f}GB，最近：{rel}）")
            return 1
        dst = vendor / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(src, dst)
        expected[rel] = sha256_of(src)
    copied += len(asset_files)

    # ---- 复制上游 LICENSE（GPL 义务：保留版权与许可文本，禁止事项 14）----
    upstream_license = source / "LICENSE"
    if upstream_license.is_file():
        shutil.copyfile(upstream_license, vendor / "LICENSE.comfyui")

    # ---- 逐文件校验：vendor 的 hash 必须 == P0 清单里源文件的 hash ----
    bad = [rel for rel, h in expected.items()
           if (vendor / rel).is_file() and sha256_of(vendor / rel) != h]
    if bad:
        print(f"✗ {len(bad)} 个文件复制后 hash 不符：{bad[:5]}")
        return 1

    # ---- manifest（实施文档 §2.3）----
    manifest = {
        "upstream": UPSTREAM,
        "source_revision": closure.get("source_revision") or "v0.46.3 (E:/comfycache local install)",
        "source_root": str(source),
        "vendor_mode": "dependency_closure",
        "entrypoints": closure["entrypoints"],
        "patches": [],
        "file_hash_manifest": expected,
        "external_deps": closure["external_deps"],
        "namespace_packages": closure.get("namespace_packages", []),
        "stats": {**closure["stats"], "copied_files": copied,
                  "asset_files": len(asset_files)},
        "license": {"upstream": "GPL-3.0", "decision": LICENSE_NOTE,
                    "license_file": "vendor/LICENSE.comfyui"},
        "generated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
    }
    (dest_root / "vendor-manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=1), encoding="utf-8")

    print(f"[{args.service}] vendor 复制完成：{copied} 文件，hash 校验通过，"
          f"manifest → {dest_root / 'vendor-manifest.json'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
