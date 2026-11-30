# -*- coding: utf-8 -*-
"""skillpack：小说+流水线能力资料包（2026-11-29 用户设计）。

用户诉求：把「流水线处理能力 + 小说」打包成 zip 上传给云端 agent 代跑，
拿回结果 zip 导入本地 → 直接补齐流水线契约（断点续跑自动跳过）。

导出 export_zip(pid)：
  <pid>-skillpack.zip
  ├── SKILL.md              给云端 agent 的执行手册（阶段顺序/依赖/质量门/出生设定）
  ├── novel/book.txt        小说原文
  ├── config/project.json   出生设定全量镜像（2026-11-29 对齐本地流程：aspect/tier/
  │                         maxShotSeconds/promptLang/episodes/minutesPerEpisode/
  │                         resolution/visual_tier/style.anchor——与本地 LLM 流程
  │                         注入「项目制作约束」块的口径完全一致，全链只读）
  ├── assets/style-anchor.* 画风锚点图（项目配置了才打包；锚点路径改写指向包内）
  ├── skills/               5 个 shuohao skill 原版快照（scripts+references：
  │                         agent 有 node 就能跑原版质量门；没有就按 SKILL.md 纯手工）
  ├── run_pipeline.py       双模式入口：--gate <stage> <file> 跑原版门（需 node）；
  │                         --prompts <stage> 打印该阶段任务要点（无 node 降级）
  └── EXPECTED_OUTPUT.md    结果包契约（out/ 里该有什么、命名、格式）

导入 import_result_zip(pid, zip_path)：
  结果包 out/{outline,cast,art,script,storyboard}.json → 依赖序逐阶段处理：
  · 本地契约已存在且非空 → 跳过（永不覆盖门内权威数据）
  · 本地缺失 → 先结构预检（明确指出缺哪个字段）→ 本地质量门复验（信任但验证）
    → 过门落盘 + 历史留档；不过门 → 结构化错误（阶段/违规明细/修复建议），
    方便云端 AI 修改后重交
· 出生设定/大纲已存在时导入的 outline 也跳过（outline 属权威数据）。
"""

import json
import re
import shutil
import tempfile
import zipfile
from pathlib import Path

from robust import errors as wb_errors

PROJECTS_DIR = Path(__file__).parent.parent.parent / "projects"
SKILLS_ROOT = Path(r"C:\Users\Administrator\.zcode\skills\shuohao-skills\skills")
PACK_VERSION = 1

# 阶段 → (契约文件名, out 结果名, 依赖契约)
STAGES = [
    ("outline",    "outline.json",    []),
    ("cast",       "cast.json",       []),                     # + book.txt
    ("art",        "art.json",        ["cast"]),
    ("script",     "script.json",     ["outline", "art"]),
    ("storyboard", "storyboard.json", ["outline", "script"]),
]
_STAGE_ORDER = {s[0]: i for i, s in enumerate(STAGES)}
_CONTRACT_OF = {s[0]: s[1] for s in STAGES}
_SKILL_DIR_OF = {
    "outline": "novel-outline", "cast": "novel-characters", "art": "novel-art",
    "script": "novel-script", "storyboard": "novel-storyboard",
}

# 结构预检：每阶段最外层必须字段（缺失即拒——错误信息指名道姓）
_SCHEMA_MIN = {
    "outline":    (["episodes"], "episodes 必须是数组（每集 {ep, title, summary, beats?}）"),
    "cast":       (["characters"], "characters 必须是数组（每项 {id?, name, appearance...}，以 rules 为准）"),
    "art":        (["scenes"], "scenes 必须是数组（props 可选；每项 {id, ...}）"),
    "script":     (["episodes"], "episodes[].scenes[] 必须齐整（对白/动作/秒数，以 rules 为准）"),
    "storyboard": (["episodes"], "episodes[].segments[].cuts[] 必须齐整（分镜切，以 rules 为准）"),
}


def _read_json(p: Path):
    return json.loads(p.read_text(encoding="utf-8"))


# ================================================================ 导出

