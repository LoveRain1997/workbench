# -*- coding: utf-8 -*-
"""imgqueue count / 历史版本链 TDD 测试（用户定案的三项增强）。

- test_count_1：默认行为逐字节不变——单张回填 file，契约不加 history 键，seed 仍由引擎自选
- test_count_3：同一条目 3 张——种子互不相同、前缀 {id}_v{n}，history 3 项，file=最新一张
- test_batch_count：批量 3 条目 × 2 张 = 6 次 generate，progress 仍按条目粒度（API 契约不变）
- test_history_restore：手动把 file 改指向 history 旧版 → 真 audit_refs 引用审计全绿
- test_gpu_mutex：队列内两次 execute 绝不并发（GPU 串行由 h3-image-service 进程内部保证）

服务边界 mock：ensure_service 换假客户端（不出图），imgqueue 的
collect → generate → backfill 回填链路照跑；全部落盘在 pytest tmp_path，
不碰真实 projects/ 与 logs/。
"""

import json
import sys
import threading
import time
from pathlib import Path

import pytest

BACKEND = Path(__file__).resolve().parents[1]
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from media import media_service_supervisor as _sup                          # noqa: E402
from pipeline import imgqueue                                               # noqa: E402

PROJ = "count测试项目"


def _make_project(root: Path, characters: list[dict]) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    (root / "cast.json").write_text(
        json.dumps({"characters": characters}, ensure_ascii=False, indent=1),
        encoding="utf-8")
    return root


def _cast(names: list[str]) -> list[dict]:
    return [{"name": n, "image": {"prompt": f"{n}-prompt"}} for n in names]


def _read_json(p: Path) -> dict:
    return json.loads(p.read_text(encoding="utf-8"))


class _FakeClient:
    """假图像服务客户端：不出图，只记 prompt 并回固定产物（imgqueue 回填链路照跑）。"""

    def __init__(self, out_dir: Path | None = None):
        self.payloads = []              # 每次 build_* 的完整载荷（断言用）
        self.calls = 0
        self.out_dir = out_dir          # 非 None = 真实落盘（审计要求文件存在）

    def build_text_to_image(self, prompt, ratio=None, width=None, height=None,
                            seed=None, **kw):
        payload = {"prompt": prompt, "ratio": ratio, "width": width,
                   "height": height, "seed": seed}
        self.payloads.append(payload)
        return payload

    def build_image_edit(self, prompt, refs, *, ratio=None, seed=None, **kw):
        payload = {"prompt": prompt, "refs": refs, "ratio": ratio, "seed": seed}
        self.payloads.append(payload)
        return payload

    def execute(self, payload):
        self.calls += 1
        rel = f"fake_{self.calls}.png"
        if self.out_dir is not None:
            p = self.out_dir / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(b"fake-png")
            return {"status": "done", "artifact": {"file": str(p)}}
        return {"status": "done", "artifact": {"file": rel}}

    def artifact_file(self, result):
        return Path(result["artifact"]["file"])


@pytest.fixture()
def project(tmp_path) -> Path:
    return _make_project(tmp_path / "projects" / PROJ, _cast(["王小明"]))


@pytest.fixture()
def fake(monkeypatch, tmp_path) -> _FakeClient:
    g = _FakeClient(tmp_path / "svc_out")
    monkeypatch.setattr(_sup, "ensure_service", lambda kind: g)
    return g


# ---------------------------------------------------------------- 1. count=1 默认行为不变

def test_count_1(project, fake):
    """默认 count=1：与旧版完全一致——单张回填 file，契约不加 history 键，seed 引擎自选。"""
    r = imgqueue.run(project, "character", base=128)
    assert r["ok"] == 1 and r["failed"] == 0 and r["total"] == 1
    assert fake.calls == 1
    assert fake.payloads[0]["seed"] is None                  # seed 缺省 → 服务端自选
    item = r["results"][0]
    assert item["id"] == "王小明" and item["ok"] is True
    assert item["file"] == "images/character/王小明.png"
    assert "count" not in item and "history" not in item     # 结果形状不变
    cast = _read_json(project / "cast.json")
    ch = cast["characters"][0]
    assert ch["image"]["file"] == "images/character/王小明.png"
    assert "history" not in ch and "history" not in ch["image"]   # count=1 不动版本链


# ---------------------------------------------------------------- 2. count=3 单条目 N 张

