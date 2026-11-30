# -*- coding: utf-8 -*-
"""项目隔离 DDT 测试（用户定调：切换项目后端不能混乱）。

两个临时项目 A/B（各带最小 outline/cast/art 假产物），参数化断言互不串：
- /api/library/{pid}：A 只回 A 的数据、B 只回 B 的数据（+404/项目名守卫）
- imgqueue.collect：A/B 队列互不混；run 回填只写回各自项目的源 JSON，
  产物 copy 进各自项目 images/（服务边界 mock：ensure_service 换假客户端）
- job 表：job(A) 运行期间 job(B) 的 status/进度/结果互不污染

所有落盘都在 pytest tmp_path 里，不碰真实 projects/ 与 logs/jobs.json。
"""

import contextlib
import json
import sys
import threading
import time
import types
from pathlib import Path

import pytest

BACKEND = Path(__file__).resolve().parents[1]
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from fastapi.testclient import TestClient                                   # noqa: E402

import api                                                                  # noqa: E402
from media import media_service_supervisor as _sup                          # noqa: E402
from pipeline import imgqueue                                               # noqa: E402
from pipeline import novel                                                  # noqa: E402
from pipeline import compose as compose_mod                                 # noqa: E402
from robust import errors as wb_errors                                      # noqa: E402
from robust import jobs as wb_jobs                                          # noqa: E402

PROJ_A = "阿尔法项目"
PROJ_B = "贝塔项目"
BOTH = [PROJ_A, PROJ_B]

# 各项目的「指纹数据」：断言只回自己的，绝不混入对方的
CAST = {
    PROJ_A: [{"name": "王小明", "image": {"prompt": "A-prompt xiaoming"}},
             {"name": "赵铁柱", "image": {"prompt": "A-prompt tiezhu"}}],
    PROJ_B: [{"name": "李小红", "image": {"prompt": "B-prompt xiaohong"}}],
}
SCENES = {
    PROJ_A: [{"id": "S01", "name": "老宅", "image": {"prompt": "A-scene-S01"}},
             {"id": "S02", "name": "校门", "image": {"prompt": "A-scene-S02"}}],
    PROJ_B: [{"id": "S09", "name": "码头", "image": {"prompt": "B-scene-S09"}}],
}
PROPS = {
    PROJ_A: [{"id": "P01", "name": "怀表", "image": {"prompt": "A-prop-P01"}}],
    PROJ_B: [{"id": "P09", "name": "船桨", "image": {"prompt": "B-prop-P09"}}],
}
OUTLINE_CHARS = {
    PROJ_A: [{"id": "C01", "name": "王小明"}, {"id": "C02", "name": "赵铁柱"}],
    PROJ_B: [{"id": "C01", "name": "李小红"}],
}


def _other(pid: str) -> str:
    return PROJ_B if pid == PROJ_A else PROJ_A


def _write_json(path: Path, obj) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(obj, ensure_ascii=False, indent=1), encoding="utf-8")


# ---------------------------------------------------------------- fixtures

@pytest.fixture(autouse=True)
def _jobs_snapshot_isolation(tmp_path_factory):
    """job 快照指向 tmp：测试期间不碰真实 logs/jobs.json；并清空内存 job 表。

    _jobs/_order 是模块级全局，参数化用例之间残留会让「过滤本项目」断言被上一条
    用例的 job 污染（单跑通过、全跑失败的根因）。每个用例前后都清一次。
    """
    wb_jobs.JOBS_FILE = tmp_path_factory.mktemp("joblogs") / "jobs.json"
    with wb_jobs._lock:
        wb_jobs._jobs.clear()
        wb_jobs._order.clear()
    yield
    with wb_jobs._lock:
        wb_jobs._jobs.clear()
        wb_jobs._order.clear()


@pytest.fixture()
def iso(tmp_path, monkeypatch):
    """隔离工作区：projects/ 指向 tmp，绝不碰真实目录。"""
    projects_dir = tmp_path / "projects"
    projects_dir.mkdir(parents=True)
    monkeypatch.setattr(api, "PROJECTS_DIR", projects_dir)
    monkeypatch.setattr(novel, "PROJECTS_DIR", projects_dir)

    for pid in BOTH:
        root = projects_dir / pid
        root.mkdir(parents=True)
        _write_json(root / "cast.json", {"characters": CAST[pid]})
        _write_json(root / "art.json", {"scenes": SCENES[pid], "props": PROPS[pid]})
        _write_json(root / "outline.json", {"characters": OUTLINE_CHARS[pid]})
        _write_json(root / "script.json", {"source": pid, "episodes": [{"ep": 1, "scenes": []}]})

    with TestClient(api.app) as client:
        yield {"client": client, "projects_dir": projects_dir,
               "root": lambda pid: projects_dir / pid}


