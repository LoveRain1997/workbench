# -*- coding: utf-8 -*-
"""固化管线·阶段实现。每个阶段 = 确定性脚本调用 + AI 填充 + 质量门。

主链（业内对拍定案，2026-11-14）：chunk → outline → characters → art → script → storyboard
（blocking/构图由 storyboard 阶段内部产出，**staging 不进主链**——行业无此独立阶段，
  成本高且产出可被 storyboard 覆盖；能力保留为本文件 stage_staging，作可选支线）。
产物结构一律脚本说了算；本文件只编排。
"""

import json
import logging
import re
from pathlib import Path

from pipeline import shuohao
from llm import client as llm_client
from robust import jobs

log = logging.getLogger("workbench.stages")


def stage_chunk(book_txt: Path, workdir: Path) -> dict:
    """小说分卷（纯确定性）。"""
    workdir.mkdir(parents=True, exist_ok=True)
    out = shuohao.node_call("outline", "chunk", book_txt, workdir)
    info = json.loads(out[out.find("{"):out.rfind("}") + 1])
    log.info("分卷完成：%s 卷", info.get("volumes"))
    return info


def stage_volume_summary(provider: dict, vol_path: Path, out_path: Path) -> dict:
    """卷摘要（AI，volume-pass.md 原文为规则）。断点续跑：已存在跳过。"""
    if out_path.is_file():
        return json.loads(out_path.read_text(encoding="utf-8"))
    text = vol_path.read_text(encoding="utf-8")
    obj = shuohao.fill(provider, "outline", ["volume-pass.md"],
                       f"【本卷原文（可能截断到关键处）】\n{text[:60000]}",
                       contract='{"plotlines":[{"name","events","hookPotential"}],'
                                '"characters":[{"name","aliases":[],"doing"}],'
                                '"beatMaterial":[{"moment","type","evidence"}],"settings":[]}')
    out_path.write_text(json.dumps(obj, ensure_ascii=False, indent=1), encoding="utf-8")
    return obj


def stage_outline_skeleton(provider: dict, workdir: Path, summaries: list[dict], params: dict) -> dict:
    """大纲骨架（AI，outline-pass.md 原文为规则）：adaptation/characters/scenes/props/beats。"""
    data = json.dumps({"params": params, "卷摘要": summaries}, ensure_ascii=False)
    obj = shuohao.fill(provider, "outline", ["outline-pass.md"], data,
                       contract='{"adaptation":{"core","keep":[{"what","why"}],"cut":[{"what","why"}],'
                                '"merge":[{"what","why"}],"risks":[{"what","plan"}]}},'
                                '"characters":[{"id":"C01","name","role":"lead|support|functional",'
                                '"tier":"lead|support|functional","arc","from":["出处卷"]}]} (主角1-5,配角≤10,功能性≤10),'
                                '"scenes":[{"id":"S01","name","primary":bool,"reusePlan"?}],'
                                '"props":[{"id":"P01","name","function"}] ≤8,'
                                '"beats":[{"id","type","weight","episode","setup","payoff"}]}')
    return obj


def stage_outline_episodes(provider: dict, workdir: Path, skeleton: dict, params: dict,
                           summaries: list[dict]) -> list[dict]:
    """分集三栏（AI，episode-pass.md，每批 ≤10 集），按 ep 排序合并。"""
    eps_total = params["episodes"]
    eps = []
    for start in range(1, eps_total + 1, 10):
        end = min(start + 9, eps_total)
        batch = shuohao.fill(provider, "outline", ["episode-pass.md"],
                             json.dumps({"params": params, "骨架": skeleton, "卷摘要": summaries,
                                         "本批集号区间": [start, end]}, ensure_ascii=False),
                             contract='裸数组 [{"ep","synopsis","hook","suspense",'
                                      '"sceneIds":["S01"],"characterIds":["C01"],'
                                      '"propIds"?["P01"],"crowdPlan","warnings":[]}]')
        eps.extend(shuohao.as_list(batch))
    eps.sort(key=lambda e: e["ep"])
    return eps


