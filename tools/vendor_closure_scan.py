# -*- coding: utf-8 -*-
"""H3 双服务剥离 · P0：ComfyUI vendor 依赖闭包扫描器（实施文档 §1 八步法 / §2.3 manifest）。

从指定入口（H3 Image / Video 的模型文件）出发，递归扫描 ``comfy.*`` 静态 import，
产出**最小依赖文件清单**，并做**运行期动态依赖检查**（文档 §1 的关键警告：
import 闭包完整 ≠ 可运行——importlib 动态导入、folder_paths 路径查找、
全局配置读取必须单独列出人工复核）。

产出（--out 目录）：
- ``<service>-closure.json``   闭包文件清单 + 外部依赖 + 动态依赖发现 + 框架层排除核对
- ``<service>-vendor-manifest.json``  实施文档 §2.3 形状的 manifest（hash 锁定每个文件）

用法：
    python tools/vendor_closure_scan.py \
        --snapshot "D:/ComfyExe/MOSS全能王_优化文生图/engine_snapshot" \
        --service image --entrypoints comfy/ldm/minimax/model.py,comfy/ldm/minimax/vae.py,comfy/ldm/minimax/controlnet.py \
        --out tools/vendor_closure

只读扫描：不修改 snapshot 的任何文件。
"""

from __future__ import annotations

import argparse
import ast
import hashlib
import json
import re
import sys
from datetime import datetime, timezone
from pathlib import Path

# 框架层文件：文档 §3.2 明确剥离。它们若出现在闭包里 = 越界复制，必须报错。
FORBIDDEN_IN_CLOSURE = (
    "execution.py", "comfy_execution/", "comfy_extras/", "app/",
    "folder_paths.py",          # 路径查找按文档 §3.3 改为服务配置，不进 vendor
)
# 闭包内允许出现的顶级目录（comfy 包本体；comfy_api / comfy_config 视扫描结果决定）
ALLOWED_TOP_DIRS = ("comfy", "comfy_api", "comfy_config")

DYNAMIC_PATTERNS = (
    ("importlib.import_module / importlib", re.compile(r"\bimportlib\b")),
    ("__import__( 动态导入", re.compile(r"__import__\s*\(")),
    ("folder_paths 路径查找", re.compile(r"\bfolder_paths\b")),
    ("os.environ 全局配置", re.compile(r"\bos\.environ\b")),
    ("sys.modules / 全局状态", re.compile(r"\bsys\.modules\b|\bglobals\(\)\s*\[")),
)


def module_to_path(snapshot: Path, module: str) -> Path | None:
    """comfy.ldm.minimax.model → snapshot/comfy/ldm/minimax/model.py（或包 __init__.py）。"""
    base = snapshot.joinpath(*module.split("."))
    for candidate in (base.with_suffix(".py"), base / "__init__.py"):
        if candidate.is_file():
            return candidate
    return None


def is_namespace_package(snapshot: Path, module: str) -> bool:
    """目录存在但没有 ``__init__.py``：Python 3 命名空间包，import 合法、无文件可复制。"""
    base = snapshot.joinpath(*module.split("."))
    return base.is_dir() and not (base / "__init__.py").is_file()


def parse_imports(path: Path) -> tuple[set[str], set[str], set[tuple[int, str | None]], set[str]]:
    """返回 (硬模块候选, 软候选, 相对 import, 裸相对导入名)。

    - 硬：``import X`` 与 ``from X.Y import …`` 的 **X.Y 模块本体**——找不到 = 真断链；
    - 软：``from X.Y import 名`` 的**别名**——可能是子模块也可能只是属性/函数
      （``from comfy.cli_args import args`` 的 args 是对象）。找不到只记 soft，
      不算断链（P2 实测教训：一刀切会把 233 个属性导入全误报成断链）；
    - ``from . import 名``：别名是当前包下的子模块，同样按 soft 处理。
    """
    tree = ast.parse(path.read_text(encoding="utf-8", errors="replace"))
    hard: set[str] = set()
    soft: set[str] = set()
    relative: set[tuple[int, str | None]] = set()
    soft_relative: set[tuple[int, str]] = set()   # `from .pkg import 子模块` 的别名候选
    bare_relative: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                hard.add(alias.name)
        elif isinstance(node, ast.ImportFrom):
            if node.level == 0 and node.module:
                hard.add(node.module)
                for alias in node.names:
                    soft.add(f"{node.module}.{alias.name}")
            elif node.level > 0:
                relative.add((node.level, node.module))
                if node.module is None:
                    for alias in node.names:
                        bare_relative.add(alias.name)
                else:
                    # `from .k_diffusion import sampling`：别名可能是子模块——soft
                    for alias in node.names:
                        soft_relative.add((node.level, f"{node.module}.{alias.name}"))
    return hard, soft, relative, soft_relative, bare_relative