# ---------------------------------------------------------------- 1. 项目名守卫（DDT）

@pytest.mark.parametrize("bad", ["", ".", "..", "a/b", "a\\b", "a:b", "a*b", "a?b",
                                 "../escape", "proj/../../elsewhere"])
def test_pid_guard_rejects_traversal(bad):
    """项目名守卫：路径分隔符/.. 一律 CONFIG 拒绝（防串项目落盘/越权读写）。"""
    with pytest.raises(wb_errors.WorkbenchError) as ei:
        api._check_pid(bad)
    assert ei.value.code == "CONFIG"


@pytest.mark.parametrize("good", [PROJ_A, PROJ_B, "p-1", "p_1", "项目 3"])
def test_pid_guard_accepts_normal(good):
    assert api._check_pid(good) == good


# ---------------------------------------------------------------- 2. library/{pid} 隔离（DDT）

@pytest.mark.parametrize("pid", BOTH)
def test_library_returns_only_own_data(iso, pid):
    """library/{A} 只回 A 的数据、library/{B} 只回 B 的数据（互斥双向断言）。"""
    resp = iso["client"].get(f"/api/library/{pid}")
    assert resp.status_code == 200, resp.text
    d = resp.json()
    own_names = [c["name"] for c in CAST[pid]]
    other = _other(pid)
    other_names = [c["name"] for c in CAST[other]]

    assert [c["name"] for c in d["characters"]] == own_names
    assert [s["id"] for s in d["scenes"]] == [s["id"] for s in SCENES[pid]]
    assert [p["id"] for p in d["props"]] == [p["id"] for p in PROPS[pid]]
    # 反向断言：对方项目的任何指纹都不出现（人物名/场景名/提示词三重检查）
    blob = json.dumps(d, ensure_ascii=False)
    for n in other_names:
        assert n not in blob
    for s in SCENES[other]:
        assert s["name"] not in blob
    for c in CAST[other]:
        assert c["image"]["prompt"] not in blob


@pytest.mark.parametrize("pid", BOTH)
def test_library_id_mapping_uses_own_outline(iso, pid):
    """characters[].id 映射只来自本项目 outline.json（A 的 C01=王小明，B 的 C01=李小红）。"""
    d = iso["client"].get(f"/api/library/{pid}").json()
    by_name = {c["name"]: c["id"] for c in d["characters"]}
    expect = {c["name"]: c["id"] for c in OUTLINE_CHARS[pid]}
    assert by_name == expect


def test_library_missing_project_404(iso):
    assert iso["client"].get("/api/library/不存在的项目").status_code == 404


@pytest.mark.parametrize("bad_pid", ["../backend", "a/b"])
def test_library_traversal_rejected(iso, bad_pid):
    """越权 pid（路径穿越/带分隔符）进不了 library（守卫在业务前生效）。"""
    with pytest.raises(wb_errors.WorkbenchError):
        api.library_bundle(bad_pid)


@pytest.mark.parametrize("pid", BOTH)
def test_pipeline_status_only_own_files(iso, pid):
    """pipeline-status/{pid} 只看自己项目目录的产物文件（A/B 阶段状态互不影响）。"""
    for p in BOTH:                                   # 两个项目的假产物都清空，从零观察
        for f in ("outline.json", "cast.json", "art.json", "script.json"):
            (iso["root"](p) / f).unlink(missing_ok=True)
    st = iso["client"].get(f"/api/pipeline-status/{pid}").json()
    # 布尔键保留旧前端语义；detail/birth/episodes 是新富化契约（不要求精确五键相等）
    assert all(st[k] is False for k in ("outline", "characters", "art", "script", "storyboard"))
    assert st["detail"]["outline"]["detail"]["status"] == "pending"
    assert "birth" in st and "episodes" in st
    # 只给本项目放 outline.json → 只有它亮，对方不受影响
    (iso["root"](pid) / "outline.json").write_text("{}", encoding="utf-8")
    st = iso["client"].get(f"/api/pipeline-status/{pid}").json()
    assert st["outline"] is True and st["characters"] is False
    assert st["detail"]["outline"]["detail"]["status"] == "done"
    other_st = iso["client"].get(f"/api/pipeline-status/{_other(pid)}").json()
    assert other_st["outline"] is False
    assert other_st["detail"]["outline"]["detail"]["status"] == "pending"


