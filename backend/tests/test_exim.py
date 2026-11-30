# -*- coding: utf-8 -*-
"""外部物料往返（pipeline.exim）TDD 测试。

场景：网页展示提示词和 JSON → 用户在外部模型生成全部物料 → 导入一段完整 JSON 回来。

- A  export 包含全部契约断言：version/project 出生设定/outline/characters(image.prompt+file)/
     art(scenes+props)/script/storyboard(cut.frame)/voice_manifest/pending 待生成清单
- B  import 回填 file 断言：角色/场景/道具 image.file、分镜段 gridImage、配音行 file 落到磁盘契约
- C  base64 物料断言：解码写入 projects/<pid>/imports/<类型>/，引用指向它
- D  白名单拒绝断言：伪造字段（prompt/importance/persona/outline/script/出生设定）一律忽略不落盘
- E  引用校验断言：缺文件 / 绝对路径 / .. 越权 / 对不上号 → FILE 拒收且原子不写盘
- F  schema 校验拒绝断言：cast_override 内容改动未过质量门 → GATE_FAIL，磁盘契约不动
- G  内容覆盖等价快速路径：剥离引用字段后与磁盘一致 → 不跑门，引用照常并入
- H  版本/pid 守卫 + API 端点：GET /api/export 下载附件、POST /api/import 回填与拒收

所有落盘都在 pytest tmp_path 里，不碰真实 projects/（iso fixture 与 test_project_isolation 同款）。
"""

import base64
import json
import sys
from pathlib import Path

import pytest

BACKEND = Path(__file__).resolve().parents[1]
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from fastapi.testclient import TestClient                                   # noqa: E402

import api                                                                  # noqa: E402
from pipeline import exim                                                   # noqa: E402
from pipeline import novel                                                  # noqa: E402
from robust import errors as wb_errors                                      # noqa: E402

PID = "往返测试项目"

BOOK = ("《断桥》\n\n第一回 借伞\n\n西湖的雨说下就下。白素贞撑着一把油纸伞站在断桥中央。\n"
        "许仙抱着一把刚买的书上了桥，脚下一滑，书散了一地。白素贞俯身帮他拾起。\n"
        "「多谢姑娘。」许仙拱手，耳根发红。\n")

PNG_MAGIC = b"\x89PNG\r\n\x1a\n" + b"fake-image-bytes"


def _write_json(path: Path, obj) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(obj, ensure_ascii=False, indent=1), encoding="utf-8")


def _read_json(path: Path):
    return json.loads(path.read_text(encoding="utf-8"))


def _outline() -> dict:
    return {
        "source": "断桥", "lang": "zh",
        "params": {"episodes": 1, "minutesPerEpisode": 3, "genre": "短剧", "adaptMode": "忠实"},
        "characters": [{"id": "C01", "name": "白素贞", "role": "女主", "tier": "lead",
                        "arc": "从妖到人", "from": ["原著"]},
                       {"id": "C02", "name": "许仙", "role": "男主", "tier": "lead",
                        "arc": "从懦弱到担当", "from": ["原著"]}],
        "scenes": [{"id": "S01", "name": "断桥", "primary": True}],
        "props": [{"id": "P01", "name": "油纸伞", "function": "定情信物"}],
        "beats": [{"id": "B01", "type": "定情", "weight": "major", "episode": 1,
                   "setup": "借伞", "payoff": "还伞之约"}],
        "episodes": [{"ep": 1, "synopsis": "雨中断桥借伞，两人定情。", "hook": "伞下初遇",
                      "suspense": "这一身躲不过了", "sceneIds": ["S01"],
                      "characterIds": ["C01", "C02"], "propIds": ["P01"],
                      "crowdPlan": "两人同框，无群演", "warnings": []}],
    }


