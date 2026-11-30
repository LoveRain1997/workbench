# -*- coding: utf-8 -*-
"""全链路模拟审查（2026-11-25 用户指令）：不调 LLM，但走真实单元派生/四件套拼装/质量门。

- 沙盒：WB_PROJECTS_DIR 指向临时目录，只拷贝 book.txt + outline.json（不污染真实项目）
- 每个阶段的每单元 prompt 全量落盘（audit/），并输出结构审计（区块完整性/尺寸/标记）
- cast/art 用构造产物过真实质量门（含故意注入错误验证修复路径）；script/storyboard
  走结构审计 + 确定性 seed 推导 + 门前置条件检查
"""
import json
import os
import re
import shutil
import sys
import tempfile
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1] / "backend"
sys.path.insert(0, str(BACKEND))
os.chdir(BACKEND)

REAL = Path(r"D:/ComfyExe/workbench/projects/原神穿越")
REPORT = []


def section(title):
    REPORT.append("\n" + "=" * 72)
    REPORT.append(title)
    REPORT.append("=" * 72)


def main():
    sandbox = Path(tempfile.mkdtemp(prefix="wb_audit_"))
    os.environ["WB_PROJECTS_DIR"] = str(sandbox)
    (sandbox / "原神穿越").mkdir(parents=True, exist_ok=True)
    shutil.copy(REAL / "book.txt", sandbox / "原神穿越" / "book.txt")
    (sandbox / "原神穿越" / "outline.json").write_text(
        (REAL / "outline.json").read_text(encoding="utf-8"), encoding="utf-8")

    from pipeline.submissions import runner

    reg = runner.load_registry()
    root = sandbox / "原神穿越"
    book = (root / "book.txt").read_text(encoding="utf-8")
    docs = runner._load_context_docs(reg, root)
    outline = docs.get("outline") or {}
    provider = {"id": "audit", "name": "audit", "format": "openai_compatible",
                "base_url": "http://127.0.0.1:9/v1", "model": "audit", "api_key": "",
                "temperature": 0.2, "max_tokens": 16384, "context": 1048576}

    # ---------- 通用：每单元 prompt 派生 + 落盘 + 结构审计 ----------
    def audit_stage(sid, sim_fn, gate_deep=True):
        decl = runner.get_submission(reg, sid)
        section(f"阶段 {sid}")
        system, sys_ovr = runner._resolve_system(reg, decl, root, {})
        units = runner._derive_units(decl, reg, root, docs, params={})
        REPORT.append(f"单元数 {len(units)} · system {len(system)} 字 · 规则覆盖={'是' if not sys_ovr else '否(params.system_prompt)'}")
        try:
            runner._check_gate_prereqs(decl, reg, root)
            REPORT.append("门前置条件 ✓")
        except Exception as e:
            REPORT.append(f"门前置条件 ✗ {e}")
            return
        out_dir = root / "audit" / sid
        out_dir.mkdir(parents=True, exist_ok=True)
        prompts = []
        for i, u in enumerate(units, 1):
            sib = [runner._strip_private(x) for x in units if x.get("_key") != u.get("_key")]
            user = runner._build_prompt(decl, reg, root, docs, u, sib, 0,
                                        rules_enabled=True, authority={})
            (out_dir / f"{runner._UNSAFE.sub('_', str(u.get('_key')))}.prompt.txt").write_text(
                f"===== SYSTEM =====\n{system}\n\n===== USER =====\n{user}", encoding="utf-8")
            marks = {
                "全本小说": "【全本小说】" in user or "全本小说" in user,
                "JSON契约": decl["schema"]["contract"][:40] in user or "输出 JSON 字段约定" in user,
                "规则原文": "【规则" in user or "skill" in user.lower(),
                "单元数据": str(u.get("_key")) in user or "本单元" in user,
            }
            prompts.append((u, user, marks))
            REPORT.append(f"  单元{i} {u.get('_key')}：user {len(user)} 字 · 区块 {marks}")
        if not gate_deep:
            return
        # ---------- 深度：模拟产物 → 真实质量门 ----------
        sim = sim_fn(decl, units, root, book, outline)
        cand = root / f"{sid}.candidate.json"
        cand.write_text(json.dumps(sim, ensure_ascii=False, indent=1), encoding="utf-8")
        try:
            issues, scope = runner._gate_check(decl, reg, root, cand, docs=docs, strict=True,
                                               authority={})
        except Exception as e:
            REPORT.append(f"  质量门执行异常：{type(e).__name__}: {str(e)[:300]}")
            cand.unlink(missing_ok=True)
            return
        REPORT.append(f"  第1轮门校验：{'✓ 全过' if not issues else f'✗ {len(issues)} 违规'}")
        for iss in issues[:40]:
            REPORT.append(f"    ✗ {str(iss)[:170]}")
        cand.unlink(missing_ok=True)
        return issues

    # ---------- cast 模拟产物（含故意错误：importance=tier原值 → 验证归一+门修复路径） ----------
    LOOK = {  # 每角色差异化外观词（防雷同检查 100% 命中）
        "琴": ("long blonde hair, white blouse, blue skirt, knightly poise", "金发白衬衫蓝裙骑士风"),
        "丽莎": ("long purple twin-tails, witch hat, rose embroidery, gentle smile", "紫发巫师帽玫瑰纹"),
        "凝光": ("long amber hair, red-white qipao, gold ornaments, commanding gaze", "琥珀发红白旗袍金饰"),
        "北斗": ("long dark red hair, eyepatch, red captain coat, confident stance", "黑红发眼罩船长大衣"),
        "迪希雅": ("dark brown hair, mercenary outfit, tan skin, scar, sturdy boots", "深棕发佣兵装"),
        "派蒙": ("white hair, star hairpin, floating small fairy, cape", "白发星饰漂浮小精灵"),
    }
    DEFAULT_LOOK = ("silver hair, elegant dress, calm expression", "银发长裙沉静")

    VOICES = {  # 每角色差异化音色（防音色提示词雷同检查 100% 命中）
        "琴": "clear mature female voice, slightly low pitch, steady pace, gentle authority, calm resolved ending",
        "丽莎": "soft sultry female voice, mid-low pitch, slow playful pace, teasing warmth, languid drawl",
        "凝光": "poised commanding female voice, mid pitch, crisp measured pace, regal confidence, decisive finish",
        "北斗": "bold hearty female voice, low pitch, brisk pace, roguish warmth, booming laugh-tinted close",
        "迪希雅": "warm grounded female voice, mid pitch, even unhurried pace, steadfast care, reassuring close",
        "派蒙": "bright chirpy young voice, high pitch, fast bubbly pace, excitable energy, squeaky emphasis",
    }
    DEFAULT_VOICE = "clear female voice, mid pitch, medium pace, neutral accent, calm steady tone"

    def sim_cast(decl, units, root, book, outline):
        cards = []
        for u in units:
            name = u.get("name") or u.get("_key")
            tier = str(u.get("tier") or "support")
            look_en, look_zh = LOOK.get(name, DEFAULT_LOOK)
            ev = verbatim_quotes(book, name, 4)
            cards.append({
                "name": name, "aliases": [],
                "importance": tier,  # 故意照抄 tier（复现真实 LLM 错误，验证门拦截+归一修复）
                "oneLiner": f"{u.get('role') or '剧中角色'}（模拟审计）",
                "persona": {"gender": "女", "ageRange": "20-30", "identity": u.get("role") or "角色",
                            "appearance": look_zh,
                            "personality": ["沉稳", "克制"], "temperament": "温和坚定",
                            "motivation": "守护同伴", "arc": u.get("arc") or "成长",
                            "relationships": [], "evidence": ev},
                "image": {"prompt": f"anime style portrait, {look_en}, upper body, soft studio lighting, clean background",
                          "promptLocal": f"{look_zh}半身像，柔和棚光（模拟审计，无人名）",
                          "negativePrompt": "worst quality, blurry",
                          "sheet": "16:9 character sheet, left 34% bust portrait, right-top full body three views, right-bottom detail strip, clean white background",
                          "tags": ["sim-audit"]},
                "voice": {"timbre": "清晰女声", "pitch": "中音", "pace": "中速", "accent": "标准普通话",
                          "emotion": "沉稳", "referenceHint": "新闻播音女声",
                          "prompt": VOICES.get(name, DEFAULT_VOICE)},
            })
        return {"source": "audit", "lang": "zh", "summary": "模拟审计摘要", "characters": cards}

    def verbatim_quotes(book, name, n):
        """从正本提 n 句原句（保真标点，模拟 LLM 的 evidence 逐字取用）。

        「你（壶主）」这类大纲改称的角色，正文里是「你」——引文只要求逐字存在于原文，
        不强制含名字串（validator 口径），取含「你」的原句。
        """
        probe = "你" if name.startswith("你") else name
        out, seen = [], set()
        for m in re.finditer(r"[^。！？\n]*" + re.escape(probe) + r"[^。！？\n]*[。！？]", book):
            s = m.group(0).strip()
            if len(s) > 8 and s not in seen:
                seen.add(s)
                out.append(s)
            if len(out) >= n:
                break
        return out or [f"{name}出场。"]   # 找不到原句时给占位（门会报 not verbatim——也是审查点）

    # ---------- art 模拟产物（严格对齐 contract：anchors 数组 3-5 / 英文 lighting / sheet / tags / scale / states） ----------
    def sim_art(decl, units, root, book, outline):
        doc = {"source": "audit", "lang": "zh", "scenes": [], "props": []}
        o = outline
        by_id = {}
        for row in (o.get("scenes") or []) + (o.get("props") or []):
            if isinstance(row, dict) and row.get("id"):
                by_id[row["id"]] = row
        n = 0
        for u in units:
            uid = str(u.get("_key") or u.get("id") or "")
            seed = by_id.get(uid) or dict(u)
            is_prop = uid.startswith("P")
            n += 1
            row = {
                "id": uid,
                "kind": "prop" if is_prop else "scene",
                "name": seed.get("name") or str(u.get("name") or uid),
                "primary": bool(seed.get("primary")) or (not is_prop and n == 1),
                "summary": "设计意图：承托该场冲突的主空间，留出轴线与层次（模拟审计）",
                "anchors": [{"name": f"锚点{n}a", "desc": "入口拱门与吊灯的相对位置（可画可核对）"},
                            {"name": f"锚点{n}b", "desc": "窗台与桌面高度差（可画可核对）"},
                            {"name": f"锚点{n}c", "desc": "地面材质分界线（可画可核对）"}],
                "image": {"prompt": (f"anime background art, tabletop scale, item number {n}, arched details, soft daylight, no people, empty scene"
                                     if is_prop else
                                     f"anime background art, spacious hall number {n}, arched doorway, chandelier, soft daylight, no people, empty room"),
                          "negativePrompt": "people, hands, fingers, blurry, low quality",
                          "sheet": ("prop sheet on pure white background, tabletop scale, single object, three views" if is_prop
                          else "16:9 location sheet, left overview, right detail panels, clean layout"),
                          "tags": ["sim-audit"]},
            }
            if is_prop:
                row["scale"] = "桌面级"
                row["states"] = [{"state": "合上", "prompt": "book closed on desk, front view, even lighting"},
                                 {"state": "打开", "prompt": "book open, pages spread, warm lamplight"}]
            else:
                row["dynasty"] = "现代璃月风"
                row["lighting"] = [{"state": "day", "prompt": "soft daylight through windows, gentle falloff"}]
            (doc["props"] if is_prop else doc["scenes"]).append(row)
        return doc

    audit_issues = {}
    audit_issues["cast"] = audit_stage("cast", sim_cast, gate_deep=True)
    # cast 模拟修复轮：复现真实运行的 7 条违规，验证「确定性自修复」层：
    #   引文标点差异×3 + voice.prompt 超长×1 → 应 0 次 LLM 代码修好；
    #   北斗缺 image/voice → 代码修不了，剩给 LLM 修复轮。
    if audit_issues["cast"]:
        decl = runner.get_submission(reg, "cast")
        units = runner._derive_units(decl, reg, root, docs, params={})
        broken = sim_cast(decl, units, root, book, outline)
        rows_by_name = {c["name"]: c for c in broken["characters"]}
        # importance 保留 tier 原值（复现真实 LLM 照抄错误）——交给确定性自修复归一
        # 注入真实运行同款错误：
        q = rows_by_name["北斗"]["persona"]["evidence"]
        rows_by_name["北斗"]["persona"]["evidence"] = [
            "北斗就从厨房探出头来：\"别看书了，来帮我们切菜！\""] + q[1:]   # 标点差异
        d = rows_by_name["迪希雅"]["persona"]["evidence"]
        rows_by_name["迪希雅"]["persona"]["evidence"] = [
            "迪希雅笑着补充：「放心，不会让你一个人干活的。」",
            "迪希雅拍了拍你的肩膀：「别担心，明早我帮你。」"] + d[2:]
        vp = rows_by_name["凝光"]["voice"]["prompt"]
        rows_by_name["凝光"]["voice"]["prompt"] = vp + "，外加冗余铺陈让长度超过四百字符上限以复现真实违规场景" * 4
        del rows_by_name["北斗"]["image"]       # 缺 image
        del rows_by_name["北斗"]["voice"]       # 缺 voice
        (root / "cast.json").write_text(json.dumps(broken, ensure_ascii=False, indent=1), encoding="utf-8")

        cand = root / "cast.candidate.json"
        cand.write_text(json.dumps(broken, ensure_ascii=False, indent=1), encoding="utf-8")
        issues1, _ = runner._gate_check(decl, reg, root, cand, docs=docs, strict=True, authority={})
        REPORT.append(f"  [det-fix] 注错后第1轮：{len(issues1)} 违规")
        # 确定性自修复（与 _gate_repair_loop 内同逻辑；importance/引文/voice 全走这条）
        fixed_doc = runner._deterministic_fix(decl, broken, root, docs)
        cand.write_text(json.dumps(fixed_doc, ensure_ascii=False, indent=1), encoding="utf-8")
        issues2, _ = runner._gate_check(decl, reg, root, cand, docs=docs, strict=True, authority={})
        REPORT.append(f"  [det-fix] 确定性自修复后：{'✓ 全过' if not issues2 else f'剩 {len(issues2)} 条（应只剩北斗缺 image/voice 类）'}")
        for iss in issues2[:6]:
            REPORT.append(f"    ✗ {str(iss)[:170]}")
        # 坏缓存自愈验证：过门产物回写单元缓存
        n = runner._backfill_unit_cache(decl, root, units, fixed_doc)
        REPORT.append(f"  [det-fix] 单元缓存回写：{n}/{len(units)} 行")
        cached = json.loads((root / "work/submissions/cast/C02.json").read_text(encoding="utf-8"))
        REPORT.append(f"  [det-fix] C02 缓存已更新为修好的行（含 image={'image' in cached}）: "
                      f"importance={cached.get('importance')}")
        cand.unlink(missing_ok=True)
    audit_issues["art"] = audit_stage("art", sim_art, gate_deep=True)
    audit_stage("script_scenes", None, gate_deep=False)
    try:
        audit_stage("storyboard", None, gate_deep=False)
    except Exception as e:
        section("storyboard")
        REPORT.append(f"上游缺失诚实拦截 ✓：{e}")

    # ---------- storyboard 确定性 seed 推导（上游缺 script 时应诚实报错） ----------
    section("storyboard seed 推导（上游链完整性）")
    try:
        from pipeline import shuohao
        seed = json.loads(shuohao.node_call("storyboard", "seed",
                                            str(root / "script.json"), "--eps", "1-1"))
        REPORT.append(f"seed 推导 ✓（{len(seed.get('episodes', []))} 集）——但 script.json 为模拟场景，仅验证链路")
    except Exception as e:
        REPORT.append(f"seed 推导（无 script.json）→ {type(e).__name__}: {str(e)[:160]}")

    section("结论")
    REPORT.append("prompt 全量落盘位置：沙盒 audit/<stage>/（见输出目录）")
    out = Path(tempfile.gettempdir()) / "wb_audit_report.txt"
    out.write_text("\n".join(REPORT), encoding="utf-8")
    print("\n".join(REPORT))
    print(f"\n[report] {out}\n[sandbox] {sandbox}")


if __name__ == "__main__":
    main()