def test_count_3(project, fake):
    """count=3：同一条目 3 张——种子互不相同、前缀 {id}_v{n}，history 3 项，file=最新一张。"""
    r = imgqueue.run(project, "character", base=128, count=3)
    assert fake.calls == 3
    assert r["ok"] == 1 and r["failed"] == 0
    seeds = [p["seed"] for p in fake.payloads]
    assert all(s is not None for s in seeds) and len(set(seeds)) == 3   # 每张不同 seed
    ch = _read_json(project / "cast.json")["characters"][0]
    hist = ch["history"]
    assert len(hist) == 3
    for h, s in zip(hist, seeds):
        assert set(h) == {"file", "seed", "ts"}
        assert h["seed"] == s and h["ts"]
    assert [h["file"] for h in hist] == [f"images/character/王小明_v{v}.png" for v in (1, 2, 3)]
    assert ch["image"]["file"] == hist[-1]["file"]           # file = 最新一张
    item = r["results"][0]
    assert item["ok"] is True and item["count"] == 3
    assert item["file"] == ch["image"]["file"] and item["history"] == hist


# ---------------------------------------------------------------- 3. 批量 count

def test_batch_count(tmp_path, fake):
    """批量 count：3 条目 × 2 张 = 6 次 generate；每条目 history 2 项；progress 契约不变。"""
    root = _make_project(tmp_path / "projects" / PROJ, _cast(["甲", "乙", "丙"]))
    seen = []
    r = imgqueue.run(root, "character", base=128, count=2,
                     progress=lambda i, total, iid: seen.append((i, total, iid)))
    assert fake.calls == 6                                   # 3 × 2 = 6 张
    assert r["total"] == 3 and r["ok"] == 3 and r["failed"] == 0
    assert seen == [(1, 3, "甲"), (2, 3, "乙"), (3, 3, "丙")]  # progress 仍按条目粒度
    # 产物文件名 = 前缀命名（imgqueue 落盘层负责，服务只收 prompt/尺寸/seed）
    files = [ch["image"]["file"] for ch in
             (json.loads((root / "cast.json").read_text(encoding="utf-8"))["characters"])]
    assert all(f.startswith("images/character/") and f.endswith(".png") for f in files)
    cast = _read_json(root / "cast.json")
    for ch in cast["characters"]:
        hist = ch["history"]
        assert len(hist) == 2 and hist[0]["file"] != hist[1]["file"]
        assert ch["image"]["file"] == hist[-1]["file"]


# ---------------------------------------------------------------- 4. 版本链还原 → audit_refs 通过

def test_history_restore(tmp_path, monkeypatch, capsys):
    """「还原」= 把选中 history 项的 file 写回 file 字段 → 真 audit_refs 引用审计通过。

    audit_refs 的项目根由其 __file__ 推导（<root>/projects/<名>），测试用假 __file__
    把根映射进 tmp_path，不碰真实 projects/；服务产物由 _FakeClient 落盘、imgqueue
    copy 回项目 images/（版本链文件全部真实存在）。
    """
    root = _make_project(tmp_path / "projects" / PROJ, _cast(["王小明"]))
    g = _FakeClient(root / "svc_out")
    monkeypatch.setattr(_sup, "ensure_service", lambda kind: g)
    r = imgqueue.run(root, "character", base=128, count=3)
    assert r["ok"] == 1
    cast_path = root / "cast.json"
    ch = _read_json(cast_path)["characters"][0]
    assert len(ch["history"]) == 3
    for h in ch["history"]:
        assert (root / h["file"]).is_file()                  # 每个版本真实存在（UI 可直接展示）
    # 手动还原：file 指向 history 旧版（拆分树/资料库「还原」语义）
    old = ch["history"][0]["file"]
    assert ch["image"]["file"] != old
    ch["image"]["file"] = old
    cast_path.write_text(json.dumps(
        {"characters": [ch]}, ensure_ascii=False, indent=1), encoding="utf-8")
    # 跑真 audit_refs（引用存在性 + 死键 + 孤儿图扫描）
    src = (BACKEND / "pipeline" / "audit_refs.py").read_text(encoding="utf-8")
    fake_self = tmp_path / "backend" / "pipeline" / "audit_refs.py"
    argv_keep = sys.argv
    sys.argv = ["audit_refs.py", PROJ]
    try:
        exec(compile(src, "audit_refs.py", "exec"),
             {"__file__": str(fake_self), "__name__": "audit_refs_under_test"})
    finally:
        sys.argv = argv_keep
    out = capsys.readouterr().out
    assert "引用一致" in out and "共 0 条" in out            # 还原后引用零死链、零孤儿


