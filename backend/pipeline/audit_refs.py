# -*- coding: utf-8 -*-
"""引用完整性审计（用户资料死数据扫描）：跑 python backend/pipeline/audit_refs.py <项目名>"""
import json, os, sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).parent.parent))
root = Path(__file__).parent.parent.parent / "projects" / (sys.argv[1] if len(sys.argv) > 1 else "")
if not root.is_dir():
    print("项目不存在"); sys.exit(1)
issues = []
def check_ref(label, base, f):
    if f and not (base / f).is_file():
        issues.append(f"{label} -> 不存在: {f}")
def walk_dead_keys(obj, path_str, dead=("promptLocal", "oldFile", "legacy")):
    if isinstance(obj, dict):
        for k, v in obj.items():
            if k in dead: issues.append(f"死键 {k} @ {path_str}")
            walk_dead_keys(v, path_str + "/" + k)
    elif isinstance(obj, list):
        for i, v in enumerate(obj): walk_dead_keys(v, f"{path_str}[{i}]")
cast = json.loads((root/"cast.json").read_text(encoding="utf-8")) if (root/"cast.json").is_file() else {}
for ch in cast.get("characters", []):
    check_ref(f"cast:{ch.get('name')}", root, (ch.get("image") or {}).get("file"))
walk_dead_keys(cast, "cast")
art = json.loads((root/"art.json").read_text(encoding="utf-8")) if (root/"art.json").is_file() else {}
for sc in art.get("scenes", []): check_ref(f"art:{sc.get('id')}", root, (sc.get("image") or {}).get("file"))
walk_dead_keys(art, "art")
sb = root/"storyboard.json"
if sb.is_file():
    board = json.loads(sb.read_text(encoding="utf-8"))
    for ep in board.get("episodes", []):
        for seg in ep.get("segments", []):
            for cut in seg.get("cuts", []): check_ref(seg.get("id","?"), root, cut.get("frameFile"))
img_dir = root/"images"
if img_dir.is_dir():
    refd = set()
    def _ref_entry(e):
        f = (e.get("image") or {}).get("file")
        if f: refd.add(os.path.normpath(str(root/f)))
        for h in (e.get("history") or []):      # 历史版本链也是合法引用（UI 可还原）
            hf = h.get("file")
            if hf: refd.add(os.path.normpath(str(root/hf)))
    for ch in cast.get("characters", []): _ref_entry(ch)
    for sc in art.get("scenes", []): _ref_entry(sc)
    for f in img_dir.rglob("*.png"):
        rel = os.path.normpath(str(f))
        if rel not in refd: issues.append(f"孤儿图: {f.name}")
print("\n".join(issues) if issues else "引用一致，无死数据 ✓")
print(f"共 {len(issues)} 条")
