# -*- coding: utf-8 -*-
"""MiniMax H3 Director 导演包（*.mmxpack.zip）导出 TDD。

契约（插件 director/pack.py）：
- ASCII 路径；pack.json + shared_params/ + asset_groups/NN/；转换工具可不写 timeline.json
- 一个 group = 一个视频段（我们的 Segment）；frameCount 是时长权威（17k+5 帧格）
- Picture 编号与提示词同源：h3plan.seg_subject_slots（场景 Picture1，人物续排）
- 段级续接：第一段 false，其余 true；master continuityEnabled 由段数决定
"""

import json
import sys
import zipfile
from pathlib import Path

import pytest

BACKEND = Path(__file__).resolve().parents[1]
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from fastapi.testclient import TestClient                                   # noqa: E402

import api                                                                  # noqa: E402
from pipeline import exim                                                   # noqa: E402
from pipeline import mmxpack                                                # noqa: E402  (TDD red)
from robust import errors as wb_errors                                      # noqa: E402

PID = "导演包测试"


def _write_json(path: Path, obj) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(obj, ensure_ascii=False, indent=1), encoding="utf-8")


PROMPT_1 = """subject_definitions:
<Subject 1> the courtyard.
<Subject 2> Huo Tianlin.
summary: [reference generation] The target video shows <Subject 2> in <Subject 1>, following <Picture 1> and <Picture 2>.
retention_analysis:
<Subject 1> fully_preserved.
detailed_description:
[Shot 1] Medium shot — Huo Tianlin turns and looks up.
overall_soundscape: Quiet courtyard wind.
non_diegetic_music: N/A
"""


@pytest.fixture
def proj(tmp_path, monkeypatch):
    root = tmp_path / "projects" / PID
    (root / "images" / "character").mkdir(parents=True)
    (root / "images" / "scene").mkdir(parents=True)
    _write_json(root / "project.json", {"aspect": "9:16", "tier": "low", "maxShotSeconds": 15})
    _write_json(root / "outline.json", {"characters": [
        {"id": "C01", "name": "霍天麟"}, {"id": "C02", "name": "夜神璃"}]})
    _write_json(root / "cast.json", {"characters": [
        {"name": "霍天麟", "image": {"file": "images/character/霍天麟.png"}},
        {"name": "夜神璃", "image": {"file": "images/character/ye.png"}}]})
    _write_json(root / "art.json", {"scenes": [
        {"id": "S01", "image": {"file": "images/scene/S01.png"}}]})
    (root / "images" / "character" / "霍天麟.png").write_bytes(b"char-huo")
    (root / "images" / "character" / "ye.png").write_bytes(b"char-ye")
    (root / "images" / "scene" / "S01.png").write_bytes(b"scene-01")
    _write_json(root / "storyboard.json", {"episodes": [{"ep": 1, "segments": [
        {"id": "E01-01", "sceneId": "S01", "characters": ["C01", "C02"],
         "cuts": [{"seconds": 3, "size": "medium", "camera": "Static Shot"},
                  {"seconds": 4, "size": "close", "camera": "Push In"}],
         "h3Prompt": PROMPT_1},
        {"id": "E01-02", "characters": ["C01"],
         "cuts": [{"seconds": 5, "size": "wide", "camera": "Static Shot"}],
         "h3Prompt": "demo"},
    ]}]})
    _write_json(root / "h3-prompt.json", {"shots": [
        {"shotId": "E01-02", "prompt": "EDITED PROMPT FROM h3-prompt.json", "edited": True}]})
    monkeypatch.setattr(exim, "PROJECTS_DIR", tmp_path / "projects")
    return {"root": root, "tmp": tmp_path}


def _entries(proj, name="pack.zip"):
    zp = mmxpack.export_mmxpack(PID, out_path=proj["tmp"] / name)
    with zipfile.ZipFile(zp) as zf:
        return zf.namelist(), zp