# ---------------------------------------------------------------- 3. imgqueue collect/run 隔离（DDT）

@pytest.mark.parametrize("pid", BOTH)
@pytest.mark.parametrize("kind", ["character", "scene"])
def test_imgqueue_collect_isolation(iso, pid, kind):
    """collect(A) 与 collect(B) 互不混：队列项 id/prompt/源路径全来自本项目。"""
    root = iso["root"](pid)
    items = imgqueue.collect(root, kind)
    other = _other(pid)
    if kind == "character":
        own_ids = [c["name"] for c in CAST[pid]]
        other_ids = [c["name"] for c in CAST[other]]
        own_prompts = [c["image"]["prompt"] for c in CAST[pid]]
    else:
        own_ids = [s["id"] for s in SCENES[pid]]
        other_ids = [s["id"] for s in SCENES[other]]
        own_prompts = [s["image"]["prompt"] for s in SCENES[pid]]
    assert [it["id"] for it in items] == own_ids
    assert [it["prompt"] for it in items] == own_prompts
    for it in items:
        assert it["src_path"] == root / ("cast.json" if kind == "character" else "art.json")
        assert other not in str(it["src_path"])
    for oid in other_ids:
        assert oid not in [it["id"] for it in items]


class _FakeClient:
    """假图像服务客户端：不出图，落盘假产物并回绝对路径（imgqueue copy 回项目链路照跑）。"""

    def __init__(self, out_dir):
        self.prompts = []
        self.out_dir = Path(out_dir)

    def build_text_to_image(self, prompt, width=1024, height=1024, seed=None, **kw):
        return {"prompt": prompt}

    def execute(self, payload):
        self.prompts.append(payload.get("prompt"))
        p = self.out_dir / f"fake_{len(self.prompts)}.png"
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(b"fake-png")
        return {"status": "done", "artifact": {"file": str(p)}}

    def artifact_file(self, result):
        return Path(result["artifact"]["file"])


@pytest.mark.parametrize("pid", BOTH)
def test_imgqueue_run_backfills_own_project_only(iso, pid, monkeypatch):
    """run(A) 回填只写 A 的 cast.json/art.json，B 的源 JSON 一个字节都不动；
    产物文件落在 projects/<pid>/images/ 本项目目录（服务产物 copy 回项目的隔离契约）。"""
    root, other = iso["root"](pid), iso["root"](_other(pid))
    fake = _FakeClient(root.parent / "svc_out")
    monkeypatch.setattr(_sup, "ensure_service", lambda kind: fake)
    before_other = other.joinpath("cast.json").read_text(encoding="utf-8")

    r = imgqueue.run(root, "character", base=128)
    assert r["ok"] == len(CAST[pid]) and r["failed"] == 0
    # 回填落在本项目 cast.json，指向本项目 images/ 的相对路径
    cast = json.loads((root / "cast.json").read_text(encoding="utf-8"))
    for c in cast["characters"]:
        f = c["image"]["file"]
        assert f.startswith("images/character/")
        assert (root / f).is_file()                                # 产物文件在本项目目录内
    # 对方项目源 JSON 未被动过、对方项目 images/ 目录没有被写入
    assert other.joinpath("cast.json").read_text(encoding="utf-8") == before_other
    assert not other.joinpath("images").exists() or not any(other.joinpath("images").rglob("*.png"))


# ---------------------------------------------------------------- 4. job 表隔离（DDT）