def stage_outline(provider: dict, book_txt: Path, workdir: Path, out_path: Path,
                  *, episodes: int = 6, minutes: int = 2, genre: str = "短剧") -> Path:
    """outline 全阶段：chunk→摘要→骨架→分集→合并→validate full→落盘。"""
    jobs.report("outline", "分卷", 0, 1, book_txt.name)
    info = stage_chunk(book_txt, workdir)
    vols = sorted(workdir.glob("vol-*.txt"))
    jobs.report("outline", "分卷", 1, 1, f"{info.get('volumes')} 卷")
    summaries = []
    for i, v in enumerate(vols, 1):
        jobs.report("outline", "卷摘要", i, len(vols), v.name)
        summaries.append(stage_volume_summary(provider, v, workdir / f"summary-{v.stem.split('-')[-1]}.json"))

    params = {"episodes": episodes, "minutesPerEpisode": minutes, "genre": genre, "adaptMode": "忠实"}
    jobs.report("outline", "大纲骨架", 0, 1, "outline-pass")
    skeleton = stage_outline_skeleton(provider, workdir, summaries, params)
    jobs.report("outline", "大纲骨架", 1, 1)
    batch_bounds = list(range(1, episodes + 1, 10))
    for bi, start in enumerate(batch_bounds, 1):
        end = min(start + 9, episodes)
        jobs.report("outline", "分集", bi, len(batch_bounds), f"集 {start}-{end}")
    eps = stage_outline_episodes(provider, workdir, skeleton, params, summaries)

    outline = {"source": book_txt.stem, "lang": "zh", "params": params,
               **{k: skeleton[k] for k in ("adaptation", "characters", "scenes", "props", "beats") if k in skeleton},
               "episodes": eps}
    out_path.parent.mkdir(parents=True, exist_ok=True)
    outline = shuohao.repair_loop(provider, "outline", outline,
                                  ["validate", "{file}", "--stage", "full"], out_path)
    log.info("outline 质量门全过 → %s", out_path)
    return out_path


# ---------- characters ----------