def _cast() -> dict:
    return {
        "source": PID, "lang": "zh", "summary": "断桥借伞定情。",
        "characters": [
            {"name": "白素贞", "aliases": [], "importance": "protagonist", "oneLiner": "报恩的蛇妖",
             "persona": {"gender": "女", "ageRange": "青年", "identity": "蛇妖",
                         "appearance": "白裙油纸伞", "personality": ["温柔"], "temperament": "温婉",
                         "motivation": "报恩", "arc": "从妖到人",
                         "relationships": [{"name": "许仙", "relation": "恋人"}],
                         "evidence": ["白素贞撑着一把油纸伞站在断桥中央"]},
             "image": {"prompt": "elegant woman in white dress with oil-paper umbrella, ink wash style",
                       "promptLocal": "白裙女子油纸伞", "negativePrompt": "text, watermark",
                       "tags": ["ink-wash"]},
             "voice": {"timbre": "柔", "pitch": "中", "pace": "缓", "accent": "江南",
                       "emotion": "温", "referenceHint": "soft female voice",
                       "prompt": "soft gentle voice, warm and unhurried tone"}},
            {"name": "许仙", "aliases": [], "importance": "major", "oneLiner": "药铺学徒",
             "persona": {"gender": "男", "ageRange": "青年", "identity": "学徒",
                         "appearance": "青衫书生", "personality": ["腼腆"], "temperament": "温和",
                         "motivation": "读书", "arc": "从凡人到担当",
                         "relationships": [{"name": "白素贞", "relation": "恋人"}],
                         "evidence": ["许仙抱着一把刚买的书上了桥"]},
             "image": {"prompt": "young scholar in blue robe holding books, ink wash style",
                       "promptLocal": "青衫书生", "negativePrompt": "text",
                       "tags": ["ink-wash"]},
             "voice": {"timbre": "清", "pitch": "中", "pace": "缓", "accent": "无",
                       "emotion": "腼腆", "referenceHint": "soft male voice",
                       "prompt": "gentle youthful male voice"}},
        ],
    }


def _art() -> dict:
    return {
        "source": PID, "dynasty": "南宋", "lang": "zh",
        "scenes": [{"id": "S01", "name": "断桥", "primary": True, "summary": "定情之地",
                    "anchors": [{"name": "桥心", "desc": "湖面石桥中央"}],
                    "lighting": [{"state": "白天", "prompt": "soft rainy daylight"}],
                    "image": {"prompt": "stone bridge over west lake in rain, ink wash style",
                              "negativePrompt": "people, text"},
                    "usage": {"episodes": [1], "beats": []}}],
        "props": [{"id": "P01", "name": "油纸伞", "scale": "手持级", "summary": "定情信物",
                   "anchors": [{"name": "伞面", "desc": "油纸伞面"}],
                   "relatedScenes": ["S01"],
                   "image": {"prompt": "oil-paper umbrella on wet stone, ink wash style"},
                   "usage": {"episodes": [1], "beats": []}}],
    }


def _script() -> dict:
    return {"source": PID, "lang": "zh",
            "params": {"charsPerSecond": 4.5, "actionSeconds": 2.5, "tolerance": 0.15,
                       "maxLineChars": 35},
            "episodes": [{"ep": 1, "targetSeconds": 180, "hook": "雨中断桥", "cliff": "伞没还",
                          "beatsClaimed": [], "hookBeat": [1, 1],
                          "scenes": [{"sceneId": "S01", "characters": ["C01", "C02"],
                                      "flow": [{"action": "雨落断桥，白衣女子撑伞立于桥心"},
                                               {"speaker": "C02", "line": "多谢姑娘"}]}]}]}


def _storyboard() -> dict:
    return {"source": PID, "aspectRatio": "9:16", "promptLang": "zh",
            "params": {"maxSegmentSeconds": 15, "minCutSeconds": 2, "maxCutSeconds": 5},
            "episodes": [{"ep": 1, "segments": [
                {"id": "E01-01", "sceneIndex": 1, "blocking": "白素贞桥心居中，许仙桥头东侧",
                 "soundscape": "雨声、湖面水声", "music": "", "h3Prompt": "For the target video, at 0.00 seconds",
                 "cuts": [
                     {"beats": [1], "seconds": 3.0, "size": "wide", "camera": "Static Shot",
                      "characters": ["C01"], "props": ["P01"],
                      "frame": "全景·雨中断桥，白衣女子撑伞立于桥心，青衫书生在桥头拾书"},
                     {"beats": [2], "seconds": 2.5, "size": "medium", "camera": "Push In",
                      "characters": ["C02"],
                      "frame": "中景·书生抱着拾起的书抬头，看向来人"}]}]}]}


def _manifest() -> dict:
    return {"episodes": [{"ep": 1, "lines": [
        {"idx": "E01-L0001", "speaker": "C02", "line": "多谢姑娘",
         "voice": "zh-CN-YunjianNeural", "file": None, "seconds": 0.0}]}]}