# ---------------------------------------------------------------- 5. GPU 串行（不并发）

def test_gpu_mutex(tmp_path, monkeypatch):
    """两次 execute 绝不并发：队列单线程逐张（跨 job 的 GPU 串行由服务进程内部保证）。"""
    root = _make_project(tmp_path / "projects" / PROJ, _cast(["甲", "乙"]))
    lock = threading.Lock()
    stat = {"cur": 0, "peak": 0}
    calls = {"n": 0}

    class _SlowClient(_FakeClient):
        def execute(self, payload):
            with lock:
                stat["cur"] += 1
                stat["peak"] = max(stat["peak"], stat["cur"])
            time.sleep(0.02)                                 # 留出「假并发」暴露窗口
            with lock:
                stat["cur"] -= 1
            calls["n"] += 1
            return super().execute(payload)

    g = _SlowClient(tmp_path / "svc_out")
    monkeypatch.setattr(_sup, "ensure_service", lambda kind: g)
    r = imgqueue.run(root, "character", base=128, count=2)
    assert calls["n"] == 4                                   # 2 条目 × 2 张全部跑完
    assert stat["peak"] == 1                                 # 任意时刻至多 1 张在生成
    assert r["ok"] == 2 and r["failed"] == 0


# ---------------------------------------------------------------- 6. 契约补充

def test_collect_count_stamp(project):
    """collect 的 count 契约：盖章到每个队列项（调用方算总量=条目数×count），默认 1。"""
    assert all(it["count"] == 1 for it in imgqueue.collect(project, "character"))
    assert all(it["count"] == 3
               for it in imgqueue.collect(project, "character", count=3))


def test_history_append_rerun(project, fake):
    """单卡重生成（only_id）叠加 count：每次生成 append，history 累积版本链，file=最新。"""
    imgqueue.run(project, "character", base=128, count=3)
    r2 = imgqueue.run(project, "character", base=128, count=2, only_id="王小明")
    assert fake.calls == 5                                   # 3 + 2
    assert r2["ok"] == 1
    ch = _read_json(project / "cast.json")["characters"][0]
    assert len(ch["history"]) == 5                           # append 不覆盖
    assert ch["image"]["file"] == ch["history"][-1]["file"]
    assert len({h["seed"] for h in ch["history"]}) == 5      # 版本链条目两两可辨


def test_grid_history_backfill(tmp_path, fake):
    """宫格版本链：segment.history append、gridImage=最新（storyboard 段级回填路径）。"""
    root = tmp_path / "projects" / PROJ
    root.mkdir(parents=True)
    (root / "storyboard.json").write_text(json.dumps({
        "episodes": [{"ep": 1, "segments": [{"id": "EP01-S01",
                                             "cuts": [{"frame": "p1", "seconds": 4},
                                                      {"frame": "p2", "seconds": 3}]}]}],
    }, ensure_ascii=False), encoding="utf-8")
    r = imgqueue.run(root, "grid", base=128, count=2)
    assert fake.calls == 2                                   # 1 段 × 2 张（段级单条目）
    assert r["ok"] == 1 and r["failed"] == 0
    seg = _read_json(root / "storyboard.json")["episodes"][0]["segments"][0]
    assert len(seg["history"]) == 2
    assert seg["gridImage"] == seg["history"][-1]["file"]
    assert seg["history"][0]["file"] == "images/grid/EP01-S01_v1.png"


# ---------------------------------------------------------------- 7. 宫格生成 refs（图生图契约）

def _scene_project(root: Path) -> Path:
    """带人物设定图 + 场景设定图（真实落盘文件）+ 分镜段的项目。"""
    root.mkdir(parents=True, exist_ok=True)
    char_img = root / "images" / "character" / "王小明.png"
    scene_img = root / "images" / "scene" / "SC01.png"
    char_img.parent.mkdir(parents=True, exist_ok=True)
    scene_img.parent.mkdir(parents=True, exist_ok=True)
    char_img.write_bytes(b"char")
    scene_img.write_bytes(b"scene")
    (root / "cast.json").write_text(json.dumps(
        {"characters": [{"name": "王小明", "image": {"prompt": "p", "file": "images/character/王小明.png"}}]},
        ensure_ascii=False), encoding="utf-8")
    (root / "art.json").write_text(json.dumps(
        {"scenes": [{"id": "SC01", "image": {"prompt": "s", "file": "images/scene/SC01.png"}}]},
        ensure_ascii=False), encoding="utf-8")
    (root / "storyboard.json").write_text(json.dumps({
        "episodes": [{"ep": 1, "segments": [{"id": "EP01-S01", "sceneId": "SC01",
                                             "characters": ["王小明"],
                                             "cuts": [{"frame": "p1", "seconds": 4}]}]}],
    }, ensure_ascii=False), encoding="utf-8")
    return root