def resolve_relative(snapshot: Path, current_module: str, level: int,
                     module: str | None, *, current_is_package: bool) -> str | None:
    """``from .loha import …`` 的相对解析。

    相对导入基于**当前所在的包**：普通模块的包 = 去掉最后一级；
    包模块（``__init__.py``）的包 = 它自己。level=1 是当前包，level=2 再往上一级。
    """
    if not current_module.startswith("comfy"):
        return None
    parts = current_module.split(".")
    package_parts = parts if current_is_package else parts[:-1]
    up = level - 1
    if up > 0:
        if up > len(package_parts):
            return None
        package_parts = package_parts[:-up]
    if module:
        return ".".join(package_parts + [module]) if package_parts else module
    return ".".join(package_parts) if package_parts else None


def scan(snapshot: Path, entrypoints: list[str]) -> dict:
    comfy_root = snapshot / "comfy"
    if not comfy_root.is_dir():
        raise SystemExit(f"snapshot 里没有 comfy/：{snapshot}")

    queue: list[str] = []
    for ep in entrypoints:
        # 入口既可以是文件路径（comfy/ldm/minimax/model.py）也可以是模块名
        # （comfy.sd，--extra-modules 传 Engine 级模块时用）
        if "/" in ep or ep.endswith(".py"):
            p = snapshot / ep
            if not p.is_file():
                raise SystemExit(f"入口不存在：{p}")
            rel = p.relative_to(snapshot).as_posix()
            queue.append(rel[:-3].replace("/", "."))
        else:
            if module_to_path(snapshot, ep) is None and \
                    not is_namespace_package(snapshot, ep):
                raise SystemExit(f"入口模块不存在：{ep}")
            queue.append(ep)

    closure: dict[str, Path] = {}          # module rel path (posix) → abs path
    external: set[str] = set()
    unresolved: dict[str, list[str]] = {}  # module → 引用它的闭包模块（引用链）
    unresolved_soft: set[str] = set()      # 可能是属性导入（from 包 import 名），找不到只记 soft
    namespace_pkgs: set[str] = set()
    seen: set[str] = set()

    def visit(module: str, importer: str = "", *, soft: bool = False) -> None:
        if module in seen:
            return
        seen.add(module)
        path = module_to_path(snapshot, module)
        if path is None:
            if is_namespace_package(snapshot, module):
                namespace_pkgs.add(module)     # 命名空间包：import 合法，无文件可复制
            elif module.split(".")[0] in ("comfy", "comfy_api", "comfy_config"):
                if soft:
                    unresolved_soft.add(module)
                else:
                    unresolved.setdefault(module, []).append(importer)
            else:
                external.add(module.split(".")[0])
            return
        closure[path.relative_to(snapshot).as_posix()] = path
        is_pkg = path.name == "__init__.py"
        hard, soft, relative, soft_relative, bare = parse_imports(path)
        for m in sorted(hard):
            visit(m, importer=module)
        for m in sorted(soft):
            visit(m, importer=module, soft=True)
        for level, mod in sorted(relative, key=lambda t: (t[0], t[1] or "")):
            target = resolve_relative(snapshot, module, level, mod,
                                      current_is_package=is_pkg)
            if target:
                visit(target, importer=module)
        # `from .pkg import 名`：别名可能是子模块（comfy.samplers 的
        # `from .k_diffusion import sampling` 曾因此漏掉整个采样器）——soft
        for level, cand in sorted(soft_relative):
            target = resolve_relative(snapshot, module, level, cand,
                                      current_is_package=is_pkg)
            if target:
                visit(target, importer=module, soft=True)
        # `from . import 名`：别名可能是子模块也可能是常量——soft
        if bare:
            pkg = resolve_relative(snapshot, module, 1, None, current_is_package=is_pkg)
            for name in sorted(bare):
                if pkg:
                    visit(f"{pkg}.{name}", importer=module, soft=True)
                else:
                    visit(name, importer=module, soft=True)

    for m in queue:
        visit(m)

    # ---- 框架层越界核对（§3.2）----
    violations = sorted(
        rel for rel in closure
        if any(rel.startswith(f) or rel == f for f in FORBIDDEN_IN_CLOSURE))
    outside_allowed = sorted(
        rel for rel in closure if rel.split("/")[0] not in ALLOWED_TOP_DIRS)

    # ---- 动态依赖检查（§3.3 / §1 关键警告）----
    dynamic: list[dict] = []
    for rel in sorted(closure):
        text = closure[rel].read_text(encoding="utf-8", errors="replace")
        for label, pattern in DYNAMIC_PATTERNS:
            for i, line in enumerate(text.splitlines(), start=1):
                if pattern.search(line) and not line.lstrip().startswith("#"):
                    dynamic.append({"file": rel, "line": i, "kind": label,
                                    "excerpt": line.strip()[:120]})

    # ---- hash 清单 ----
    hashes = {rel: "sha256:" + hashlib.sha256(p.read_bytes()).hexdigest()
              for rel, p in sorted(closure.items())}

    total_comfy_files = sum(1 for _ in comfy_root.rglob("*.py"))
    return {
        "closure": sorted(closure),
        "external_deps": sorted(external),
        "namespace_packages": sorted(namespace_pkgs),
        "unresolved_comfy_imports": [
            {"module": m, "imported_by": sorted(set(importers))}
            for m, importers in sorted(unresolved.items())],
        "unresolved_soft": sorted(unresolved_soft),
        "framework_violations": violations,
        "outside_allowed_top_dirs": outside_allowed,
        "dynamic_dependency_findings": dynamic,
        "stats": {
            "closure_files": len(closure),
            "snapshot_comfy_py_files": total_comfy_files,
            "closure_lines": sum(_count_lines(p) for p in closure.values()),
        },
        "file_hash_manifest": hashes,
    }