_SKILL_MD = """# {pid} · 小说 → 短剧流水线 执行手册

你是短剧改编流水线执行 agent。任务：把 `novel/book.txt` 的小说按五阶段改编，
产出结果包 `out/*.json`。**每阶段产物必须通过对应质量门**——本包 `skills/` 内含
原版校验脚本（有 node ≥18 环境就跑 `python run_pipeline.py --gate <stage> out/<stage>.json`；
没有 node 就严格按 `skills/novel-<stage>/references/` 规则原文自检）。

## 铁律
1. **出生设定（config/project.json）全链只读**：画幅 aspect / 清晰度档 tier /
   单段上限 maxShotSeconds / 目标集数 episodes / 单集时长 minutesPerEpisode /
   分辨率 resolution / 画风锁 style.anchor——大纲集数与分集、剧本节奏与时长、
   分镜对账全部以此为准，不得改写。改写会被本地确定性对账门拦下（导入直接退回）。
2. **语言分工——只有提示词是英语（2026-11-29 定案）**：
   - 人读内容字段：角色名/别名/摘要/一句话人设/persona/voice 六项（timbre/pitch/
     pace/accent/emotion/referenceHint）/场景与道具描述/剧本对白与动作/标题——
     一律**简体中文**；
   - 机器提示词字段：image.prompt / negativePrompt / tags / sheet / voice.prompt /
     分镜 frame·shot 提示词等喂给出图/出视频/配音引擎的字符串——一律**英文**
     （config/project.json 的 promptLang 固定 en）；
   - 禁止双语对照或翻译重复；小说原文逐字引用保持原文语言。
3. **画风锁 style.anchor**：全链视觉基调——art 的全局画风/palette、角色服化、
   场景美术设计都要与它保持一致（`assets/style-anchor.*` 是画风锚点图，可作视觉
   参考）；但输出 JSON 的 prompt 文本字段**不要写画风句**——画风由本地程序在
   出图时统一注入（提示词尾部 visual style lock + 锚点图引用）。
4. **构图铁律（2026-11-30）**：`image.prompt` 只写外观（骨相/五官/发型/体态/服饰材质），
   **禁景别/构图/机位/灯光/景深尾巴**（three-quarter bust view / waist-up / close-up /
   shallow depth of field / soft key light 一类）——角色图构图由本地程序的三视图模板
   统一拼装，LLM 写构图词会与之正面冲突（实证：开头半身景别 → 三视图全员无下半身）。
   `image.sheet` 的三分区版面规则不受此条影响。
5. **分镜宫格图提示词不归 LLM 产出（2026-11-30）**：storyboard 的 `h3Prompt` 只写
   **视频**生成提示词（英文）；分镜宫格**图片**的出图提示词由本地程序拼装（全局模板 +
   段内剧情 INPUT 块 + Picture 参考声明），资料库分镜卡展示的 Prompt 全文即此拼装结果，
   与批量出图同源。LLM 不要在 storyboard 里写图片提示词，也不要模拟 `@` 引用语法
   （参考图由服务端按有图资产自动注入，`@名称` 是本地编辑器语法，写进提示词会原样发给模型）。
6. **H3 官方提示词写法（2026-11-30 引入官方 skill）**：所有 image.prompt 遵循四原则——
   ①任务先行（是什么图+主体动作，风格殿后）②布局先行（网格用官方语法
   "N rows and M columns" / "N×M (rows × columns)"）③风格=可见细节
   （禁 premium/high-end/cinematic 等 quality 空词）④图内无文字时加
   "The image contains no text, letters, numbers."。参考声明用官方
   `<Subject N>` 关系式（fully/partially preserved、attribute transfer、
   weak style reference），叙述最终状态不写编辑指令。各技能 references/
   h3-prompt-writing.md 是权威提炼，写提示词前先过一遍。
7. 阶段依赖（前一步产物是后一步输入，缺失先补上游）：
   outline → cast（characters）→ art（scenes/props）→ script → storyboard
8. 每阶段：读 `skills/novel-<stage>/SKILL.md` 与 `references/` 规则原文 →
   按规则产出 → 自跑质量门 → 过门才写 `out/<阶段契约名>`；不过门按违规明细修复后重跑。
9. `out/` 只放 5 个契约 JSON；引用路径（如有）一律项目相对路径。
10. 不要改本包 skills/ 与 config/；不要输出解释性文件进 out/。

## 阶段 → 输入 → 输出
| 阶段 | 输入 | 输出 out/ |
|---|---|---|
| outline | novel/book.txt | outline.json |
| cast | outline.json | cast.json |
| art | outline.json + cast.json | art.json |
| script | outline.json + art.json | script.json |
| storyboard | outline.json + script.json | storyboard.json |

## 质量门（有 node 时）
```bash
python run_pipeline.py --gate outline    out/outline.json
python run_pipeline.py --gate cast       out/cast.json
python run_pipeline.py --gate art        out/art.json
python run_pipeline.py --gate script     out/script.json
python run_pipeline.py --gate storyboard out/storyboard.json
```
全过门后打 `result.zip`（内含 out/ 目录）交付。
"""

