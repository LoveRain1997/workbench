# -*- coding: utf-8 -*-
"""H3 双服务剥离 · P2b：Vendor Node 层扩容（工作流执行器支撑）。

P0 闭包只覆盖 ``comfy/``（模型执行核心）。要直接执行**冻结工作流图**
（参考 comfy-workflow-exe skill 的 pyrunner 方法），vendor 还需要官方
节点注册层——s3_new_program.py 实测清单（"缺一即 import 崩"）：

- 目录：comfy_extras / comfy_api / comfy_execution / comfy_config / app / utils
- 根文件：folder_paths.py nodes.py latent_preview.py node_helpers.py
         protocol.py execution.py comfyui_version.py

本工具把上述内容**合并**进 ``services/<svc>/vendor/``（不清空、不重命名，
禁止事项 1），并把新文件 hash 增量并入 ``vendor-manifest.json``
（vendor_mode → ``dependency_closure+node_layer``）。

用法：
    python tools/vendor_node_layer.py --service image \
        --source "E:/comfycache/ComfyUI/ComfyUI" --services-root services

流水线顺序：vendor_copy.py（P2a 闭包）→ 本工具（P2b node 层）。
"""

from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import sys
from datetime import datetime, timezone
from pathlib import Path

# s3_new_program.py 实测顺序——缺一即 import 崩（节点注册层的最小支撑）
NODE_DIRS = ("comfy_extras", "comfy_api", "comfy_execution", "comfy_config",
             "app", "utils")
NODE_ROOT_FILES = ("folder_paths.py", "nodes.py", "latent_preview.py",
                   "node_helpers.py", "protocol.py", "execution.py",
                   "comfyui_version.py")


def sha256_of(path: Path) -> str:
    return "sha256:" + hashlib.sha256(path.read_bytes()).hexdigest()


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--service", required=True, choices=("image", "video"))
    ap.add_argument("--source", required=True, help="完整 ComfyUI 安装根（含 comfy/）")
    ap.add_argument("--services-root", default="services")
    args = ap.parse_args()

    source = Path(args.source)
    dest_root = Path(args.services_root) / f"h3-{args.service}-service"
    vendor = dest_root / "vendor"
    if not (vendor / "comfy").is_dir():
        print(f"✗ vendor 闭包不存在：{vendor}（先跑 tools/vendor_copy.py）")
        return 1

    copied, missing = 0, []
    # ---- 目录级 copytree（ignore __pycache__，与 s3 一致）----
    for pkg in NODE_DIRS:
        src = source / pkg
        if not src.is_dir():
            missing.append(f"<dir> {pkg}")
            continue
        shutil.copytree(src, vendor / pkg, dirs_exist_ok=True,
                        ignore=shutil.ignore_patterns("__pycache__"))
        copied += sum(1 for _ in (vendor / pkg).rglob("*.py"))
    # ---- 根文件 ----
    for name in NODE_ROOT_FILES:
        src = source / name
        if not src.is_file():
            missing.append(f"<file> {name}")
            continue
        shutil.copy2(src, vendor / name)
        copied += 1
    if missing:
        print(f"✗ 源里缺 node 层条目（如实上报，不阻断）：{missing}")

    # ---- manifest 增量更新：新文件并入 hash 清单 ----
    manifest_path = dest_root / "vendor-manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    hashes = manifest["file_hash_manifest"]
    added = 0
    for pkg in NODE_DIRS:
        pkg_dir = vendor / pkg
        if not pkg_dir.is_dir():
            continue
        for f in pkg_dir.rglob("*"):
            if f.is_file() and "__pycache__" not in f.parts:
                rel = f.relative_to(vendor).as_posix()
                h = sha256_of(f)
                if hashes.get(rel) != h:
                    hashes[rel] = h
                    added += 1
    for name in NODE_ROOT_FILES:
        f = vendor / name
        if f.is_file():
            rel = name
            h = sha256_of(f)
            if hashes.get(rel) != h:
                hashes[rel] = h
                added += 1

    manifest["vendor_mode"] = "dependency_closure+node_layer"
    manifest["node_layer"] = {
        "dirs": list(NODE_DIRS),
        "root_files": list(NODE_ROOT_FILES),
        "purpose": "冻结工作流图执行（pyrunner 方法，comfy-workflow-exe 参照）；"
                   "节点注册层仅支撑本服务唯一的冻结 plan，不构成通用执行框架",
        "added_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
    }
    manifest["stats"]["node_layer_files"] = added
    manifest["generated_at"] = datetime.now(timezone.utc).strftime(
        "%Y-%m-%dT%H:%M:%SZ")
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=1),
                             encoding="utf-8")

    print(f"[{args.service}] node 层合并完成：{copied} 文件复制，manifest 增量 "
          f"{added} 条 → {manifest_path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