def stage_characters(provider: dict, project: str, workdir: Path, outline_path: Path,
                     book_txt: Path, cast_out: Path) -> Path:
    """角色阶段：seed→roster(逐卷AI)→merge→裁决→引文→briefs→cards(AI)→assemble→validate。"""
    skeleton = json.loads(shuohao.node_call("characters", "seed", outline_path))
    # 1) 逐卷扫描（断点续跑）
    vols = sorted(workdir.glob("vol-*.txt"))
    for vi, vol in enumerate(vols, 1):
        jobs.report("characters", "角色扫描", vi, len(vols), vol.name)
        n = vol.stem.split("-")[-1]
        rp = workdir / f"roster-{n}.json"
        if rp.is_file():
            continue
        obj = shuohao.fill(provider, "characters", ["roster-pass.md"],
                           f"【本卷原文】\n{vol.read_text(encoding='utf-8')[:60000]}",
                           contract='{"characters":[{"name","aliases":[],"note"(密集,下趟看不到原文),'
                                    '"quotes":[逐字原文]}]}')
        rp.write_text(json.dumps(obj, ensure_ascii=False, indent=1), encoding="utf-8")
    # 2) 归并（脚本）
    merged = shuohao.node_call("characters", "merge", workdir)
    (workdir / "merged.json").write_text(merged, encoding="utf-8")
    merged_obj = json.loads(merged)
    # 3) 合并裁决（AI 只裁决，脚本执行）
    cand = merged_obj.get("mergeCandidates", [])[:20]
    if cand:
        m = shuohao.fill(provider, "characters", ["../novel-characters/SKILL.md"],
                         json.dumps({"mergeCandidates": cand}, ensure_ascii=False)[:20000],
                         contract='{"merges":[{"keep":"保留名","absorb":["并入名"]}]}')
        mp = workdir / "merges.json"
        mp.write_text(json.dumps(m, ensure_ascii=False, indent=1), encoding="utf-8")
        merged = shuohao.node_call("characters", "merge", workdir, "--apply", mp)
        (workdir / "merged.json").write_text(merged, encoding="utf-8")
        merged_obj = json.loads(merged)
    # 4) 引文精选（每人 4 条逐字，回写 merged.json）
    picked = shuohao.fill(provider, "characters", ["roster-pass.md"],
                          json.dumps({"characters": merged_obj["characters"]}, ensure_ascii=False)[:40000],
                          contract='{角色名: [逐字引文×4]}')
    for ch in merged_obj["characters"]:
        if picked.get(ch["name"]):
            ch["quotes"] = picked[ch["name"]][:4]
    (workdir / "merged.json").write_text(json.dumps(merged_obj, ensure_ascii=False, indent=1), encoding="utf-8")
    # 5) 卡片批次（4人/批）→ profile-pass 出卡（断点续跑）
    merged_by_name = {c["name"]: c for c in merged_obj["characters"]}
    seeds = skeleton["characters"]
    briefs = [{"seed": s, "merged": merged_by_name.get(s["name"], {"name": s["name"], "aliases": [], "notes": [], "quotes": []})}
              for s in seeds]
    batches = [briefs[i:i + 4] for i in range(0, len(briefs), 4)]
    for bi, batch in enumerate(batches, 1):
        (workdir / f"brief-A{bi}.json").write_text(json.dumps(batch, ensure_ascii=False, indent=1), encoding="utf-8")
        for b in batch:
            slug = b["seed"]["name"]
            cp = workdir / f"card-{slug}.json"
            done_cards = sum(1 for s in seeds if (workdir / f"card-{s['name']}.json").is_file())
            jobs.report("characters", "角色卡", done_cards, len(seeds), slug)
            if cp.is_file():
                continue
            card = shuohao.fill(provider, "characters", ["profile-pass.md"],
                                json.dumps(b, ensure_ascii=False)[:30000],
                                contract='{"name","aliases":[],"importance":"protagonist|major|supporting|minor",'
                                         '"oneLiner","persona":{"gender","ageRange","identity","appearance",'
                                         '"personality":[],"temperament","motivation","arc",'
                                         '"relationships":[{"name","relation"}],"evidence":[逐字]},'
                                         '"image":{"prompt"(英文,禁人名,仅外观描述——禁景别/构图/景深指令,'
                                         '构图由程序三视图模板统一拼装),"promptLocal","negativePrompt",'
                                         '"sheet"(16:9三区版面),"tags":[]},'
                                         '"voice":{"timbre","pitch","pace","accent","emotion",'
                                         '"referenceHint","prompt"(≤400字符,禁引号台词)}}')
            cp.write_text(json.dumps(card, ensure_ascii=False, indent=1), encoding="utf-8")
            log.info("角色卡完成：%s", slug)
    # 6) 摘要 + assemble
    summary = shuohao.fill(provider, "characters", ["roster-pass.md"],
                           json.dumps({"cards": [json.loads((workdir / f'card-{s["name"]}.json').read_text(encoding="utf-8"))["oneLiner"]
                                      for s in seeds]}, ensure_ascii=False),
                           contract='{"summary":"3-5句故事摘要(不剧透结局)"}')
    (workdir / "summary.txt").write_text(summary.get("summary", ""), encoding="utf-8")
    cast_out.parent.mkdir(parents=True, exist_ok=True)
    shuohao.node_call("characters", "assemble", workdir, "--source", project,
                      "--order", workdir / "merged.json", "--out", cast_out)
    issues = shuohao.validate("characters", "validate", cast_out, book_txt, "--lang", "zh")
    if issues:
        raise shuohao.GateError("characters", "\n".join(issues))
    log.info("cast 质量门全过 → %s", cast_out)
    return cast_out


# ---------- art ----------