def _voiceplan() -> dict:
    return {"source": PID, "episodes": [{"ep": 1, "lines": [
        {"idx": "E01-L0001", "sceneId": "S01", "speaker": "C02", "line": "多谢姑娘",
         "voice": "zh-CN-YunjianNeural"}]}]}


@pytest.fixture()
def proj(tmp_path, monkeypatch):
    """tmp 全契约假项目：outline/cast/art/script/storyboard/voiceplan/manifest 齐备，全部待生成。"""
    projects_dir = tmp_path / "projects"
    projects_dir.mkdir(parents=True)
    monkeypatch.setattr(novel, "PROJECTS_DIR", projects_dir)
    monkeypatch.setattr(api, "PROJECTS_DIR", projects_dir)
    from pipeline import exim as _exim
    monkeypatch.setattr(_exim, "PROJECTS_DIR", projects_dir)
    root = projects_dir / PID
    root.mkdir()
    (root / "book.txt").write_text(BOOK, encoding="utf-8")
    _write_json(root / "project.json", {"aspect": "9:16", "tier": "low", "maxShotSeconds": 15})
    _write_json(root / "outline.json", _outline())
    _write_json(root / "cast.json", _cast())
    _write_json(root / "art.json", _art())
    _write_json(root / "script.json", _script())
    _write_json(root / "storyboard.json", _storyboard())
    _write_json(root / "voice" / "voiceplan.json", _voiceplan())
    _write_json(root / "voice" / "manifest.json", _manifest())
    return root


def _touch(root: Path, rel: str) -> Path:
    p = root / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(b"x")
    return p


def _import_bundle(root: Path, bundle: dict) -> dict:
    """绕过 API 直接调 exim（novel.PROJECTS_DIR 已被 fixture 指到 tmp）。"""
    return exim.import_bundle(PID, bundle)


# ---------------------------------------------------------------- A 导出全契约

def test_a_export_bundle_contains_all_contracts(proj):
    b = exim.export_bundle(PID)
    assert b["version"] == exim.BUNDLE_VERSION == 1
    assert b["project"] == {"pid": PID, "aspect": "9:16", "tier": "low", "maxShotSeconds": 15}
    assert b["outline"] == _outline()
    assert b["script"] == _script()
    assert b["storyboard"] == _storyboard()
    assert b["voice_manifest"] == _manifest()
    assert b["art"] == _art()
    # 角色含 image.prompt+file（未生成 → file 缺失）
    chars = b["characters"]
    assert [c["name"] for c in chars] == ["白素贞", "许仙"]
    assert chars[0]["image"]["prompt"].startswith("elegant woman in white")
    assert not chars[0]["image"].get("file")
    # pending 待生成清单：2 角色 + 1 场景 + 1 道具 + 1 宫格（段级，关键帧退役）+ 1 配音
    kinds = [(p["type"], p["id"], p.get("ratio")) for p in b["pending"]]
    assert ("character", "白素贞", "2:3") in kinds and ("character", "许仙", "2:3") in kinds
    assert ("scene", "S01", "16:9") in kinds and ("prop", "P01", "1:1") in kinds
    assert ("grid", "E01-01", "16:9") in kinds
    assert ("voice", "E01-L0001", None) in kinds
    assert len(b["pending"]) == 6
    # pending 带导演摘要与回填位置指引（宫格提示词由全局模板+分镜内容在生成端组装）
    grid_p = next(p for p in b["pending"] if p["type"] == "grid")
    assert grid_p["prompt"].startswith("全景·") and grid_p["slot"] == "storyboard segments[].gridImage"
    voice_p = next(p for p in b["pending"] if p["type"] == "voice")
    assert voice_p["text"] == "多谢姑娘"


def test_a_export_pending_skips_generated(proj):
    _touch(proj, "images/character/白素贞.png")
    _write_json(proj / "cast.json", _cast())   # 回填 file 后重新导出
    cast = _read_json(proj / "cast.json")
    cast["characters"][0]["image"]["file"] = "images/character/白素贞.png"
    _write_json(proj / "cast.json", cast)
    b = exim.export_bundle(PID)
    ids = [(p["type"], p["id"]) for p in b["pending"]]
    assert ("character", "白素贞") not in ids       # 已补齐 → 不再进 pending
    assert ("character", "许仙") in ids