@pytest.mark.parametrize("slow_pid", BOTH)
def test_job_status_isolation(slow_pid):
    """job(A) 运行期间 job(B) 的 status/进度/结果互不污染（双向参数化：谁慢都行）。"""
    fast_pid = _other(slow_pid)
    release = threading.Event()
    slow_started = threading.Event()

    def slow_fn():
        slow_started.set()
        release.wait(timeout=10)
        return {"stage": "script", "ok": True, "path": f"artifact-of-{slow_pid}"}

    def fast_fn():
        return {"stage": "outline", "ok": True, "path": f"artifact-of-{fast_pid}"}

    js = wb_jobs.submit("pipeline", slow_pid, slow_fn, stage="script")
    assert slow_started.wait(timeout=5), "慢 job 没起来"
    jf = wb_jobs.submit("pipeline", fast_pid, fast_fn, stage="outline")

    for _ in range(100):
        if wb_jobs.get(jf["jobId"])["status"] == "done":
            break
        time.sleep(0.05)
    assert wb_jobs.get(jf["jobId"])["status"] == "done"
    # B 完成不污染 A：A 仍是 running，进度字段还是自己的（不是 B 的终态/详情）
    running = wb_jobs.get(js["jobId"])
    assert running["status"] == "running"
    assert running["project"] == slow_pid
    assert fast_pid not in json.dumps(running, ensure_ascii=False)

    release.set()
    for _ in range(100):
        if wb_jobs.get(js["jobId"])["status"] == "done":
            break
        time.sleep(0.05)
    a, b = wb_jobs.get(js["jobId"]), wb_jobs.get(jf["jobId"])
    assert a["status"] == "done" and b["status"] == "done"
    assert a["project"] == slow_pid and b["project"] == fast_pid
    # 结果各归各：谁的结果里都不出现对方的产物路径
    assert f"artifact-of-{slow_pid}" in json.dumps(a["result"], ensure_ascii=False)
    assert f"artifact-of-{fast_pid}" not in json.dumps(a["result"], ensure_ascii=False)
    assert f"artifact-of-{fast_pid}" in json.dumps(b["result"], ensure_ascii=False)
    assert f"artifact-of-{slow_pid}" not in json.dumps(b["result"], ensure_ascii=False)


@pytest.mark.parametrize("pid", BOTH)
def test_jobs_list_filters_by_project(iso, pid):
    """GET /api/jobs?project={pid} 只回该项目的 job 行（每行都带 project 字段）。"""
    def fn():
        return {"ok": True, "path": f"artifact-of-{pid}"}
    j = wb_jobs.submit("compose", pid, fn)
    for _ in range(100):
        if wb_jobs.get(j["jobId"])["status"] == "done":
            break
        time.sleep(0.05)
    rows = iso["client"].get(f"/api/jobs?project={pid}").json()["jobs"]
    assert rows and all(r["project"] == pid for r in rows)
    other_rows = iso["client"].get(f"/api/jobs?project={_other(pid)}").json()["jobs"]
    assert all(r["project"] != pid for r in other_rows)


@pytest.mark.parametrize("pid", BOTH)
def test_compose_collects_only_own_segments(iso, pid):
    """compose.collect_segments 只收本项目 videos/ 的段（A/B 同名 ep01 段互不混）。"""
    root, other = iso["root"](pid), iso["root"](_other(pid))
    (root / "videos").mkdir(parents=True, exist_ok=True)
    (root / "videos" / f"ep01-shot-{pid}.mp4").write_bytes(b"fake")
    (other / "videos").mkdir(parents=True, exist_ok=True)
    (other / "videos" / f"ep01-shot-{_other(pid)}.mp4").write_bytes(b"fake")
    segs = compose_mod.collect_segments(root / "videos", 1)
    assert [s.name for s in segs] == [f"ep01-shot-{pid}.mp4"]




# ---------------------------------------------------------------- 7. 全局状态守卫

def test_storyboard_thinking_patch_is_scoped():
    """storyboard 长推理预算上下文只在本阶段作用域生效，进出必还原（不再全局外溢）。"""
    import llm.client as llm_client
    from pipeline import storyboard_fix
    orig_timeout = llm_client.DEFAULT_TIMEOUT
    with storyboard_fix.thinking_disabled():
        assert llm_client.DEFAULT_TIMEOUT >= 1500
    assert llm_client.DEFAULT_TIMEOUT == orig_timeout


def test_job_rows_always_carry_project():
    """job 表契约：submit 产出的 job 行必须带 project 字段（所有创建点的唯一入口）。"""
    j = wb_jobs.submit("imgqueue", PROJ_A, lambda: {"ok": True})
    row = wb_jobs.get(j["jobId"])
    assert row["project"] == PROJ_A and row["kind"] == "imgqueue"