def stage_art(provider: dict, project: str, workdir: Path, outline_path: Path,
              cast_path: Path, art_out: Path) -> Path:
    """美术阶段：seed→briefs(4件/批)→AI 设计（scene-pass/prop-pass）→拼回→validate。"""
    seed = json.loads(shuohao.node_call("art", "seed", outline_path))
    items = [{"kind": "scene", **s} for s in seed.get("scenes", [])] + \
            [{"kind": "prop", **p} for p in seed.get("props", [])]
    (workdir / "art-seed.json").write_text(json.dumps(seed, ensure_ascii=False, indent=1), encoding="utf-8")
    designs = {}
    art_batches = [items[i:i + 2] for i in range(0, len(items), 2)]
    # 2 件/批：GLM 对大批量长生成会读超时（实测 4 件/批连续 3 次挂），缩短单次输出
    for bi, batch in enumerate(art_batches, 1):
        jobs.report("art", "美术设计", bi, len(art_batches), f"{len(batch)} 件/批")
        other = [it["name"] for it in items if it not in batch]
        (workdir / f"art-brief-B{bi}.json").write_text(
            json.dumps({"dynasty": "", "items": batch, "otherScenes": other}, ensure_ascii=False, indent=1),
            encoding="utf-8")
        filled = shuohao.fill(provider, "art", ["scene-pass.md", "prop-pass.md"],
                              json.dumps({"brief": {"dynasty": "", "items": batch, "otherScenes": other}},
                                         ensure_ascii=False)[:30000],
                              contract='{"items":[{原样保留id/kind/name,"summary"(设计意图/戏剧功能),'
                                       '"anchors":[{"name","desc"}]3-5个,"lighting":[{"state","prompt"}](场景),'
                                       '"states":[{"state","prompt"}](道具),'
                                       '"image":{"prompt"(英文空景无人),"negativePrompt","sheet","tags":[]},'
                                       '"scale"(道具:手持级|桌面级|家具级)}],"dynasty":"具体真实朝代"}')
        for it in filled.get("items", []):
            designs[it["id"]] = it
    scenes, props = [], []
    for it in items:
        d = designs.get(it["id"], {})
        merged_it = {**it, **{k: v for k, v in d.items() if k not in ("id", "kind", "name")}}
        (scenes if it["kind"] == "scene" else props).append(merged_it)
    art = {"source": project, "dynasty": next(iter(designs.values()), {}).get("dynasty", ""),
           "scenes": scenes, "props": props, "lang": "zh"}
    art_out.parent.mkdir(parents=True, exist_ok=True)
    art = shuohao.repair_loop(provider, "art", art, ["validate", "{file}", "--cast", str(cast_path)], art_out)
    log.info("art 质量门全过 → %s", art_out)
    return art_out


# ---------- script ----------

_SCRIPT_QUOTE_RE = re.compile(r"[「『“」』”]")   # 动作拍里出现引号 = 台词混进动作（门禁违例）


def _script_split_scenes(provider: dict, ep_meta: dict, outline: dict, art_obj: dict) -> list[dict]:
    """轻量分场（一次性小 JSON，不会截断）：seed 契约 scenes=[]，场次由 LLM 从大纲爽点发明。

    输出确定性收缩到白名单（sceneId ∈ 美术场景，characters ∈ 大纲 C 编号）；
    LLM 失败/全不合规 → 大纲该集 sceneIds 平铺兜底（保证场次非空——本次修复的根因点）。
    """
    ep_no = ep_meta.get("ep")
    chars = outline.get("characters", [])
    char_ids = [c["id"] for c in chars]
    scenes_def = (art_obj or {}).get("scenes") or outline.get("scenes", [])
    scene_ids = [s["id"] for s in scenes_def]
    ep_outline = next((e for e in outline.get("episodes", []) if e.get("ep") == ep_no), {})
    due_beats = [b.get("type") for b in outline.get("beats", []) if b.get("episode") == ep_no]
    claimed = ep_meta.get("beatsClaimed") or due_beats
    data = {
        "这一集": {"ep": ep_no, "targetSeconds": ep_meta.get("targetSeconds", 180),
                  "hook": ep_meta.get("hook", ""), "cliff": ep_meta.get("cliff", ""),
                  "synopsis": ep_outline.get("synopsis", ""), "crowdPlan": ep_outline.get("crowdPlan", "")},
        "认领爽点": claimed,
        "爽点明细": [{"type": b.get("type"), "setup": b.get("setup", ""), "payoff": b.get("payoff", "")}
                    for b in outline.get("beats", []) if b.get("episode") == ep_no],
        "可选场景": [{"id": s["id"], "name": s.get("name", "")} for s in scenes_def],
        "可选角色": [{"id": c["id"], "name": c.get("name", "")} for c in chars],
    }
    plans = []
    try:
        obj = shuohao.fill(provider, "script", ["script-pass.md"], json.dumps(data, ensure_ascii=False)[:12000],
                           contract='{"scenes":[{"sceneId":"S01","location":"场景名","characters":["C01"],'
                                    '"beatsClaimed":["爽点type"]}]} '
                                    '分 2-4 场、按剧情顺序；sceneId 只能选可选场景的 id；'
                                    'characters 只能选可选角色的 id 且列全该场出场者；认领爽点要分配到场次',
                           max_tokens=16384)
        for p in (shuohao.as_list(obj) if isinstance(obj, (dict, list)) else []):
            if not isinstance(p, dict) or p.get("sceneId") not in scene_ids:
                continue
            cs = [c for c in (p.get("characters") or []) if c in char_ids]
            if not cs:
                cs = [c for c in ep_outline.get("characterIds", []) if c in char_ids] or char_ids[:1]
            plans.append({"sceneId": p["sceneId"], "characters": cs,
                          "beatsClaimed": [b for b in (p.get("beatsClaimed") or []) if b in claimed]})
    except Exception as e:  # noqa: BLE001 —— 分场失败不致命：确定性兜底顶上
        log.warning("LLM 分场失败，改走大纲确定性分场：%s", str(e)[:200])
    if not plans:
        ids = [s for s in ep_outline.get("sceneIds", []) if s in scene_ids] or scene_ids[:1]
        cs = [c for c in ep_outline.get("characterIds", []) if c in char_ids] or char_ids
        plans = [{"sceneId": s, "characters": cs, "beatsClaimed": claimed} for s in ids]
    return plans