def test_grid_edit_refs_payload(tmp_path, fake):
    """宫格条目自动携带段级 refs（场景在前人物在后，顺序即服务端 Picture 编号）+ ratio 契约。"""
    root = _scene_project(tmp_path / "projects" / PROJ)
    r = imgqueue.run(root, "grid")
    assert r["ok"] == 1 and fake.calls == 1
    p = fake.payloads[0]
    assert p["ratio"] == "16:9"                              # 宫格 contact sheet 横版
    assert "width" not in p and "height" not in p            # 尺寸决定权在服务端档案
    assert [x["kind"] for x in p["refs"]] == ["scene", "character"]
    assert p["refs"][0]["name"] == "SC01" and p["refs"][1]["name"] == "王小明"
    assert Path(p["refs"][0]["file"]).is_file()              # 恒读 image.file 当前指针（绝对路径）
    assert "ADAPTIVE CINEMATIC STORYBOARD GRID" in p["prompt"]   # 全局模板拼进提示词
    assert "Panel 1" in p["prompt"]                          # panel 计划渲染进 INPUT（导演权威）
    seg = _read_json(root / "storyboard.json")["episodes"][0]["segments"][0]
    assert seg["gridImage"] == "images/grid/EP01-S01.png"


def test_grid_missing_ref_skipped(tmp_path, fake):
    """缺失设定图：ref 跳过（不回退文字、不编造），其余 refs 照常注入。"""
    root = _scene_project(tmp_path / "projects" / PROJ)
    (root / "images" / "scene" / "SC01.png").unlink()        # 场景图没了
    imgqueue.run(root, "grid")
    p = fake.payloads[0]
    assert [x["kind"] for x in p["refs"]] == ["character"]   # 只剩人物


def test_grid_seg_props_injected(tmp_path, fake):
    """道具自动注入（2026-11-30 定案）：seg.props 白名单声明 → 道具设定图按
    场景→人物→道具序注入；道具图缺失跳过不编造。"""
    root = _scene_project(tmp_path / "projects" / PROJ)
    prop_img = root / "images" / "prop" / "青铜剑.png"
    prop_img.parent.mkdir(parents=True, exist_ok=True)
    prop_img.write_bytes(b"prop")
    art_path = root / "art.json"
    art = _read_json(art_path)
    art["props"] = [{"id": "P01", "name": "青铜剑",
                     "image": {"prompt": "剑", "file": "images/prop/青铜剑.png"}}]
    art_path.write_text(json.dumps(art, ensure_ascii=False), encoding="utf-8")
    sb_path = root / "storyboard.json"
    sb = _read_json(sb_path)
    sb["episodes"][0]["segments"][0]["props"] = ["P01"]
    sb_path.write_text(json.dumps(sb, ensure_ascii=False), encoding="utf-8")
    imgqueue.run(root, "grid")
    p = fake.payloads[0]
    assert [x["kind"] for x in p["refs"]] == ["scene", "character", "prop"]
    assert p["refs"][2]["name"] == "青铜剑"


# ---------------------------------------------------------------- 8. 宫格规划（质量门 + 兜底）

def test_gridplan_program_fallback(tmp_path, fake):
    """无 LLM（provider=None）→ 程序兜底：cuts 直转 panels，source 诚实标注 program。"""
    from pipeline import gridplan
    root = _scene_project(tmp_path / "projects" / PROJ)
    r = gridplan.plan_grids(root, provider=None)
    assert r["ok"] is True and r["done"] == 1
    assert r["source_counts"] == {"program": 1}
    seg = _read_json(root / "storyboard.json")["episodes"][0]["segments"][0]
    plan = seg["gridPlan"]
    assert plan["source"] == "program"
    assert len(plan["panels"]) == 1
    assert plan["panels"][0]["t1"] == 4.0                    # cut.seconds 累计
    assert gridplan.state(_read_json(root / "storyboard.json"))["stale"] is False


