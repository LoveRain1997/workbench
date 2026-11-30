#!/usr/bin/env python3
"""vendor-bridge 清单生成/更新工具（2026-11-30 CF 升级流程的一部分）。

背景：headless wf_runtime 必须逐段复刻官方 main.py 的初始化接线（DynamicVRAM 等），
vendor 文件升级后若 bootstrap 不同步，会静默退化到 legacy 分页（实测 185s vs 34s）。
本脚本把「当前 vendor 的关键文件指纹」固化成 manifest，配套
backend/tests/test_vendor_bridge.py 在 CI/本地测试中卡点：vendor 一变，测试立刻红，
提示执行 WORKFLOW-ADAPT-PLAYBOOK §8.5 的同步流程。

用法：
  python scripts/vendor-bridge-manifest.py            # 校验模式（退出码非 0 = 需同步）
  python scripts/vendor-bridge-manifest.py --refresh  # 完成同步后刷新清单
"""
import hashlib
import json
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent

# 每服务需固化的「初始化相关」vendor 文件（相对 vendor 根；不存在则跳过）。
PIN_FILES = [
    "comfyui_version.py",        # 内核版本号（CF 升级必变）
    "main.py",                   # 官方初始化接线的唯一权威源（视频 vendor 未同步此文件）
    "comfy/cli_args.py",         # disable_async_offload / lowvram 等启动参数定义
    "comfy/model_patcher.py",    # ModelPatcherDynamic / aimdo lib 导入绑定
    "comfy/memory_management.py",  # aimdo_enabled / 动态换装实现
]


def _sha256(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def manifest_for(svc: str) -> dict:
    root = REPO / "services" / svc / "vendor"
    files = {}
    for rel in PIN_FILES:
        p = root / rel
        if p.is_file():
            files[rel] = _sha256(p)
    ver = ""
    vp = root / "comfyui_version.py"
    if vp.is_file():
        for line in vp.read_text(encoding="utf-8").splitlines():
            if line.startswith("__version__"):
                ver = line.split("=", 1)[1].strip().strip('"\'')
                break
    return {"service": svc, "version": ver, "files": files}


def main() -> int:
    refresh = "--refresh" in sys.argv
    out = {}
    for svc in ("h3-image-service", "h3-video-service"):
        m = manifest_for(svc)
        mp = REPO / "services" / svc / "engine" / "vendor-bridge.json"
        if refresh:
            mp.write_text(json.dumps(m, ensure_ascii=False, indent=1) + "\n",
                          encoding="utf-8")
            print(f"[refresh] {svc}: v{m['version']}，固化 {len(m['files'])} 个文件指纹")
        else:
            if not mp.is_file():
                print(f"[MISS] {svc}: 无 manifest（先 python scripts/vendor-bridge-manifest.py --refresh）")
                out[svc] = False
                continue
            old = json.loads(mp.read_text(encoding="utf-8"))
            drift = [f for f in old.get("files", {}) if old["files"][f] != m["files"].get(f)]
            new = [f for f in m["files"] if f not in old.get("files", {})]
            gone = [f for f in old.get("files", {}) if f not in m["files"]]
            if drift or new or gone or old.get("version") != m["version"]:
                print(f"[DRIFT] {svc}: vendor v{old.get('version')} → v{m['version']}；"
                      f"变更={drift + new} 消失={gone}\n"
                      f"        → 按 docs/WORKFLOW-ADAPT-PLAYBOOK.md §8.5 执行同步流程，"
                      f"完成后 python scripts/vendor-bridge-manifest.py --refresh")
                out[svc] = False
            else:
                print(f"[OK] {svc}: v{m['version']} 与 bootstrap 同步")
                out[svc] = True
    return 0 if all(out.values()) else 1


if __name__ == "__main__":
    sys.exit(main())
