# -*- coding: utf-8 -*-
"""自包含发布包打包（2026-11-30 用户定案：完整自包含，用户侧零安装零下载）。

产物 = 可直接双击运行的完整目录（可选 zip）：
  代码（git archive，天然排除 .venv/projects/models/logs/密钥）
  + services/runtime 内嵌 Python（带全部依赖：fastapi/torch cu130/vendor 内核）
  + site/dist 最新前端构建
用户侧唯一准备 = 模型文件（体积+授权原因不打包）：
  设置页「额外模型目录」指向已有 ComfyUI 的 models，或复制到包内 models/。

用法：
  python scripts/package_release.py --dry-run        # 只算清单不动手
  python scripts/package_release.py                  # 产出 dist_release/ComfyExe-workbench/
  python scripts/package_release.py --zip            # 额外压成 zip（5GB+ 建议网盘分发用文件夹）

国内/海外区分：不需要——自包含包用户侧无任何下载步骤；
将来若做可选模型下载器，再按网络环境选 hf-mirror（Y2）。
"""

import argparse
import json
import shutil
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "dist_release"
PKG = OUT / "ComfyExe-workbench"
RUNTIME = ROOT / "services" / "runtime"
DIST = ROOT / "site" / "dist"

README = """\
ComfyExe 小说转短剧工作台 · 自包含发布包
=============================================

本包完整自包含：内嵌 Python 运行时（含全部依赖与 ComfyUI 内核）、
前后端与启动器全部就位——解压即用，无安装脚本、无任何联网下载步骤。

启动
  双击「打开工作台.bat」→ 自动拉起后端并打开浏览器 http://localhost:9100
  停止：双击「退出工作台.bat」

模型（唯一需要准备的东西，体积/授权原因不随包分发）
  方式一：设置页 → 模型设置 → 「额外模型目录」填已有 ComfyUI 的 models 目录
          （与主仓合并检索，无需复制文件）
  方式二：把模型文件复制到包内 models/ 对应子目录
          （diffusion_models / text_encoders / vae / lora ...）

LLM
  外部 AI 模式（引导页下载资料包发给 AI）无需配置；
  本机流水线模式在 设置页 → LLM 服务商 填档案（如 llama-server / Ollama / 云端 key）。

注意
  请勿把本包放进含中文空格的深层路径下也可运行；首次启动冷加载模型较慢属正常。
"""


def sh(*args, **kw):
    return subprocess.run(args, capture_output=True, text=True, **kw)


def dry() -> int:
    tracked = int(sh("git", "ls-files").stdout.count("\n") or 0)
    print(f"[dry-run] 代码：git archive（{tracked} 个跟踪文件，天然排除 .venv/projects/models/logs/密钥）")
    if RUNTIME.is_dir():
        print(f"[dry-run] 内嵌运行时：{RUNTIME}（约 {sum(f.stat().st_size for f in RUNTIME.rglob('*') if f.is_file())/2**30:.1f} GB）")
    else:
        print("[dry-run] ⚠ services/runtime 不存在——包将不带运行时，用户侧需自备 Python")
    print(f"[dry-run] 前端：{DIST}（{'最新本地构建' if DIST.is_dir() else '⚠ 缺失'}）")
    print(f"[dry-run] 输出：{PKG}/（+ 可选 --zip）")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--zip", action="store_true", help="额外产出 zip（默认只出文件夹，5GB+ 推荐）")
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args()
    if a.dry_run:
        return dry()

    t0 = time.time()
    # 0) 前端最新构建（就近完成，保证包内 dist 不落后）
    if not (DIST / "index.html").is_file():
        print("⚠ site/dist 缺 index.html——先跑 site 内 npm run build")
        return 1

    # 1) 代码 = git archive（只取跟踪文件，秘密/本地产物天然不在内）
    if PKG.exists():
        shutil.rmtree(PKG)
    PKG.mkdir(parents=True)
    r = sh("git", "archive", "HEAD", "--format=tar", f"--output={OUT/'code.tar'}")
    if r.returncode:
        print("git archive 失败：", r.stderr)
        return 1
    import tarfile
    with tarfile.open(OUT / "code.tar") as tf:
        tf.extractall(PKG)
    (OUT / "code.tar").unlink()

    # 2) 内嵌运行时（整个目录复制；skip 已存在的同路径以提速重打包）
    if RUNTIME.is_dir():
        dst_rt = PKG / "services" / "runtime"
        print(f"复制内嵌运行时 {RUNTIME} → {dst_rt}（约 5GB，耐心等）...")
        shutil.copytree(RUNTIME, dst_rt, dirs_exist_ok=True)
    else:
        print("⚠ 无 services/runtime——包内不含运行时")

    # 3) 前端最新构建覆盖 git 版本
    shutil.copytree(DIST, PKG / "site" / "dist", dirs_exist_ok=True)

    # 4) 首次运行说明 + 版本信息
    (PKG / "首次运行-必读.txt").write_text(README, encoding="utf-8")
    (PKG / "release-info.json").write_text(json.dumps(
        {"built_at": time.strftime("%Y-%m-%d %H:%M:%S"),
         "commit": sh("git", "rev-parse", "--short", "HEAD").stdout.strip()},
        ensure_ascii=False, indent=1), encoding="utf-8")

    # 5) 可选 zip
    if a.zip:
        zpath = OUT / "ComfyExe-workbench-selfcontained.zip"
        print(f"压 zip → {zpath}（STORED 模式，二进制为主压缩率低）...")
        import zipfile
        with zipfile.ZipFile(zpath, "w", zipfile.ZIP_STORED) as zf:
            for f in PKG.rglob("*"):
                if f.is_file():
                    zf.write(f, f.relative_to(PKG.parent))

    total = sum(f.stat().st_size for f in PKG.rglob("*") if f.is_file())
    print(f"完成：{PKG}/（{total/2**30:.1f} GB，用时 {time.time()-t0:.0f}s）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