def test_pack_layout_ascii_and_meta(proj):
    names, zp = _entries(proj)
    for n in names:
        assert all(ord(ch) < 128 for ch in n), n
    assert "pack.json" in names
    assert "shared_params/shared_params.json" in names
    assert "asset_groups/01/group.json" in names
    assert "asset_groups/02/group.json" in names
    assert "timeline.json" not in names          # 转换工具路线：不手写 timeline

    with zipfile.ZipFile(zp) as zf:
        pack = json.loads(zf.read("pack.json"))
    assert pack["format"] == "minimax-h3-director-pack"
    assert pack["formatVersion"] == 1
    assert pack["taskType"] == "r2v"
    assert pack["widgets"]["task_type"] == "r2v"
    out = pack["output"]
    assert (out["width"], out["height"]) == (480, 864)   # 出生设定 9:16
    assert out["frameRate"] == 24
    assert out["continuityEnabled"] is True
    assert out["continuityOverlapFrames"] == 22

    with zipfile.ZipFile(zp) as zf:
        shared = json.loads(zf.read("shared_params/shared_params.json"))
    assert shared["commonEnabled"] is False
    assert shared["refs"] == []


def test_group_fields_slots_and_prompt_precedence(proj):
    _, zp = _entries(proj)
    with zipfile.ZipFile(zp) as zf:
        g1 = json.loads(zf.read("asset_groups/01/group.json"))
        g2 = json.loads(zf.read("asset_groups/02/group.json"))
        media = {n: zf.read(n) for n in (
            "asset_groups/01/Picture1.png", "asset_groups/01/Picture2.png",
            "asset_groups/01/Picture3.png")}
    assert g1["id"] == "E01-01"
    assert g1["taskType"] == "r2v"
    assert g1["continuityFromPrev"] is False
    assert g1["frameCount"] == mmxpack._align_frames(7)
    assert g1["length"] == g1["frameCount"]
    assert g1["frameCount"] % 17 == 5
    assert g1["durationSec"] == 7
    assert "<Picture 1>" in g1["prompt"]

    refs = g1["refs"]
    assert [r["index"] for r in refs] == [0, 1, 2]
    assert [Path(r["imageFile"]).name for r in refs] == ["Picture1.png", "Picture2.png", "Picture3.png"]
    assert media["asset_groups/01/Picture1.png"] == b"scene-01"
    assert media["asset_groups/01/Picture2.png"] == b"char-huo"   # 中文源文件名 → ASCII 槽位名
    assert media["asset_groups/01/Picture3.png"] == b"char-ye"

    assert g2["id"] == "E01-02"
    assert g2["continuityFromPrev"] is True
    assert g2["prompt"] == "EDITED PROMPT FROM h3-prompt.json"       # edited 版优先于 seg.h3Prompt
    assert [r["index"] for r in g2["refs"]] == [0]                  # 无场景图：人物从 Picture1 起


def test_fallback_prompt_when_no_generated_prompt(proj):
    (proj["root"] / "h3-prompt.json").unlink()
    _, zp = _entries(proj, "fallback.zip")
    with zipfile.ZipFile(zp) as zf:
        g2 = json.loads(zf.read("asset_groups/02/group.json"))
    assert "subject_definitions:" in g2["prompt"]
    assert "detailed_description:" in g2["prompt"]
    assert "<Picture 1>" in g2["prompt"]
    assert "demo" not in g2["prompt"]


def test_missing_storyboard_fails_loudly(proj):
    (proj["root"] / "storyboard.json").unlink()
    with pytest.raises(wb_errors.WorkbenchError) as ei:
        mmxpack.export_mmxpack(PID, out_path=proj["tmp"] / "bad.zip")
    assert ei.value.code == "FILE"


def test_api_download(proj, monkeypatch):
    monkeypatch.setattr(api, "PROJECTS_DIR", exim.PROJECTS_DIR)
    r = TestClient(api.app).get(f"/api/mmxpack/{PID}")
    assert r.status_code == 200
    assert "attachment" in r.headers.get("content-disposition", "")
    assert "mmxpack.zip" in r.headers.get("content-disposition", "")
    assert zipfile.is_zipfile(__import__("io").BytesIO(r.content))