def _count_lines(path: Path) -> int:
    try:
        return len(path.read_text(encoding="utf-8", errors="replace").splitlines())
    except OSError:
        return 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--snapshot", required=True, help="ComfyUI engine_snapshot 根目录")
    ap.add_argument("--service", required=True, choices=("image", "video"))
    ap.add_argument("--entrypoints", required=True,
                    help="逗号分隔的入口文件（相对 snapshot），如 comfy/ldm/minimax/model.py,…")
    ap.add_argument("--out", default="tools/vendor_closure")
    ap.add_argument("--extra-modules", default="",
                    help="Engine 级额外模块（逗号分隔，如 comfy.samplers,comfy.sample）——"
                         "采样链不在模型入口的静态 import 里，vendor 必须包含")
    ap.add_argument("--upstream", default="https://github.com/comfyanonymous/ComfyUI")
    args = ap.parse_args()

    snapshot = Path(args.snapshot)
    entrypoints = [e.strip() for e in args.entrypoints.split(",") if e.strip()]
    extras = [f"{e.strip().replace('/', '.').removesuffix('.py')}"
              for e in args.extra_modules.split(",") if e.strip()]
    report = scan(snapshot, entrypoints + extras)

    version = "unknown"
    version_file = snapshot / "comfyui_version.py"
    if version_file.is_file():
        m = re.search(r'__version__\s*=\s*"([^"]+)"', version_file.read_text(encoding="utf-8"))
        if m:
            version = m.group(1)

    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    closure_payload = {
        "service": args.service,
        "snapshot": str(snapshot),
        "entrypoints": entrypoints,
        "extra_modules": extras,
        **{k: v for k, v in report.items() if k != "file_hash_manifest"},
    }
    (out / f"{args.service}-closure.json").write_text(
        json.dumps(closure_payload, ensure_ascii=False, indent=1), encoding="utf-8")

    manifest = {
        "upstream": args.upstream,
        "source_revision": f"v{version} (local engine_snapshot; exact git commit not embedded — "
                           "P2 前需在上游 tags 中核对对应 commit 并回填)",
        "vendor_mode": "dependency_closure",
        "entrypoints": entrypoints,
        "patches": [],
        "file_hash_manifest": report["file_hash_manifest"],
        "external_deps": report["external_deps"],
        "generated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
    }
    (out / f"{args.service}-vendor-manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=1), encoding="utf-8")

    print(f"[{args.service}] 闭包 {report['stats']['closure_files']} 文件 / "
          f"{report['stats']['closure_lines']} 行"
          f"（snapshot comfy 共 {report['stats']['snapshot_comfy_py_files']} 个 .py）")
    print(f"  外部依赖: {', '.join(report['external_deps']) or '（无）'}")
    print(f"  命名空间包（无 __init__.py，import 合法）: "
          f"{', '.join(report['namespace_packages']) or '（无）'}")
    if report["unresolved_comfy_imports"]:
        print(f"  comfy.* 断链 import: {len(report['unresolved_comfy_imports'])} 个")
        for u in report["unresolved_comfy_imports"]:
            print(f"    {u['module']}  ← 引用: {', '.join(u['imported_by'])}")
    else:
        print("  comfy.* 断链 import: （无）")
    print(f"  框架层越界: {report['framework_violations'] or '（无）'}")
    print(f"  动态依赖发现: {len(report['dynamic_dependency_findings'])} 处（需人工复核）")
    by_kind: dict[str, int] = {}
    for d in report["dynamic_dependency_findings"]:
        by_kind[d["kind"]] = by_kind.get(d["kind"], 0) + 1
    for kind, n in sorted(by_kind.items()):
        print(f"    {n:3d} × {kind}")
    print(f"  → {out / (args.service + '-closure.json')}")
    print(f"  → {out / (args.service + '-vendor-manifest.json')}")
    return 1 if report["framework_violations"] else 0


if __name__ == "__main__":
    sys.exit(main())