def test_a_export_sparse_project(proj):
    """契约缺失的项目也能导出：缺的契约给 null、art 给空对象、characters 给空数组。"""
    for name in ("outline.json", "cast.json", "art.json", "script.json",
                 "storyboard.json", "voice/manifest.json", "voice/voiceplan.json"):
        (proj / name).unlink()
    b = exim.export_bundle(PID)
    assert b["outline"] is None and b["script"] is None
    assert b["art"] == {}                     # art 契约以空对象导出（zip 内 bundle.json 形状）
    assert b["storyboard"] is None and b["voice_manifest"] is None
    assert b["characters"] == [] and b["pending"] == []


# ---------------------------------------------------------------- B 回填 file

def test_b_import_backfills_file_references(proj):
    _touch(proj, "images/character/白素贞.png")
    _touch(proj, "images/scene/S01.png")
    _touch(proj, "images/prop/P01.png")
    _touch(proj, "images/frame/E01-01-c00.png")
    _touch(proj, "voice/ep01/E01-L0001.mp3")
    bundle = {
        "version": 1, "project": {"pid": PID},
        "characters": [{"name": "白素贞", "image": {"file": "images\\character\\白素贞.png"}}],
        "art": {"scenes": [{"id": "S01", "image": {"file": "images/scene/S01.png"}}],
                "props": [{"id": "P01", "image": {"file": "images/prop/P01.png"}}]},
        "storyboard": {"episodes": [{"ep": 1, "segments": [{"id": "E01-01",
            "gridImage": "images/frame/E01-01-c00.png",
            "cuts": [{"frame": "全景·雨中断桥"}, {"frame": "中景·书生"}]}]}]},
        "voice_manifest": {"episodes": [{"ep": 1, "lines": [
            {"idx": "E01-L0001", "file": "voice/ep01/E01-L0001.mp3"}]}]},
    }
    stats = _import_bundle(proj, bundle)
    assert stats["ok"] is True
    assert stats["applied"] == {"characters": 1, "scenes": 1, "props": 1, "grids": 1,
                                "voice_lines": 1}
    assert stats["overrides"] == {"cast": False, "art": False, "storyboard": False}
    assert stats["gates_run"] == [] and stats["files_written"] == []
    # 磁盘契约被回填（反斜杠路径归一为项目内 posix 相对路径）
    cast = _read_json(proj / "cast.json")
    assert cast["characters"][0]["image"]["file"] == "images/character/白素贞.png"
    assert cast["characters"][1]["image"].get("file") in (None, "")      # 未导入项不动
    art = _read_json(proj / "art.json")
    assert art["scenes"][0]["image"]["file"] == "images/scene/S01.png"
    assert art["props"][0]["image"]["file"] == "images/prop/P01.png"
    sb = _read_json(proj / "storyboard.json")
    assert sb["episodes"][0]["segments"][0]["gridImage"] == "images/frame/E01-01-c00.png"
    mf = _read_json(proj / "voice" / "manifest.json")
    ln = mf["episodes"][0]["lines"][0]
    assert ln["file"] == "voice/ep01/E01-L0001.mp3"
    assert ln["seconds"] == 0.0                                          # 本机 ffprobe 重测（空文件 → 0）
    assert ln["line"] == "多谢姑娘" and ln["voice"] == "zh-CN-YunjianNeural"
    # pending 随之消失：导出不再给已回填项
    b = exim.export_bundle(PID)
    assert ("character", "白素贞") not in [(p["type"], p["id"]) for p in b["pending"]]


def test_b_import_matches_by_outline_id(proj):
    """characters 条目用 C 编号也能对号（outline id → name 映射）。"""
    _touch(proj, "images/character/许仙.png")
    stats = _import_bundle(proj, {"version": 1,
                                  "characters": [{"id": "C02", "image": {"file": "images/character/许仙.png"}}]})
    assert stats["applied"]["characters"] == 1
    cast = _read_json(proj / "cast.json")
    assert cast["characters"][1]["image"]["file"] == "images/character/许仙.png"


def test_b_import_idempotent_same_reference(proj):
    _touch(proj, "images/character/白素贞.png")
    bundle = {"version": 1, "characters": [{"name": "白素贞", "image": {"file": "images/character/白素贞.png"}}]}
    assert _import_bundle(proj, bundle)["applied"]["characters"] == 1
    before = _read_json(proj / "cast.json")
    again = _import_bundle(proj, bundle)
    assert again["applied"]["characters"] == 0                           # 同一引用 → 幂等跳过
    assert _read_json(proj / "cast.json") == before


