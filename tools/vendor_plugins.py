# -*- coding: utf-8 -*-
"""H3 双服务剥离 · P3：Custom Nodes 插件快照（pyrunner deps_manifest 方法）。

冻结工作流图若引用本地 custom_nodes（如 H3 视频链的 kjnodes / VHS），vendor
的官方节点层不够——按 pyrunner 的 deps_manifest 机制，把**用到的**插件包
整目录拷进 ``services/<svc>/vendor_plugins/``（引擎自举时逐包加载
NODE_CLASS_MAPPINGS），manifest 增量记录（hash 清单合并）。

只拷工作流实际引用的包——不做通用插件托管（禁止事项 4 的边界）。

用法：
    python tools/vendor_plugins.py --service video \
        --source "E:/comfycache/ComfyUI/ComfyUI" \
        --packs comfyui-kjnodes,comfyui-videohelpersuite --services-root services
"""

from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import sys
from datetime import datetime, timezone
from pathlib import Path


def sha256_of(path: Path) -> str:
    return "sha256:" + hashlib.sha256(path.read_bytes()).hexdigest()


SKIP_PARTS = {"__pycache__", ".git", ".github", ".venv"}


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--service", required=True, choices=("image", "video"))
    ap.add_argument("--source", required=True, help="ComfyUI 安装根（custom_nodes 父目录）")
    ap.add_argument("--packs", required=True, help="逗号分隔的插件包目录名")
    ap.add_argument("--services-root", default="services")
    args = ap.parse_args()

    source = Path(args.source) / "custom_nodes"
    dest_root = Path(args.services_root) / f"h3-{args.service}-service"
    plugins = dest_root / "vendor_plugins"
    plugins.mkdir(parents=True, exist_ok=True)

    packs = [p.strip() for p in args.packs.split(",") if p.strip()]
    manifest_path = dest_root / "vendor-manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    hashes = manifest["file_hash_manifest"]
    entries = [e for e in manifest.get("custom_nodes", []) if e["pack"] not in packs]

    total = 0
    for pack in packs:
        src = source / pack
        if not src.is_dir():
            print(f"✗ 源里没有插件包：{src}")
            return 1
        dst = plugins / pack
        if dst.exists():
            shutil.rmtree(dst)
        shutil.copytree(src, dst,
                        ignore=shutil.ignore_patterns(*SKIP_PARTS))
        n = 0
        for f in dst.rglob("*"):
            if f.is_file() and not any(part in SKIP_PARTS for part in f.parts):
                rel = f.relative_to(dest_root).as_posix()
                hashes[rel] = sha256_of(f)
                n += 1
        total += n
        entries.append({"pack": pack, "files": n,
                        "origin": str(src)})
        print(f"[{pack}] {n} 文件 → {dst}")

    manifest["custom_nodes"] = entries
    manifest["vendor_mode"] = manifest.get("vendor_mode", "") + "+plugins" \
        if "plugins" not in manifest.get("vendor_mode", "") else manifest["vendor_mode"]
    manifest["stats"]["plugin_files"] = total
    manifest["generated_at"] = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=1),
                             encoding="utf-8")
    print(f"[{args.service}] 插件快照完成：{len(entries)} 包 {total} 文件，"
          f"manifest 已更新")
    return 0


if __name__ == "__main__":
    sys.exit(main())