_EXPECTED_MD = """# 结果包契约（result.zip）

```
result.zip
└── out/
    ├── outline.json      # 大纲（缺失=该阶段未做）
    ├── cast.json         # 角色契约
    ├── art.json          # 美术契约（scenes/props）
    ├── script.json       # 剧本
    └── storyboard.json   # 分镜
```

- 只收 `out/*.json`；多余文件忽略，非法 JSON 该阶段按错误退回
- 本地已有契约的阶段**不会被覆盖**（导入按依赖序只补缺失阶段）
- 每个落盘阶段都过本地质量门复验；失败会收到结构化错误清单
  （stage / code / violations / hint）——修复后重新打包提交即可
"""


def _run_pipeline_py() -> str:
    return '''#!/usr/bin/env python3
"""skillpack 双模式入口（资料包自带，无第三方依赖）：
  python run_pipeline.py --gate <stage> out/<stage>.json   # 跑原版质量门（需 node≥18）
  python run_pipeline.py --prompts <stage>                 # 打印阶段任务要点（无 node 降级）
stage ∈ outline|cast|art|script|storyboard
"""
import subprocess, sys
from pathlib import Path

SKILLS = {
    "outline":    ("novel-outline",    ["validate", "{file}", "--stage", "full"]),
    # cast 门固定 --lang zh：人读字段（名称/摘要/voice 六项）一律中文（2026-11-29 定案），
    # 机器提示词字段的英文约束由 skill 校验内置 MACHINE_FIELDS 检查
    "cast":       ("novel-characters", ["validate", "{file}", "novel/book.txt", "--lang", "zh"]),
    "art":        ("novel-art",        ["validate", "{file}", "--cast", "out/cast.json"]),
    "script":     ("novel-script",     ["validate", "{file}", "--outline", "out/outline.json", "--art", "out/art.json"]),
    "storyboard": ("novel-storyboard", ["validate", "{file}", "--script", "out/script.json", "--outline", "out/outline.json"]),
}

def main():
    args = sys.argv[1:]
    if len(args) < 2 or args[0] not in ("--gate", "--prompts") or args[1] not in SKILLS:
        print(__doc__); return 2
    stage, mode = args[1], args[0]
    skill, gate_args = SKILLS[stage]
    if mode == "--prompts":
        d = Path("skills") / skill
        for f in sorted(d.glob("*.md")):
            print(f"===== {f.as_posix()} ====="); print(f.read_text(encoding="utf-8", errors="replace"))
        for f in sorted((d / "references").glob("**/*")) if (d / "references").is_dir() else []:
            if f.is_file():
                print(f"===== {f.as_posix()} ====="); print(f.read_text(encoding="utf-8", errors="replace")[:12000])
        return 0
    cand = Path(args[2] if len(args) > 2 else f"out/{stage}.json")
    if not cand.is_file():
        print(f"[GATE] 缺文件 {cand}"); return 1
    argv = [sys.executable == "python" and "node" or "node", str(Path("skills") / skill / "scripts" / sorted((Path("skills") / skill / "scripts").glob("*.mjs"))[0].name)]
    argv += [a.replace("{file}", str(cand)) for a in gate_args]
    p = subprocess.run(argv, capture_output=True, text=True, encoding="utf-8", errors="replace")
    out = (p.stdout or "") + (p.stderr or "")
    print(out[-8000:])
    print(f"[GATE] {stage}: " + ("PASS" if p.returncode == 0 else "FAIL"))
    return p.returncode

if __name__ == "__main__":
    sys.exit(main())
'''


# 出生设定镜像键（2026-11-29 对齐本地 LLM 流程的注入口径，与
# submissions/runner.py 系统提示词组装逐项对应）：
# - aspect/maxShotSeconds/style.anchor → 本地「项目制作约束」块（runner.py:664+）
# - promptLang → 本地「输出语言」指令（runner.py:922+）
# - episodes/minutesPerEpisode → outline 出生设定权威（deterministic_gates 权威对账）
# - tier/resolution/visual_tier → 出图出视频出生参数（包内只读备查）
_BIRTH_KEYS = ("aspect", "tier", "maxShotSeconds", "promptLang", "episodes",
               "minutesPerEpisode", "visual_tier", "resolution")