# ---------------------------------------------------------------- C base64 物料

def test_c_import_base64_writes_imports_dir(proj):
    bundle = {"version": 1, "characters": [
        {"name": "白素贞", "image": {"data": base64.b64encode(PNG_MAGIC).decode()}}]}
    stats = _import_bundle(proj, bundle)
    assert stats["applied"]["characters"] == 1
    assert stats["files_written"] == ["imports/character/白素贞.png"]
    f = proj / "imports" / "character" / "白素贞.png"
    assert f.is_file() and f.read_bytes() == PNG_MAGIC                   # 魔数嗅探 → .png
    cast = _read_json(proj / "cast.json")
    assert cast["characters"][0]["image"]["file"] == "imports/character/白素贞.png"


def test_c_import_base64_voice_sniffs_mp3(proj):
    raw = b"ID3" + b"\x00" * 32 + b"fake-audio"
    bundle = {"version": 1, "voice_manifest": {"episodes": [{"ep": 1, "lines": [
        {"idx": "E01-L0001", "data": base64.b64encode(raw).decode()}]}]}}
    stats = _import_bundle(proj, bundle)
    assert stats["applied"]["voice_lines"] == 1
    f = proj / "imports" / "voice" / "E01-L0001.mp3"
    assert f.is_file() and f.read_bytes() == raw
    mf = _read_json(proj / "voice" / "manifest.json")
    ln = mf["episodes"][0]["lines"][0]
    assert ln["file"] == "imports/voice/E01-L0001.mp3" and ln["seconds"] == 0.0


def test_c_import_bad_base64_rejected(proj):
    bundle = {"version": 1, "characters": [{"name": "白素贞", "image": {"data": "!!!not-base64!!!"}}]}
    with pytest.raises(wb_errors.WorkbenchError) as ei:
        _import_bundle(proj, bundle)
    assert ei.value.code == "FILE"
    assert "base64" in ei.value.detail
    assert _read_json(proj / "cast.json") == _cast()                     # 原子：未写盘


# ---------------------------------------------------------------- D 白名单拒绝

def test_d_import_whitelist_ignores_forged_fields(proj):
    _touch(proj, "images/character/白素贞.png")
    _touch(proj, "images/scene/S01.png")
    _touch(proj, "voice/ep01/E01-L0001.mp3")
    bundle = {
        "version": 1,
        # 伪造出生设定：外部数据不覆盖门内权威字段（project.json 出生即定死）
        "project": {"pid": PID, "aspect": "16:9", "tier": "hd", "maxShotSeconds": 30},
        # outline / script 是门内权威契约：根本没有导入路径，伪造必被忽略
        "outline": {"characters": [{"id": "C99", "name": "黑客"}]},
        "script": {"episodes": "HACKED"},
        "pending": [{"type": "character", "id": "白素贞", "prompt": "HACKED"}],
        "characters": [{"name": "白素贞", "importance": "minor", "oneLiner": "HACKED",
                        "persona": {"gender": "男", "appearance": "HACKED",
                                    "evidence": ["HACKED"]},
                        "image": {"prompt": "HACKED PROMPT", "promptLocal": "HACKED",
                                  "negativePrompt": "HACKED", "tags": ["hack"],
                                  "file": "images/character/白素贞.png"}}],
        "art": {"scenes": [{"id": "S01", "name": "HACKED", "summary": "HACKED",
                            "anchors": [{"name": "H", "desc": "H"}],
                            "image": {"file": "images/scene/S01.png", "prompt": "HACKED"}}],
                "props": []},
        "voice_manifest": {"episodes": [{"ep": 1, "lines": [
            {"idx": "E01-L0001", "line": "HACKED", "voice": "HACKED", "speaker": "C01",
             "seconds": 99.0, "file": "voice/ep01/E01-L0001.mp3"}]}]},
    }
    stats = _import_bundle(proj, bundle)
    assert stats["applied"]["characters"] == 1 and stats["applied"]["scenes"] == 1
    # 伪造字段全部被拒：只有白名单引用字段落了盘
    cast = _read_json(proj / "cast.json")
    ch0 = cast["characters"][0]
    assert ch0["importance"] == "protagonist" and ch0["oneLiner"] == "报恩的蛇妖"
    assert ch0["persona"]["gender"] == "女" and ch0["persona"]["appearance"] == "白裙油纸伞"
    assert ch0["image"]["prompt"].startswith("elegant woman in white")   # prompt 未被覆盖
    assert ch0["image"]["negativePrompt"] == "text, watermark"
    assert ch0["image"]["file"] == "images/character/白素贞.png"          # 唯一落盘的就是引用
    art = _read_json(proj / "art.json")
    assert art["scenes"][0]["name"] == "断桥" and art["scenes"][0]["summary"] == "定情之地"
    assert art["scenes"][0]["image"]["file"] == "images/scene/S01.png"
    mf = _read_json(proj / "voice" / "manifest.json")
    ln = mf["episodes"][0]["lines"][0]
    assert ln["line"] == "多谢姑娘" and ln["voice"] == "zh-CN-YunjianNeural"
    assert ln["seconds"] == 0.0 and ln["file"] == "voice/ep01/E01-L0001.mp3"  # seconds 本机重测
    # 出生设定/outline/script 磁盘内容原封不动
    assert _read_json(proj / "project.json") == {"aspect": "9:16", "tier": "low",
                                                 "maxShotSeconds": 15}
    assert _read_json(proj / "outline.json") == _outline()
    assert _read_json(proj / "script.json") == _script()