def test_gridplan_stale_on_storyboard_change(tmp_path, fake):
    """分镜内容变更 → 段指纹失效 → state 报 stale（UI 提示重新规划）。"""
    from pipeline import gridplan
    root = _scene_project(tmp_path / "projects" / PROJ)
    gridplan.plan_grids(root, provider=None)
    sb_path = root / "storyboard.json"
    sb = _read_json(sb_path)
    sb["episodes"][0]["segments"][0]["cuts"][0]["frame"] = "改过剧情"
    sb_path.write_text(json.dumps(sb, ensure_ascii=False), encoding="utf-8")
    st = gridplan.state(_read_json(sb_path))
    assert st["stale"] is True and st["stale_count"] == 1


def test_gridplan_gates(tmp_path, fake):
    """三道质量门：时间回退/覆盖率不足/相邻同构图 各自能拦。"""
    from pipeline import gridplan
    seg = {"id": "S1", "characters": [], "props": [],
           "cuts": [{"frame": "a", "seconds": 10}]}
    good = [{"t0": 0, "t1": 10, "shot": "wide", "composition": "left third",
             "transition": "hard_cut", "action": "a", "characters": [], "props": []}]
    assert gridplan.run_gates(seg, good) == []
    # 时间回退 + 覆盖率不足（0→3 只盖 3/10s）
    bad = [{"t0": 5, "t1": 3, "shot": "wide", "composition": "a",
            "transition": "hard_cut", "action": "", "characters": [], "props": []}]
    errs = gridplan.run_gates(seg, bad)
    assert any("时长非法" in e for e in errs) and any("覆盖率" in e for e in errs)
    # 相邻同构图
    same = [dict(good[0]), dict(good[0], t0=10.1, t1=10.0, shot="wide",
                                composition="left third")]
    errs = gridplan.run_gates(seg, same)
    assert any("完全相同" in e for e in errs)


def test_gridplan_llm_retry_then_fallback(tmp_path, fake, monkeypatch):
    """LLM 输出不过质量门 → 带错误反馈重试一次 → 仍不过程序兜底（诚实 source=program）。"""
    from pipeline import gridplan
    root = _scene_project(tmp_path / "projects" / PROJ)
    calls = {"n": 0}

    def fake_complete(provider, system, user, **kw):
        calls["n"] += 1
        bad = {"panels": [{"t0": 0, "t1": 1, "shot": "wide", "composition": "a",
                           "transition": "hard_cut", "action": "x",
                           "characters": [], "props": []}]}   # 覆盖率严重不足
        return json.dumps(bad, ensure_ascii=False)

    monkeypatch.setattr(gridplan.llm_client, "complete_json", fake_complete)
    r = gridplan.plan_grids(root, provider={"max_tokens": 1024})
    assert calls["n"] == 2                                   # 首跑 + 带反馈重试
    assert r["source_counts"] == {"program": 1}              # 仍不过 → 程序兜底


def test_gridplan_plan_used_in_prompt(tmp_path, fake):
    """已规划段：出图提示词按 gridPlan panels 渲染（LLM 导演权威），不回落兜底。"""
    from pipeline import gridplan
    root = _scene_project(tmp_path / "projects" / PROJ)
    sb_path = root / "storyboard.json"
    sb = _read_json(sb_path)
    seg = sb["episodes"][0]["segments"][0]
    seg["gridPlan"] = {"ts": "t", "source": "llm",
                       "fingerprint": gridplan._seg_fingerprint(seg),
                       "panels": [{"t0": 0, "t1": 2.5, "shot": "extreme close-up",
                                   "action": "手部特写", "characters": ["王小明"],
                                   "props": [], "composition": "macro on hand",
                                   "transition": "continuous"},
                                  {"t0": 2.5, "t1": 4.0, "shot": "establishing wide",
                                   "action": "全景", "characters": [], "props": [],
                                   "composition": "centered",
                                   "transition": "hard_cut"}]}
    sb_path.write_text(json.dumps(sb, ensure_ascii=False), encoding="utf-8")
    imgqueue.run(root, "grid")
    p = fake.payloads[0]
    assert "extreme close-up" in p["prompt"] and "手部特写" in p["prompt"]
    assert "Panel 2" in p["prompt"]


# ---------------------------------------------------------------- 9. 道具出图（prop 通道）

