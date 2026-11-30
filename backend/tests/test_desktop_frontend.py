# -*- coding: utf-8 -*-
"""桌面壳前端渲染防回归：file:// 白屏根因 + 渲染验收 + vite 清理。

背景：Vite 默认 base:'/' 会生成 /assets/xxx 绝对路径，Electron 用 loadFile()
从 file:// 加载时被解析到盘符根 → JS/CSS 全 404 → 窗口弹出但一片空白，
用户看到的现象就是"启动没反应"。必须锁死相对路径 + 渲染检测 + 可见错误。
"""
import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SITE = ROOT / "site"
DESKTOP = ROOT / "desktop"


def test_vite_base_is_relative():
    cfg = (SITE / "vite.config.js").read_text(encoding="utf-8")
    assert re.search(r"base\s*:\s*['\"]\./['\"]", cfg), \
        "vite 必须设 base:'./'，否则 file:// 下 /assets/ 绝对路径 404 白屏"


def test_index_html_uses_relative_assets():
    html = (SITE / "index.html").read_text(encoding="utf-8")
    assert 'href="./favicon.svg"' in html
    assert 'src="./src/main.js"' in html
    assert "导演工作台" in html


def test_built_dist_if_present_has_no_absolute_assets():
    """构建产物存在时必须是相对路径（CI/本地构建后自动校验，不依赖产物入库）。"""
    idx = SITE / "dist" / "index.html"
    if not idx.is_file():
        return
    html = idx.read_text(encoding="utf-8")
    assert 'src="/assets/' not in html, "产物含绝对路径 /assets/，Electron file:// 会白屏"
    assert 'href="/assets/' not in html, "产物含绝对路径 /assets/，Electron file:// 会白屏"
    assert re.search(r'src="\./assets/', html), "产物应使用相对 ./assets/"


def test_main_js_verifies_frontend_render():
    js = (DESKTOP / "main.js").read_text(encoding="utf-8")
    for token in ("--verify", "checkRendered", "FRONTEND_OK", "did-fail-load",
                  "desktop-startup.log", "showErrorBox", "spawnSync"):
        assert token in js, f"main.js 缺少 {token}"
    # 白屏不能静默：#app 为空必须弹可见错误框
    assert "前端加载失败" in js


def test_user_cfg_does_not_pin_host_python():
    """首次生成的 desktop.json 只固定 projectsDir，不写死解释器路径。

    三种形态共用 %APPDATA%/WorkBenchDirector；若把本机 python 路径写死进去，
    自包含包会被串到本机解释器，"完全自包含"就静默退化。python 交给各形态
    内置 config.json（轻量版=本机 / 自包含包=%RESOURCES% 包内）。
    """
    js = (DESKTOP / "main.js").read_text(encoding="utf-8")
    assert 'JSON.stringify({ projectsDir }' in js, "首次生成不应写死 python"
    assert 'JSON.stringify({ projectsDir, python: pickPython() }' not in js
    # 自包含包内置配置必须指向包内解释器
    cfg = json.loads((DESKTOP.parent / "dist-runtime" / "resources" / "app" /
                      "config.json").read_text(encoding="utf-8")) \
        if (DESKTOP.parent / "dist-runtime" / "resources" / "app" /
            "config.json").is_file() else {}
    if cfg:
        assert str(cfg.get("python", "")).startswith("%RESOURCES%")


def test_selfcheck_detects_white_screen_risk(tmp_path):
    """自检能识别产物里的绝对路径白屏风险（真实调用 selfcheck）。"""
    import importlib.util
    spec = importlib.util.spec_from_file_location("br_front", ROOT / "build_runtime.py")
    br = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(br)

    res = tmp_path / "resources"
    site = res / "site-dist"
    site.mkdir(parents=True)
    idx = site / "index.html"
    p = {
        "exe": tmp_path / "app.exe", "app": res / "app", "backend": res / "backend",
        "site_dist": site, "runtime": res / "runtime" / "python",
        "engine": res / "engine_snapshot", "pylibs": res / "pylibs",
        "plugins": res / "plugins", "paths_yaml": res / "paths.yaml",
        "manifest": tmp_path / "MANIFEST.json",
    }

    def white_check(result):
        return next(c for c in result["checks"]
                    if c["item"].startswith("site-dist 资源为相对路径"))

    idx.write_text('<script src="/assets/index.js"></script>', encoding="utf-8")
    bad = br.selfcheck(p)
    assert white_check(bad)["ok"] is False
    assert any("白屏" in e for e in bad["errors"])

    idx.write_text('<script src="./assets/index.js"></script>', encoding="utf-8")
    good = br.selfcheck(p)
    assert white_check(good)["ok"] is True