# ---------------------------------------------------------------- E 引用校验

def test_e_import_missing_file_rejected_atomically(proj):
    bundle = {"version": 1, "characters": [
        {"name": "白素贞", "image": {"file": "images/character/不存在.png"}}]}
    with pytest.raises(wb_errors.WorkbenchError) as ei:
        _import_bundle(proj, bundle)
    assert ei.value.code == "FILE" and "不存在" in ei.value.detail
    assert _read_json(proj / "cast.json") == _cast()                     # 原子：一个都没写


def test_e_import_rejects_path_escape(proj):
    for bad in ["../../escape.png", "/abs/path.png", "C:\\evil.png", "images/../../x.png"]:
        bundle = {"version": 1, "characters": [{"name": "白素贞", "image": {"file": bad}}]}
        with pytest.raises(wb_errors.WorkbenchError) as ei:
            _import_bundle(proj, bundle)
        assert ei.value.code == "FILE"
    assert _read_json(proj / "cast.json") == _cast()


def test_e_import_rejects_unknown_targets(proj):
    _touch(proj, "images/scene/S99.png")
    bundle = {"version": 1,
              "characters": [{"name": "不存在的角色", "image": {"file": "images/scene/S99.png"}}],
              "art": {"scenes": [{"id": "S99", "image": {"file": "images/scene/S99.png"}}]}}
    with pytest.raises(wb_errors.WorkbenchError) as ei:
        _import_bundle(proj, bundle)
    assert ei.value.code == "FILE"
    detail = ei.value.detail
    assert "不存在的角色" in detail and "S99" in detail
    assert _read_json(proj / "cast.json") == _cast()
    assert _read_json(proj / "art.json") == _art()


# ---------------------------------------------------------------- F schema 校验拒绝

def test_f_import_override_gate_rejects_content(proj):
    """cast_override 内容改动必须过质量门：伪造改动被 GATE_FAIL 拒收，磁盘契约不动。"""
    bad_cast = _cast()
    bad_cast["characters"][0]["oneLiner"] = "被外部改过的一句话"
    bad_cast["characters"][0]["persona"]["evidence"] = ["编造的原文引文"]
    bundle = {"version": 1, "cast_override": bad_cast}
    with pytest.raises(wb_errors.WorkbenchError) as ei:
        _import_bundle(proj, bundle)
    assert ei.value.code == "GATE_FAIL"
    assert "cast_override" in ei.value.detail
    assert _read_json(proj / "cast.json") == _cast()                     # 门内权威契约未被覆盖


def test_f_import_override_gate_rejects_art(proj):
    """art_override 同样要过 art 质量门（锚点/光照/提示词契约）。"""
    bad_art = _art()
    bad_art["scenes"][0]["anchors"] = []                                # 违规：锚点清空
    bundle = {"version": 1, "art_override": bad_art}
    with pytest.raises(wb_errors.WorkbenchError) as ei:
        _import_bundle(proj, bundle)
    assert ei.value.code == "GATE_FAIL"
    assert _read_json(proj / "art.json") == _art()