def _script_prose(provider: dict, plan: dict, ep_meta: dict, idx: int, total: int,
                  art_sc: dict, art_obj: dict, char_name: dict, scene_name: dict) -> str:
    """两段式第一段：只写戏不出 JSON（长散文交给流式，格式压力归发射段）。

    拍数硬指标由目标秒数反推（台词 4.5 字/秒、动作 2.5 秒/拍，台词:动作 ≈ 2:1），
    让第一稿就落在时长门 ±15% 区间中点附近，减少 repair_loop 重写整场 JSON 的开销。
    """
    target = ep_meta.get("targetSeconds", 180)
    n_line = max(8, round(target / 5.25))    # 180s → 约 34 句
    n_act = max(4, n_line // 2)              # 180s → 约 17 拍
    data = {"本幕": {"sceneId": plan["sceneId"], "location": scene_name.get(plan["sceneId"], ""),
                     "characters": [{"id": c, "name": char_name.get(c, c)} for c in plan["characters"]],
                     "beatsClaimed": plan.get("beatsClaimed", [])},
            "集信息": {"ep": ep_meta.get("ep"), "targetSeconds": target,
                      "hook": ep_meta.get("hook", ""), "cliff": ep_meta.get("cliff", ""),
                      "beatsClaimed": ep_meta.get("beatsClaimed", [])},
            "场次位置": f"第 {idx}/{total} 场",
            "美术白名单": {"该场光照可选状态": [l.get("state") for l in art_sc.get("lighting", [])],
                         "登记道具": [{"id": p.get("id"), "name": p.get("name")} for p in art_obj.get("props", [])]}}
    ask = (f"写第 {idx}/{total} 场的剧本散文稿（只写戏，不要 JSON、不要任何解说或标题）。"
           f"硬指标：台词约 {n_line} 句（单句 ≤35 字，多数 15-25 字），动作约 {n_act} 拍"
           "（一拍一件事、常见动作、叙述体、动作里不许出现引号台词），"
           f"台词动作交替，估时撑满 {target} 秒。台词行固定格式＝人物名：「台词」。\n")
    if idx == 1:
        ask += "全集第 1 拍必须冷开场：钩子的具象在运动中给出（禁止静物特写起手）。\n"
    if idx == total:
        ask += "全集最后一拍必须落成悬念（没说完的话／没解释的动作／来历不明的响）。\n"
    ask += json.dumps(data, ensure_ascii=False)[:15000]
    return llm_client.complete(provider, shuohao.read_pass("script", "script-pass.md"), ask, max_tokens=32768)


def _script_emit(provider: dict, prose: str, plan: dict, art_sc: dict, art_obj: dict) -> dict:
    """两段式第二段：散文稿无损发射成单场 JSON（只换格式，不重写内容）。"""
    allowed_light = [l.get("state") for l in art_sc.get("lighting", [])]
    allowed_props = [{"id": p.get("id"), "name": p.get("name")} for p in art_obj.get("props", [])]
    return llm_client.complete_json(
        provider,
        "把这一幕剧本草稿无损转成 JSON（一字不落，只换格式，不增删改任何节拍）。"
        f"硬约束：characters 用 C 编号 {plan['characters']}；speaker 用本场 C 编号或 VO；"
        f"lighting 只能选已登记状态 {allowed_light}（没有就省略 lighting 字段）；"
        f"props 只能用已登记道具 {allowed_props} 的 P 编号（其他一律删除）。只输出 JSON。",
        prose,
        schema_hint='{"sceneId","lighting"?,"characters":["C01"],"props"?["P01"],'
                    '"flow":[{"action":"叙述体动作"} 或 {"speaker":"C01","line":"台词","delivery"?:"表演提示"}]}',
        max_tokens=32768)


def _norm_flow(flow, cast_ids: list[str], id_of_name: dict) -> tuple[list[dict], list[str]]:
    """节拍流契约固化：每拍恰好 line/action 之一；speaker 归一为大纲 C 编号或 VO。

    违规拍的确定性处置（不丢戏）：
    - 动作里混引号台词 → 引号内容拆成台词拍（说话人按行首角色名归因），剩余成动作拍
    - 一拍既有 line 又有 action → 保台词，动作描述挪进 delivery
    - speaker 是大纲角色名 → 翻译成 C 编号（不在本场人物表则补入，保证 refs-characters 门）
    返回 (合规节拍, 需补进本场人物表的 C 编号)。
    """
    beats: list[dict] = []
    extra: list[str] = []
    for b in flow or []:
        if not isinstance(b, dict):
            continue
        line = b.get("line").strip() if isinstance(b.get("line"), str) else ""
        act = b.get("action").strip() if isinstance(b.get("action"), str) else ""
        if act and _SCRIPT_QUOTE_RE.search(act):
            beats.extend(_extract_beats_from_prose(act, list(id_of_name)))
            act = ""
        if line and act:            # 二选一违规 → 保台词，动作描述挪进 delivery
            d = b.get("delivery")
            b = {"speaker": b.get("speaker"), "line": line, "delivery": f"{act}；{d}" if d else act}
            act = ""
        if line:
            sp = str(b.get("speaker") or "").strip()
            if sp != "VO":
                cid = id_of_name.get(sp) or (sp if re.fullmatch(r"C\d{2,}", sp) else "")
                if cid and cid not in cast_ids:
                    cast_ids.append(cid)
                    extra.append(cid)
                sp = cid or "VO"
            nb = {"speaker": sp or "VO", "line": line}
            if b.get("delivery"):
                nb["delivery"] = str(b["delivery"])
            beats.append(nb)
        elif act:
            beats.append({"action": act})
    return beats, extra


def _finalize_scene(raw: dict, plan: dict, prose: str, art_sc: dict, art_obj: dict, outline: dict) -> dict:
    """单场固化权威：characters/sceneId 强制回写（发射的名字一律覆盖）；
    lighting/props 白名单收缩；flow 契约固化 + 散文切拍兜底。"""
    id_of_name = {c.get("name"): c["id"] for c in outline.get("characters", []) if c.get("name")}
    cast_ids = list(plan["characters"])
    beats, extra = _norm_flow((raw or {}).get("flow"), cast_ids, id_of_name)
    if not beats or not any("action" in b for b in beats):
        # 发射没给规范节拍流（或纯对白=广播剧）→ 从散文稿确定性切拍
        cand, extra2 = _norm_flow(_extract_beats_from_prose(prose, list(id_of_name)), cast_ids, id_of_name)
        if cand and any("action" in b for b in cand):
            beats = cand
            extra.extend(extra2)
    for cid in extra:
        if cid not in cast_ids:
            cast_ids.append(cid)
    if not beats:
        log.warning("场景 %s 切拍后仍无节拍（散文稿格式异常，交给质量门修复）", plan["sceneId"])
    sc = {"sceneId": plan["sceneId"], "characters": cast_ids, "flow": beats}
    light = (raw or {}).get("lighting")
    if isinstance(light, str) and light in [l.get("state") for l in art_sc.get("lighting", [])]:
        sc["lighting"] = light
    allowed_props = {p.get("id"): p.get("name") for p in art_obj.get("props", [])}
    props = []
    for p in (raw or {}).get("props") or []:
        pid = p if p in allowed_props else next((k for k, v in allowed_props.items() if v == p), None)
        if pid and pid not in props:
            props.append(pid)
    if props:
        sc["props"] = props
    return sc


def stage_script(provider: dict, project: str, workdir: Path, outline_path: Path,
                 art_path: Path, script_out: Path, *, eps_per_batch: int = 1,
                 minimal: bool = False) -> Path:
    """剧本阶段：seed → LLM 轻量分场 → 每场两段式（散文写戏→发射单场 JSON→切拍兜底）→ 合并 → validate。

    seed 契约 scenes=[]（场次由 LLM 从大纲爽点发明），所以分场单独出一小步
    {sceneId, location, characters:[C编号], beatsClaimed}（一次性小 JSON，不会截断），
    再逐场写戏；发射失败/不规范由代码兜底，characters/sceneId 强制回写（固化权威）。
    minimal=极简验收档（1 集×1 场，全长度过时长门），非砍拍。
    """
    outline = json.loads(outline_path.read_text(encoding="utf-8"))
    eps_total = outline["params"]["episodes"]
    art_obj = json.loads(Path(art_path).read_text(encoding="utf-8"))   # 分场对账/灯光道具白名单来源
    if minimal:
        eps_total = 1
    char_name = {c["id"]: c.get("name", "") for c in outline.get("characters", [])}
    scene_name = {s["id"]: s.get("name", "") for s in art_obj.get("scenes") or outline.get("scenes", [])}
    episodes = []
    script_bounds = list(range(1, eps_total + 1, eps_per_batch))
    for si, start in enumerate(script_bounds, 1):
        end = min(start + eps_per_batch - 1, eps_total)
        jobs.report("script", "剧本批次", si, len(script_bounds), f"集 {start}-{end}")
        seed = json.loads(shuohao.node_call("script", "seed", outline_path, "--eps", f"{start}-{end}"))
        for ep_meta in seed.get("episodes", []):
            jobs.report("script", "分场", ep_meta.get("ep", start), eps_total, f"第 {ep_meta.get('ep')} 集")
            plans = _script_split_scenes(provider, ep_meta, outline, art_obj)
            if minimal:
                plans = plans[:1]   # 极简=只写第 1 场（全长度过时长门），非砍拍
            scenes_out = []
            for i, plan in enumerate(plans, 1):
                jobs.report("script", "写戏", i, len(plans),
                            f"{plan['sceneId']}（{scene_name.get(plan['sceneId'], '')}）")
                art_sc = next((x for x in art_obj.get("scenes", []) if x.get("id") == plan["sceneId"]), {})
                prose = _script_prose(provider, plan, ep_meta, i, len(plans), art_sc, art_obj,
                                      char_name, scene_name)
                raw = {}
                try:
                    raw = _script_emit(provider, prose, plan, art_sc, art_obj)
                except Exception as e:  # noqa: BLE001 —— 发射失败不致命：确定性切拍兜底
                    log.warning("场景 %s 发射 JSON 失败，走确定性切拍：%s", plan["sceneId"], str(e)[:200])
                if isinstance(raw, list):
                    raw = {"scenes": raw}
                if not isinstance(raw, dict):
                    raw = {}
                if isinstance(raw.get("scenes"), list) and raw["scenes"]:
                    # 发射可能回嵌套 {scenes:[...]}——确定性收缩：只认首个发射场景
                    first = raw["scenes"][0] if isinstance(raw["scenes"][0], dict) else {}
                    raw = {k: first.get(k) for k in ("flow", "lighting", "props")}
                scenes_out.append(_finalize_scene(raw, plan, prose, art_sc, art_obj, outline))
            episodes.append({"ep": ep_meta.get("ep", start), "targetSeconds": ep_meta.get("targetSeconds", 180),
                             "hook": ep_meta.get("hook", ""), "cliff": ep_meta.get("cliff", ""),
                             "beatsClaimed": ep_meta.get("beatsClaimed", []),
                             "hookBeat": ep_meta.get("hookBeat") or [1, 1],   # 冷开场默认第 1 场第 1 拍
                             "scenes": scenes_out})
    script = {"source": project, "lang": "zh",
              "params": {"charsPerSecond": 4.5, "actionSeconds": 2.5, "tolerance": 0.15, "maxLineChars": 35},
              "episodes": sorted(episodes, key=lambda e: e["ep"])}
    script_out.parent.mkdir(parents=True, exist_ok=True)
    script = shuohao.repair_loop(provider, "script", script,
                                 ["validate", "{file}", "--outline", str(outline_path), "--art", str(art_path)],
                                 script_out)
    log.info("script 质量门全过 → %s", script_out)
    return script_out


# ---------- staging ----------

def stage_staging(provider: dict, workdir: Path, script_path: Path, art_path: Path,
                  outline_path: Path, staging_out: Path) -> Path:
    """站位阶段：seed→认图(prompt模式)→按地点分组排位→合并→validate→blocking。"""
    seed = json.loads(shuohao.node_call("staging", "seed", script_path, "--art", art_path, "--outline", outline_path))
    locations = seed.get("locations", [])
    # 1) 认图（无图 → readFrom:prompt，read-pass.md）
    art = json.loads(art_path.read_text(encoding="utf-8"))
    scene_by_id = {s["id"]: s for s in art.get("scenes", [])}
    for li, loc in enumerate(locations, 1):
        jobs.report("staging", "认图", li, len(locations), loc["sceneId"])
        sc = scene_by_id.get(loc["sceneId"], {})
        items = shuohao.fill(provider, "staging", ["read-pass.md"],
                             json.dumps({"location": loc, "scene_art": sc}, ensure_ascii=False)[:20000],
                             contract='{"sceneId","readFrom":"prompt","items":[{"name","plan":[西,北,东,南]0-1,'
                                      '"on":bool,"round":bool}]} 4-20件,图里看不到的不写')
        loc["readFrom"] = items.get("readFrom", "prompt")
        loc["items"] = items.get("items", [])
    # 2) 排位（按地点分组，staging-pass.md；同地点连场位置连贯）
    seed["scenes"].sort(key=lambda s: (s["sceneId"], s["ep"], s["scene"]))
    parts = []
    for sc in seed["scenes"]:
        if not parts or parts[-1][0]["sceneId"] != sc["sceneId"]:
            parts.append([sc])
        else:
            parts[-1].append(sc)
    for pi, part in enumerate(parts, 1):
        jobs.report("staging", "排位", pi, len(parts), part[0]["sceneId"])
        loc = next(l for l in locations if l["sceneId"] == part[0]["sceneId"])
        enriched = [{**s, "locationItems": loc["items"]} for s in part]
        pp = workdir / f"staging-part-{pi}.json"
        pp.write_text(json.dumps({"scenes": enriched}, ensure_ascii=False, indent=1), encoding="utf-8")
        filled = shuohao.fill(provider, "staging", ["staging-pass.md"],
                              json.dumps({"location": loc, "scenes": enriched}, ensure_ascii=False)[:40000],
                              contract='{"scenes":[{原样ep/scene/sceneId/cast,"places":[{"id","name","present",'
                                       '"item","side":"north|east|south|west|on","along"0-1,'
                                       '"posture":"sit|stand","facing"八方位,"why"?}],"extras":int,'
                                       '"extrasWhere"}]} 不在场者全空')
        by_key = {(f["ep"], f["scene"]): f for f in filled.get("scenes", [])}
        for s in part:
            f = by_key.get((s["ep"], s["scene"]))
            if f:
                s.update({k: f[k] for k in ("places", "extras", "extrasWhere") if k in f})
    staging_out.parent.mkdir(parents=True, exist_ok=True)
    staging = shuohao.repair_loop(provider, "staging", seed,
                                  ["validate", "{file}", "--script", str(script_path), "--art", str(art_path)],
                                  staging_out)
    # 3) 走位句（程序写）
    blocking = shuohao.node_call("staging", "blocking", staging_out)
    (staging_out.parent / "staging-blocking.txt").write_text(blocking, encoding="utf-8")
    log.info("staging 质量门全过 → %s（blocking %d 行）", staging_out, len(blocking.splitlines()))
    return staging_out


def _extract_beats_from_prose(prose: str, characters: list[str]) -> list[dict]:
    """确定性切拍（固化哲学）：LLM 只写戏，代码排拍。
    引号行（「」『』“”）= 台词（说话人=行首角色名匹配，缺省按最近出现角色）；
    其余非空行 = 动作拍。"""
    beats = []
    lines = [ln.strip() for ln in prose.splitlines() if ln.strip()]
    last_speaker = characters[0] if characters else "VO"
    for ln in lines:
        m = re.search(r"[「『“]([^」』”]+)[」』”]", ln)
        if m:
            speaker = "VO"
            for name in characters:
                if ln.startswith(name) or name in ln.split(m.group(1))[0]:
                    speaker = name
                    break
            beats.append({"speaker": speaker, "line": m.group(1)})
            last_speaker = speaker
        elif len(ln) > 4 and not ln.startswith("#"):
            beats.append({"action": ln})
    return beats