def test_prop_generation(tmp_path, fake):
    """prop 通道：art.json props[] 出图 → 回填 props[].image.file，版本链与场景同构。"""
    root = tmp_path / "projects" / PROJ
    root.mkdir(parents=True)
    (root / "art.json").write_text(json.dumps({
        "scenes": [{"id": "S01", "image": {"prompt": "场景", "file": "images/scene/S01.png"}}],
        "props": [{"id": "P01", "image": {"prompt": "一把古剑"}},
                  {"id": "P02", "image": {"prompt": "一个茶壶", "file": "images/prop/P02.png"}}],
    }, ensure_ascii=False), encoding="utf-8")
    (root / "images" / "prop").mkdir(parents=True, exist_ok=True)
    (root / "images" / "prop" / "P02.png").write_bytes(b"x")
    # P01 无图 → 待生成；P02 已有图 → 断点续跑跳过
    r = imgqueue.run(root, "prop", count=2)
    assert r["total"] == 1 and r["ok"] == 1                # 只跑 P01
    assert fake.calls == 2 and len(fake.payloads) == 2     # ×2 版本
    assert fake.payloads[0]["ratio"] == "1:1"
    art = _read_json(root / "art.json")
    p01 = next(p for p in art["props"] if p["id"] == "P01")
    assert p01["image"]["file"] == "images/prop/P01_v2.png"   # file=最新一张
    assert len(p01["history"]) == 2                          # 版本链 append
    assert p01["history"][0]["file"] == "images/prop/P01_v1.png"


# ---------------------------------------------------------------- 10. 宫格单卡生成 + refs_missing 上报

def test_grid_only_id(tmp_path, fake):
    """单卡显式生成（only_id=段 id）只跑该段；已有图按重生成语义照常出。"""
    root = _scene_project(tmp_path / "projects" / PROJ)
    r = imgqueue.run(root, "grid")
    assert r["ok"] == 1 and r["results"][0]["id"] == "EP01-S01"
    r2 = imgqueue.run(root, "grid", only_id="EP01-S01")
    assert r2["ok"] == 1 and fake.calls == 2


def test_grid_refs_missing_reported(tmp_path, fake):
    """refs_missing 上报：期望引用但设定图缺失 → 结果条目如实列出（不静默）。"""
    root = _scene_project(tmp_path / "projects" / PROJ)
    (root / "images" / "scene" / "SC01.png").unlink()        # 场景图缺失
    (root / "images" / "character" / "王小明.png").unlink()   # 人物图也缺
    r = imgqueue.run(root, "grid")
    item = r["results"][0]
    assert item["ok"] == 1
    assert item.get("refs") == [] or "refs" not in item      # 无现存参考图
    assert sorted(item["refs_missing"]) == ["人物 王小明", "场景 SC01"]



# ---------------------------------------------------------------- 11. 重生成版本链（2026-11-30 用户反馈修复）

def test_regen_versions(project, fake):
    """重生成（已有图）→ _v{n} 递增命名 + history append——file=新版本文件
    （URL 变化不命中浏览器缓存），旧版本保留（与 UI「历史版本」承诺对齐）。"""
    r1 = imgqueue.run(project, "character", base=128)
    assert r1["results"][0]["file"] == "images/character/王小明.png"
    ch1 = _read_json(project / "cast.json")["characters"][0]
    assert "history" not in ch1 and "history" not in ch1.get("image", {})

    r2 = imgqueue.run(project, "character", base=128, only_id="王小明")
    item = r2["results"][0]
    assert item["ok"] and item["file"] == "images/character/王小明_v1.png"
    ch2 = _read_json(project / "cast.json")["characters"][0]
    assert ch2["image"]["file"] == "images/character/王小明_v1.png"
    assert len(ch2["history"]) == 1
    assert ch2["history"][0]["file"] == "images/character/王小明_v1.png"
    assert "seed" in ch2["history"][0] and "ts" in ch2["history"][0]

    r3 = imgqueue.run(project, "character", base=128, only_id="王小明")
    assert r3["results"][0]["file"] == "images/character/王小明_v2.png"
    ch3 = _read_json(project / "cast.json")["characters"][0]
    assert len(ch3["history"]) == 2


def test_regen_count_multi_no_overwrite(project, fake):
    """重生成 count=2 → v1/v2 编号接在已有版本链之后（不覆盖旧版本文件）。"""
    imgqueue.run(project, "character", base=128)                     # 基础图（无版本名）
    imgqueue.run(project, "character", base=128, only_id="王小明")    # v1
    r = imgqueue.run(project, "character", base=128, only_id="王小明", count=2)
    item = r["results"][0]
    assert item["file"] == "images/character/王小明_v3.png"
    ch = _read_json(project / "cast.json")["characters"][0]
    files = [h["file"] for h in ch["history"]]
    assert files == ["images/character/王小明_v1.png",
                     "images/character/王小明_v2.png",
                     "images/character/王小明_v3.png"]