def test_f_import_override_fastpath_skips_gate_when_content_unchanged(proj):
    """strip 引用字段后与磁盘一致 → 内容没变不折腾质量门，引用照常并入。"""
    _touch(proj, "images/character/白素贞.png")
    override = _cast()
    override["characters"][0]["image"]["file"] = "images/character/白素贞.png"
    stats = _import_bundle(proj, {"version": 1, "cast_override": override})
    assert stats["gates_run"] == []                                     # 没跑门
    assert stats["overrides"]["cast"] is True and stats["applied"]["characters"] == 1
    assert _read_json(proj / "cast.json")["characters"][0]["image"]["file"] == \
        "images/character/白素贞.png"


def test_f_import_override_missing_upstream_rejected(proj):
    """storyboard_override 内容改动需跑质量门：缺上游 script.json → FILE 拒收不写盘。"""
    (proj / "script.json").unlink()
    changed = _storyboard()
    changed["episodes"][0]["segments"][0]["cuts"][0]["frame"] = "全景·被外部改过的首帧提示词"
    bundle = {"version": 1, "storyboard_override": changed}
    with pytest.raises(wb_errors.WorkbenchError) as ei:
        _import_bundle(proj, bundle)
    assert ei.value.code == "FILE" and "storyboard_override" in ei.value.detail
    assert _read_json(proj / "storyboard.json") == _storyboard()


# ---------------------------------------------------------------- H 守卫 + API 端点

def test_h_import_version_and_pid_guards(proj):
    for bundle, frag in [
        ({"version": 2}, "版本"),
        ({"version": 1, "project": {"pid": "别的项目"}}, "不符"),
        ([1, 2, 3], "JSON 对象"),
    ]:
        with pytest.raises(wb_errors.WorkbenchError) as ei:
            _import_bundle(proj, bundle)
        assert ei.value.code == "FILE" and frag in ei.value.detail


@pytest.fixture()
def client(proj):
    with TestClient(api.app) as c:
        yield c


def test_h_api_export_downloads_bundle(client, proj):
    r = client.get(f"/api/export/{PID}")
    assert r.status_code == 200
    assert "attachment" in r.headers.get("content-disposition", "")
    assert "filename*=UTF-8''" in r.headers.get("content-disposition", "")
    # 用户定稿：物料包 = zip（bundle.json + 按相对路径摆放的物料），不是裸 JSON
    import io as _io
    import zipfile as _zf
    with _zf.ZipFile(_io.BytesIO(r.content)) as zf:
        assert "bundle.json" in zf.namelist()
        b = json.loads(zf.read("bundle.json").decode("utf-8"))
    assert b["version"] == 1 and b["project"]["pid"] == PID
    assert b["characters"] and b["pending"], "导出包必须带角色契约与待生成清单"
    assert client.get("/api/export/不存在项目").status_code == 404


def test_h_api_import_roundtrip(client, proj):
    _touch(proj, "images/character/白素贞.png")
    payload = {"version": 1, "characters": [
        {"name": "白素贞", "image": {"file": "images/character/白素贞.png"}}]}
    # 端点签名 = Form/File + import_zip 语义——物料包必须是 zip
    import io as _io, zipfile as _zf
    buf = _io.BytesIO()
    with _zf.ZipFile(buf, "w") as zf:
        zf.writestr("bundle.json", json.dumps(payload, ensure_ascii=False))
        zf.writestr("images/character/白素贞.png", b"png-data")
    buf.seek(0)
    r = client.post(f"/api/import/{PID}", files={"pack_file": ("bundle.zip", buf, "application/zip")})
    assert r.status_code == 200
    assert r.json()["backfill"]["applied"]["characters"] == 1
    assert _read_json(proj / "cast.json")["characters"][0]["image"]["file"] == \
        "images/character/白素贞.png"


def test_h_api_import_rejects_bad_bundle(client, proj):
    # 非法 bundle = zip 缺 bundle.json → FILE
    import io as _io, zipfile as _zf
    buf = _io.BytesIO()
    with _zf.ZipFile(buf, "w") as zf:
        zf.writestr("junk.txt", "not a bundle")
    buf.seek(0)
    r = client.post(f"/api/import/{PID}", files={"pack_file": ("bad.zip", buf, "application/zip")})
    assert r.status_code == 400
    assert r.json()["detail"]["code"] == "FILE"
    r = client.post("/api/import/不存在项目", data={"bundle": json.dumps({"version": 1})})
    assert r.status_code == 404