# 本地流程代码级固定值（stages.py outline params 常量）：包内补默认，保证
# 云端 agent 产出的 params 与本地对账口径一致
_BIRTH_DEFAULTS = {"aspect": "9:16", "tier": "low", "maxShotSeconds": 15,
                   "promptLang": "en", "genre": "短剧", "adaptMode": "忠实"}


def export_zip(pid: str) -> Path:
    """组 skillpack zip（小说+能力+手册+全量出生设定），返回落盘路径（exports/）。"""
    root = Path(PROJECTS_DIR) / pid
    book = root / "book.txt"
    if not book.is_file():
        raise wb_errors.WorkbenchError("FILE", f"项目缺 novel/book.txt（{book}）——skillpack 需要小说原文")
    cfg = _read_json(root / "project.json") if (root / "project.json").is_file() else {}
    birth = {k: cfg[k] for k in _BIRTH_KEYS if cfg.get(k) is not None}
    birth.update({k: v for k, v in _BIRTH_DEFAULTS.items() if k not in birth})
    # 画风锁：style 整字典镜像（anchor/anchor_file/note 等全保留），锚点图打包进
    # assets/ 并改写 anchor_file 指向包内路径——本地导入永不回读包内出生设定
    # （exim 权威数据规则），改写无副作用。
    style = cfg.get("style") or {}
    anchor_src = None
    af = str(style.get("anchor_file") or "").strip()
    if af:
        p = root / af
        if p.is_file():
            anchor_src = p
    if isinstance(style, dict) and (anchor_src is not None or any(v for k, v in style.items() if k != "anchor_file")):
        st = dict(style)
        if anchor_src is not None:
            st["anchor_file"] = f"assets/style-anchor{anchor_src.suffix.lower()}"
        birth["style"] = st
    out_dir = root / "exports"
    out_dir.mkdir(parents=True, exist_ok=True)
    zpath = out_dir / f"{pid}-skillpack.zip"
    with zipfile.ZipFile(zpath, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("SKILL.md", _SKILL_MD.format(pid=pid))
        zf.writestr("EXPECTED_OUTPUT.md", _EXPECTED_MD)
        zf.writestr("run_pipeline.py", _run_pipeline_py())
        zf.write(book, "novel/book.txt")
        zf.writestr("config/project.json", json.dumps(birth, ensure_ascii=False, indent=1))
        if anchor_src is not None and birth.get("style", {}).get("anchor_file"):
            zf.write(anchor_src, birth["style"]["anchor_file"])
        # 5 个 shuohao skill 原版快照（scripts+references+SKILL.md；node 缺失也能读规则）
        for stage in _SKILL_DIR_OF:
            base = SKILLS_ROOT / _SKILL_DIR_OF[stage]
            if not base.is_dir():
                continue
            for f in base.rglob("*"):
                if f.is_file() and "__pycache__" not in f.name and f.suffix != ".pyc":
                    zf.write(f, f"skills/{_SKILL_DIR_OF[stage]}/{f.relative_to(base).as_posix()}")
    return zpath


# ================================================================ 导入

def _contract_path(root: Path, stage: str) -> Path:
    return root / _CONTRACT_OF[stage]


def _contract_filled(p: Path) -> bool:
    """本地契约「已存在且非空」= 权威数据不覆盖。"""
    if not p.is_file():
        return False
    try:
        obj = _read_json(p)
    except Exception:                                      # noqa: BLE001 —— 损坏文件视为空
        return False
    return isinstance(obj, dict) and bool(obj)


def _gate(root: Path, stage: str, cand: Path, applied: dict) -> list[str]:
    """本地质量门复验（与 exim/stages 同口径）；依赖契约优先用本次导入已落盘版本。"""
    from pipeline import shuohao
    if stage == "outline":
        return shuohao.validate("outline", "validate", cand, "--stage", "full")
    if stage == "cast":
        # 人读字段语言固定中文（2026-11-29「只有提示词是英语」定案：名称/摘要/voice 六项
        # 等给人读的一律中文；机器提示词字段的英文约束由 skill 校验内置 MACHINE_FIELDS 检查）
        return shuohao.validate("characters", "validate", cand, root / "book.txt", "--lang", "zh")
    if stage == "art":
        cast = applied.get("cast") or _contract_path(root, "cast")
        if not Path(cast).is_file():
            raise wb_errors.WorkbenchError("FILE", "art 质量门需要 cast.json（本地或本次包内）")
        return shuohao.validate("art", "validate", cand, "--cast", str(cast))
    if stage == "script":
        outline = applied.get("outline") or _contract_path(root, "outline")
        art = applied.get("art") or _contract_path(root, "art")
        # 依赖契约缺失 → 诚实指向上游（2026-11-30：此前 ENOENT 被当违规文本，
        # 把"先补上游"误导成"修对白/秒数"）
        for p, need, up in ((outline, "outline.json", "outline"), (art, "art.json", "art")):
            if not Path(p).is_file():
                raise wb_errors.WorkbenchError(
                    "FILE", f"script 质量门需要 {need}（本地或本次包内）——先完成上游 {up}")
        return shuohao.validate("script", "validate", cand, "--outline", str(outline), "--art", str(art))
    if stage == "storyboard":
        script = applied.get("script") or _contract_path(root, "script")
        outline = applied.get("outline") or _contract_path(root, "outline")
        if not Path(script).is_file():
            raise wb_errors.WorkbenchError(
                "FILE", "storyboard 质量门需要 script.json（本地或本次包内）——先完成上游 script")
        return shuohao.validate("storyboard", "validate", cand, "--script", str(script),
                                "--outline", str(outline))
    raise wb_errors.WorkbenchError("CONFIG", f"未知阶段：{stage}")


_HINT = {
    "outline": "按 skills/novel-outline/references/ 规则修复 episodes 结构后重打结果包",
    "cast": "按 skills/novel-characters/references/ 修复 characters（与大纲 C 编号对号）",
    "art": "按 skills/novel-art/references/ 修复 scenes/props（id 与大纲/角色契约对齐）",
    "script": "按 skills/novel-script/references/ 修复 episodes[].scenes[]（对白/秒数/节奏）",
    "storyboard": "按 skills/novel-storyboard/references/ 修复 episodes[].segments[].cuts[]",
}


def import_result_zip(pid: str, zip_path: Path, coherent: bool = False) -> dict:
    """导入结果包：依赖序逐阶段「跳过已存在 / 复验落盘缺失」，错误结构化输出。

    coherent=False（默认）：本地已有契约是权威（永不覆盖）；包内上游与本地不同时，
    下游包内阶段做**一致性拦截**（CONSISTENCY_MISMATCH）——因为质量门若拿本地旧
    大纲对账包内新脚本，会产生「爽点类型对不上 / 角色编号对不上」的假违规
    （2026-11-30 替罪羊包实测：门混用了本地 16:03 旧 outline + 包内新 script）。
    coherent=True（整套替换）：包内是一套自洽生成，本地同名契约先快照留档
    （history/）再覆盖；跨阶段对账一律用包内自洽集。"""
    if not zipfile.is_zipfile(zip_path):
        raise wb_errors.WorkbenchError("FILE", "不是有效的 zip 结果包")
    root = Path(PROJECTS_DIR) / pid
    root.mkdir(parents=True, exist_ok=True)
    if not (root / "book.txt").is_file():
        raise wb_errors.WorkbenchError("FILE", "项目缺 book.txt——skillpack 结果包导入要求项目已有小说原文")
    applied, skipped, errors = [], [], []
    written: list[str] = []
    divergent: list[str] = []            # 本地权威 ≠ 包内内容的阶段（coherent 决策依据）
    _failed_stages: list[str] = []
    with zipfile.ZipFile(zip_path) as zf:
        names = set(zf.namelist())
        # 包内候选预提取（临时目录）：跨阶段对账（script↔outline 等）一律优先用
        # 包内自洽集——混用本地旧版会产生假违规（2026-11-30 替罪羊包实测）
        _pkg_tmp = tempfile.mkdtemp(prefix="wb-skillpack-pkg-")
        pkg_cand: dict[str, Path] = {}
        for _s, _fn, _ in STAGES:
            if f"out/{_fn}" in names:
                _p = Path(_pkg_tmp) / _fn
                _p.write_bytes(zf.read(f"out/{_fn}"))
                pkg_cand[_s] = _p
        # 依赖序处理；上游阶段失败后，有依赖的下游不再复验（依赖缺失会连坐——明确指向失败上游）
        for stage, fname, deps in STAGES:
            key = f"out/{fname}"
            if key not in names:
                continue                                  # 结果包没做这阶段：静默跳过（不算错）
            _blocked = [d for d in deps if d in _failed_stages]
            if _blocked:
                errors.append({"stage": stage, "code": "UPSTREAM_FAILED",
                               "message": f"上游阶段 {_blocked} 未通过——先修复上游错误再导入本阶段",
                               "violations": [], "hint": _HINT.get(_blocked[0], "")})
                # 连坐链闭合（2026-11-30 实测替罪羊包：art 被阻断却没记失败 → script
                # 没被拦 → script 门去读不存在的 art.json 报 ENOENT，误导修复方向）
                _failed_stages.append(stage)
                continue
            # 本地权威数据保护：契约已存在且非空 → 跳过（永不覆盖）。
            # coherent=True（用户确认整套替换）时不走本分支——包内版本过门后
            # 覆盖本地，旧版先快照留档 history/。
            # P1 修复（2026-11-29 测试报告）：跳过前对包内内容做轻量结构预检——
            # 坏 JSON/缺字段照样报错，坏包不再误报成功；本地数据不动、不连坐下游。
            if _contract_filled(_contract_path(root, stage)) and not coherent:
                try:
                    obj = json.loads(zf.read(key).decode("utf-8"))
                except Exception as e:                    # noqa: BLE001
                    errors.append({"stage": stage, "code": "JSON_INVALID",
                                   "message": f"out/{fname} 不是合法 JSON：{type(e).__name__}: {e}"
                                              f"（该阶段本地已有数据，包内容未导入）",
                                   "violations": [], "hint": "修复 JSON 语法后重新打包"})
                    continue                              # 本地权威仍完好：不连坐下游
                if not isinstance(obj, dict):
                    errors.append({"stage": stage, "code": "SCHEMA_INVALID",
                                   "message": f"out/{fname} 顶层必须是对象（收到 {type(obj).__name__}）"
                                              f"（该阶段本地已有数据，包内容未导入）",
                                   "violations": [], "hint": _HINT[stage]})
                    continue
                _need, _need_hint = _SCHEMA_MIN[stage]
                _missing = [k for k in _need if not obj.get(k)]
                if _missing:
                    errors.append({"stage": stage, "code": "SCHEMA_INVALID",
                                   "message": f"out/{fname} 缺必备字段：{_missing}"
                                              f"（该阶段本地已有数据，包内容未导入）",
                                   "violations": [f"{k}: {_need_hint}" for k in _missing],
                                   "hint": _HINT[stage]})
                    continue
                skipped.append({"stage": stage,
                                "reason": "本地契约已存在（不覆盖）；包内结构已校验，内容未导入"})
                # 分歧登记：包内版本 ≠ 本地权威 → 下游包内阶段需一致性拦截
                # （否则 script↔outline 跨阶段对账混用两代数据，产生假违规/脏混搭）
                try:
                    _local = json.loads(_contract_path(root, stage).read_text(encoding="utf-8"))
                    if json.dumps(_local, sort_keys=True, ensure_ascii=False) != \
                            json.dumps(obj, sort_keys=True, ensure_ascii=False):
                        divergent.append(stage)
                except Exception:                         # noqa: BLE001
                    divergent.append(stage)
                applied.append(stage)                     # 供下游门依赖解析（本地就是权威）
                continue
            # 结构预检：JSON 合法 + 最外层必备字段（指名道姓的错误）
            try:
                obj = json.loads(zf.read(key).decode("utf-8"))
            except Exception as e:                        # noqa: BLE001
                errors.append({"stage": stage, "code": "JSON_INVALID",
                               "message": f"out/{fname} 不是合法 JSON：{type(e).__name__}: {e}",
                               "violations": [], "hint": "修复 JSON 语法后重新打包"})
                _failed_stages.append(stage)
                continue
            if not isinstance(obj, dict):
                errors.append({"stage": stage, "code": "SCHEMA_INVALID",
                               "message": f"out/{fname} 顶层必须是对象（收到 {type(obj).__name__}）",
                               "violations": [], "hint": _HINT[stage]})
                _failed_stages.append(stage)
                continue
            need, need_hint = _SCHEMA_MIN[stage]
            missing = [k for k in need if not obj.get(k)]
            if missing:
                errors.append({"stage": stage, "code": "SCHEMA_INVALID",
                               "message": f"out/{fname} 缺必备字段：{missing}",
                               "violations": [f"{k}: {need_hint}" for k in missing],
                               "hint": _HINT[stage]})
                _failed_stages.append(stage)
                continue
            # 本地质量门复验（信任但验证）：临时候选文件，不改项目。
            # 依赖对账优先用包内候选（包内是一套自洽生成）——本地旧版只作兜底。
            with tempfile.TemporaryDirectory(prefix="wb-skillpack-") as td:
                cand = Path(td) / fname
                cand.write_text(json.dumps(obj, ensure_ascii=False, indent=1), encoding="utf-8")
                try:
                    violations = _gate(root, stage, cand,
                                       {s: (pkg_cand.get(s) or _contract_path(root, s))
                                        for s in applied})
                except wb_errors.WorkbenchError as e:
                    errors.append({"stage": stage, "code": "GATE_ENV",
                                   "message": e.detail or str(e), "violations": [], "hint": e.hint or ""})
                    _failed_stages.append(stage)
                    continue
            if violations:
                errors.append({"stage": stage, "code": "GATE_FAIL",
                               "message": f"质量门未过（{len(violations)} 条违规）",
                               "violations": violations[:30], "hint": _HINT[stage]})
                _failed_stages.append(stage)
                continue
            # 一致性拦截（非 coherent 模式）：本阶段要落盘，但它的上游在本地是权威
            # 且与包内版本不同——落盘会造成「包内 script × 本地旧 outline」的脏混搭
            # （下游生成引用的角色/爽点对不上本地大纲）。诚实拦截并给两条出路。
            _div_deps = [d for d in deps if d in divergent]
            if _div_deps:
                errors.append({
                    "stage": stage, "code": "CONSISTENCY_MISMATCH",
                    "message": f"包内 {stage} 基于包内 {_div_deps}，与本地权威版本不一致"
                               f"（本地 {_div_deps} 未覆盖）——整套混用会让下游生成对不上",
                    "violations": [f"包内 {_d} 与本地 {_d} 是两代不同的生成" for _d in _div_deps],
                    "hint": "两条路任选：① 整套替换——确认后旧版自动留档 history/ 再导入本包"
                            "（引导页会弹确认）；② 让 AI 以本地当前 outline/cast 为准重做 "
                            f"{stage} 后重新打包"})
                _failed_stages.append(stage)
                continue
            # 出生设定权威对账（2026-11-29，对齐本地流程逻辑联动）：本地流水线每阶段
            # 注入权威块并跑 deterministic_gates 对账；资料包导入保持同一口径——
            # outline 的 params.episodes/minutesPerEpisode 与分集编号必须与本地
            # project.json 出生设定一致（导出包 config/project.json 已全量镜像）。
            if stage == "outline":
                birth = _read_json(root / "project.json") or {}
                auth = {k: birth[k] for k in ("episodes", "minutesPerEpisode")
                        if isinstance(birth.get(k), int) and birth.get(k) > 0}
                if auth:
                    from pipeline.submissions import deterministic_gates as _dg
                    _ai = _dg.outline_authority_gate(obj, auth)["issues"]
                    if _ai:
                        errors.append({"stage": stage, "code": "GATE_FAIL",
                                       "message": "出生设定权威对账未过（与本地 project.json 不符）",
                                       "violations": _ai[:30],
                                       "hint": "按包内 config/project.json 的 episodes/"
                                               "minutesPerEpisode 修正 params 与分集编号后重新打包"})
                        _failed_stages.append(stage)
                        continue
            # 过门落盘（原子写；新建文件无需历史留档——history 只留「覆盖前」版本）
            dst = _contract_path(root, stage)
            if dst.is_file():                             # coherent 整套替换：旧版先留档
                from pipeline.history import snapshot_before_save
                snapshot_before_save(root, dst)
            tmp = dst.with_suffix(".tmp")
            tmp.write_text(json.dumps(obj, ensure_ascii=False, indent=1), encoding="utf-8")
            tmp.replace(dst)
            applied.append(stage)
            written.append(stage)
    shutil.rmtree(_pkg_tmp, ignore_errors=True)
    return {"ok": not errors, "applied": applied, "skipped": skipped, "errors": errors,
            "written": written}
