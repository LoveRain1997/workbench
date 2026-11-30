"""vendor-bridge 漂移守卫（2026-11-30）：防止 CF 内核升级后 bootstrap 静默失步。

两层卡点：
1. manifest 指纹比对——vendor 关键文件（main.py/model_patcher/memory_management/
   cli_args/comfyui_version）任何变更 → 测试红，提示执行 §8.5 同步流程。
2. bootstrap 清单标记——两服务 wf_runtime 必须包含 7 步标准修复块的关键标记，
   防止手工改动丢失某一步（如挤兑保护条件化、aimdo lib reload）。
"""
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent.parent

# wf_runtime bootstrap 必备标记（§8.3 标准修复块的关键动作；丢任何一条即红）
BOOTSTRAP_MARKERS = [
    ("aimdo control.init（DynamicVRAM 总开关）", "control.init"),
    ("init_devices（设备级动态换装启用）", "init_devices"),
    ("ModelPatcherDynamic 替换（0.45+ 硬依赖）", "ModelPatcherDynamic"),
    ("aimdo_enabled 置位（mm 走动态分页）", "aimdo_enabled"),
    ("lib 导入时绑定 reload 修复（headless import 序列陷阱）", "reload("),
    ("VRAM 挤兑探针（<6GB 才 lowvram/禁异步——条件化，不许写死）", "disable_async_offload"),
    ("lowvram 官方降档路径", "lowvram"),
]


def test_vendor_bridge_manifest_in_sync():
    r = subprocess.run([sys.executable, str(REPO / "scripts" / "vendor-bridge-manifest.py")],
                       capture_output=True, text=True, cwd=REPO, timeout=60)
    assert r.returncode == 0, (
        "vendor 与 bootstrap 失步（CF 升级后未同步初始化接线）——\n"
        f"{r.stdout}\n按 docs/WORKFLOW-ADAPT-PLAYBOOK.md §8.5 执行同步流程")


def test_image_bootstrap_has_standard_block():
    src = (REPO / "services" / "h3-image-service" / "engine" / "wf_runtime.py").read_text(encoding="utf-8")
    for name, needle in BOOTSTRAP_MARKERS:
        assert needle in src, f"生图 wf_runtime 缺少标准修复块标记：{name}（{needle}）"


def test_video_bootstrap_has_standard_block():
    src = (REPO / "services" / "h3-video-service" / "engine" / "wf_runtime.py").read_text(encoding="utf-8")
    for name, needle in BOOTSTRAP_MARKERS:
        assert needle in src, f"视频 wf_runtime 缺少标准修复块标记：{name}（{needle}）"
