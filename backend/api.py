"""workbench 业务层 API（FastAPI）。

分离硬规则：本层零 UI 代码；site 层零业务逻辑，层间仅 HTTP JSON（仅绑 127.0.0.1）。

稳健层（robust/）：
- 日志：统一 rotating file（logs/wb.log 5MB×5）+ task_id 串联（请求/任务）+ key 脱敏
- job：统一进度协议 {stage, step, done, total, detail}（管线打点 / 前端轮询渲染）
- 错误：统一 detail={code, hint, detail}（分类码 + 人话 hint；未分类兜底 INTERNAL）
"""

import io
import hashlib
import json
import logging
import os
import re
import time as _time
from pathlib import Path
import sys

# 允许 `python api.py` 直跑（包内相对导入需要 backend 在 sys.path）
sys.path.insert(0, str(Path(__file__).parent))
# h3_shared（backend 与 services 引擎共用模块）在 services/ 下——launcher 等端点直 import
sys.path.insert(0, str(Path(__file__).parent.parent / "services"))

from fastapi import FastAPI, HTTPException, File, UploadFile, Form, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from starlette.exceptions import HTTPException as StarletteHTTPException

from config import settings
from llm import client as llm_client
from llm.presets import PRESETS
from robust import errors as wb_errors
from robust import jobs as wb_jobs
from robust.logsetup import _task_id, new_task_id, setup_logging
from pipeline import novel
from pipeline import shuohao
from pipeline import exim
from pipeline import storyboard as sb
from pipeline import project as pj
from pipeline import h3prompt as h3prompt_mod
from pipeline.imgqueue import strip_framing_directives, _grid_prompt
from pipeline.submissions import runner as submissions_runner

setup_logging()


class StageRunIn(BaseModel):
    input_text: str = ""


class QueueRunIn(BaseModel):
    stage: int = 6                      # 6 分镜 / 2 角色 / 3 场景
    base: int | None = None             # 面积基准（None=档案配置；验证可 128）
    unload_after: bool = True           # 跑完即释（设计 §5）


# ---------- 固化管线（shuohao 契约：流程=代码，AI 只填内容，每步过质量门） ----------

def _proj_paths(pid: str):
    root = novel.project_dir(pid)
    return {
        "book": root / "book.txt",
        "work": root / "work",
        "root": root,
        "outline": root / "outline.json",
        "cast": root / "cast.json",
        "art": root / "art.json",
        "script": root / "script.json",
        "storyboard": root / "storyboard.json",
    }


def _stage_status(paths) -> dict:
    base = {
        "outline": paths["outline"].is_file(),
        "characters": paths["cast"].is_file(),
        "art": paths["art"].is_file(),
        "script": paths["script"].is_file(),
        "storyboard": paths["storyboard"].is_file(),
    }
    # §8.2：阶段状态不只按文件存在推断——聚合 submissions 提交记录（执行/质量门/
    # 出生设定权威/确定性对账）。布尔键兼容旧前端；detail 键给新前端。
    try:
        from glue import audit
        base["detail"] = audit.stage_detail(paths["root"])
        base["episodes"] = (audit.project_summary(paths["root"]) or {}).get("episodes", 0)
        birth = _read_json(paths["root"] / "project.json") or {}
        base["birth"] = {k: birth.get(k) for k in ("aspect", "tier", "maxShotSeconds",
                                                   "episodes", "minutesPerEpisode")
                         if birth.get(k) is not None}
    except Exception as e:  # noqa: BLE001 —— 聚合失败不影响旧布尔语义
        log.warning("pipeline-status 聚合失败（回落布尔语义）：%s", e)
    return base


def _check_pid(pid: str) -> str:
    """项目名守卫（项目化隔离）：所有端点的 pid/project 必须显式携带，且只能是目录名。

    禁路径分隔符与 .. ——防串项目落盘/越权读写 projects/ 之外的目录。
    """
    if not pid or pid in (".", "..") or any(c in pid for c in '/\\:*?"<>|'):
        raise wb_errors.WorkbenchError(
            "CONFIG", f"项目名不合法：{pid!r}（不能为空，且不能含 / \\ : * ? \" < > |）")
    return pid


log = logging.getLogger("workbench.api")

app = FastAPI(title="workbench backend", version="0.1.0")

# CORS：本机 + 私网局域网（192.168/10./172.16-31）任意端口——LAN 部署时 site 直连后端
app.add_middleware(
    CORSMiddleware,
    allow_origins=["null"],   # Electron file:// 页面（新建窗口/无 origin 头）
    allow_origin_regex=r"http://(localhost|127\.0\.0\.1|192\.168\.\d+\.\d+|10\.\d+\.\d+\.\d+|172\.(1[6-9]|2\d|3[01])\.\d+\.\d+)(:\d+)?",
    allow_methods=["*"], allow_headers=["*"])


class TaskIdMiddleware:
    """每请求注入 task_id：该请求的全部日志串成一条链（wb.log 里 task=t...）。"""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http":
            token = _task_id.set(new_task_id("t"))
            try:
                await self.app(scope, receive, send)
            finally:
                _task_id.reset(token)
        else:
            await self.app(scope, receive, send)


app.add_middleware(TaskIdMiddleware)


# ---------- 统一错误出口（detail={code, hint, detail}） ----------

def _error_response(request: Request, we: wb_errors.WorkbenchError) -> JSONResponse:
    log.warning("HTTP %s %s → %s：%s", request.method, request.url.path,
                we.code, we.detail.splitlines()[0] if we.detail else "")
    return JSONResponse(status_code=we.status,
                        content={"detail": {"code": we.code, "hint": we.hint,
                                            "detail": we.detail}})


@app.exception_handler(wb_errors.WorkbenchError)
async def wb_error_handler(request: Request, exc: wb_errors.WorkbenchError):
    return _error_response(request, exc)


@app.exception_handler(StarletteHTTPException)
async def http_error_handler(request: Request, exc: StarletteHTTPException):
    """存量 HTTPException 文案 → 分类包装（前端协议不变：永远是 {code,hint,detail}）。"""
    if isinstance(exc.detail, dict):
        return JSONResponse(status_code=exc.status_code, content={"detail": exc.detail})
    we = wb_errors.from_message(str(exc.detail), exc.status_code)
    return _error_response(request, we)


@app.exception_handler(Exception)
async def unhandled_error_handler(request: Request, exc: Exception):
    """全局兜底：未分类异常也走 code=INTERNAL + hint（永不裸 500 白屏）。"""
    we = wb_errors.classify(exc)
    log.error("未分类异常 %s %s → %s: %s", request.method, request.url.path,
              we.code, exc, exc_info=exc)
    return _error_response(request, we)


# ---------- LLM 配置层 ----------

class ProviderIn(BaseModel):
    id: str | None = None
    preset: str = ""           # 空 = 新建走 custom_openai；编辑时后端保留原预设
    name: str = ""
    format: str | None = None  # openai_compatible | anthropic（进程内直调已移除）
    base_url: str = ""
    model: str = ""            # 必填：服务侧模型 ID，保存前校验，不允许后补
    api_key: str = ""          # 只进本地 yaml，永不回显
    temperature: float | None = None
    max_tokens: int | None = None
    context: int | None = None
    multimodal: bool = False   # 支持识图（图片+文字输入）：视觉反推等场景按此筛选档案
    # 推理控制（Rev.1.0）：旧布尔兼容读取 + 新策略声明。缺失=未提交（PATCH 语义：
    # 字段不在请求中≠要求重置为默认——更新其他字段不得静默丢失推理配置）
    disable_thinking: bool | None = None
    reasoning: dict | None = None  # {adapter, default_level, disable_param, ...}


class ProviderValidateIn(BaseModel):
    provider: ProviderIn
    probe: bool = False        # True = 保存前真实请求 /models（不做静默 failover）


@app.get("/api/llm/presets")
def llm_presets():
    return {"presets": PRESETS}


@app.post("/api/llm/providers/validate")
def llm_providers_validate(body: ProviderValidateIn):
    """保存前校验（含模型名必填）；probe=True 附带真实 API 连通测试与模型列表。"""
    from llm.presets import apply_preset
    draft = apply_preset(body.provider.model_dump(exclude_none=True))
    # 编辑模式：api_key 留空 = 保留原密钥（与 upsert 同语义）——否则 probe 裸奔必 401
    # Missing Authentication header（2026-11-25 校验报错根因）。
    if not str(draft.get("api_key") or "").strip() and draft.get("id"):
        old = settings.get_provider(draft["id"])
        if old and old.get("api_key"):
            draft["api_key"] = old["api_key"]
    return settings.validate_provider(draft, probe=body.probe)


@app.post("/api/llm/providers/draft-models")
def llm_draft_models(body: ProviderValidateIn):
    """弹窗内按草稿配置（含未保存的 key）直接拉取服务方 /models——不要求 model/name 已填，失败降级为手输。"""
    from llm.presets import apply_preset
    draft = apply_preset(body.provider.model_dump(exclude_none=True))
    if not str(draft.get("api_key") or "").strip() and draft.get("id"):
        old = settings.get_provider(draft["id"])
        if old and old.get("api_key"):
            draft["api_key"] = old["api_key"]
    from llm import client as llm_client
    try:
        models = [{"id": m.get("id"), "context_length": m.get("context_length")}
                  for m in llm_client.list_models(draft) if m.get("id")]
        return {"models": models}
    except Exception as e:  # noqa: BLE001 —— 拉不到就保持手输，不报错打断填表
        return {"models": [], "error": settings.sanitize_error(str(e))}


@app.get("/api/llm/providers")
def llm_providers():
    return settings.masked_view(settings.load())


@app.put("/api/llm/providers")
def llm_providers_put(p: ProviderIn):
    try:
        saved = settings.upsert(p.model_dump(exclude_none=True))
    except ValueError as e:
        raise HTTPException(400, {"code": "PROVIDER_INVALID", "hint": str(e), "detail": str(e)}) from e
    return {"id": saved["id"], "active": settings.load()["active_id"]}


@app.delete("/api/llm/providers/{pid}")
def llm_provider_delete(pid: str):
    return settings.masked_view(settings.delete(pid))


@app.post("/api/llm/providers/{pid}/active")
def llm_provider_activate(pid: str):
    return settings.masked_view(settings.set_active(pid))


@app.post("/api/llm/providers/{pid}/test")
def llm_provider_test(pid: str):
    provider = settings.get_provider(pid)
    if not provider:
        raise HTTPException(404, f"provider 不存在: {pid}")
    result = llm_client.test_connection(provider)
    data = settings.load()
    for p in data["providers"]:
        if p["id"] == pid:
            p["lastTest"] = result
    settings.save(data)
    return result


@app.get("/api/llm/providers/{pid}/models")
def llm_provider_models(pid: str):
    provider = settings.get_provider(pid)
    if not provider:
        raise HTTPException(404, f"provider 不存在: {pid}")
    try:
        return {"models": llm_client.list_models(provider)}
    except Exception as e:  # noqa: BLE001
        raise HTTPException(502, settings.sanitize_error(str(e))) from e


# ---------- 项目/流水线（骨架：Step 1 填真实现） ----------

# 桌面壳/分发模式：用户资料与安装目录分离（安装目录可能只读）
PROJECTS_DIR = Path(os.environ.get("WB_PROJECTS_DIR") or Path(__file__).parent.parent / "projects")




def _mirror_projects():
    """projects/ 双副本（用户资料防误删）：全量同步到 projects_backup/（一次性快照）。

    节流：60s 冷却——镜像全量 copytree 代价随图片/视频量增长，挂在每次列表请求
    上会把 UI 刷新拖成 GB 级 I/O；冷却期内直接复用上次快照（重启后照常首刷）。
    """
    import shutil as _sh
    import time as _time
    try:
        dst = PROJECTS_DIR.parent / "projects_backup"
        dst.mkdir(exist_ok=True)
        marker = dst / "_last_mirror"
        if marker.is_file():
            try:
                if _time.time() - float(marker.read_text().strip() or 0) < 60:
                    return True
            except (OSError, ValueError):
                pass
        _sh.copytree(PROJECTS_DIR, dst, dirs_exist_ok=True,
                     ignore=_sh.ignore_patterns("*.pyc", "__pycache__", "temp",
                                                "projects_backup", "_last_mirror"))
        marker.write_text(str(_time.time()), encoding="utf-8")
        return True
    except Exception:
        return False


@app.get("/api/projects")
def projects_list():
    PROJECTS_DIR.mkdir(parents=True, exist_ok=True)
    # 下划线前缀是内部目录（如 _overrides 提示词微调存档），不是项目
    _mirror_projects()
    return {"projects": [d.name for d in PROJECTS_DIR.iterdir()
                         if d.is_dir() and not d.name.startswith("_")]}


@app.get("/api/projects/backup/verify")
def projects_backup_verify():
    """资料安全恢复验证（用户纪律升级：备份存在 ≠ 具备恢复能力）。

    只读校验 projects_backup/ 里每个项目的契约 JSON（outline/cast/art/script/storyboard）
    能否解析 + 项目目录是否齐全；结果 {ok, projects:[{name, files:{json:ok/broken/missing}, complete}]}。
    定期点一次即可确认镜像真的可恢复，不用真的回拷。
    """
    import json as _json
    dst = PROJECTS_DIR.parent / "projects_backup"
    if not dst.is_dir():
        return {"ok": False, "message": "镜像目录不存在（首次访问 /api/projects 会自动创建）",
                "projects": []}
    contract = ("outline.json", "cast.json", "art.json", "script.json", "storyboard.json")
    rows = []
    for d in sorted(dst.iterdir()):
        if not d.is_dir() or d.name.startswith("_") or d.name == "_last_mirror":
            continue
        files = {}
        for f in contract:
            p = d / f
            if not p.is_file():
                files[f] = "missing"
                continue
            try:
                _json.loads(p.read_text(encoding="utf-8"))
                files[f] = "ok"
            except (OSError, _json.JSONDecodeError) as e:
                files[f] = f"broken: {type(e).__name__}"
        rows.append({"name": d.name, "files": files,
                     "complete": all(v == "ok" for v in files.values())})
    return {"ok": True, "projects": rows}


@app.post("/api/projects")
def projects_create(name: str):
    name = (name or "").strip()
    if not name:
        raise HTTPException(400, "项目名不能为空")
    _check_pid(name)
    (PROJECTS_DIR / name).mkdir(parents=True, exist_ok=True)
    return {"ok": True, "name": name}


EXAMPLE_PROJECT = "示例·市井奇谈"
EXAMPLE_NOVEL = """《市井奇谈·雨夜面摊》

老城南的巷子深处有个面摊，只在下雨的夜里出摊。摊主是个哑巴老头，脸上有一道从眉骨划到嘴角的旧疤。街坊都说，他的面能"吃出心事"——你憋着什么，汤里就浮出什么。

第一夜，来的是个失业的中年人。汤面里浮起一枚图钉，老头指指他袖口——那是他面试时偷偷拔走的公司钉子。中年人红着脸把图钉还回去，第二周真的收到了录用电话。

第二夜，来的是个总考第二名的女学生。汤里浮出一缕白线。老头拿针在她面前把线穿进针眼：第二名不是尽头，是把下一步穿稳。她后来成了一名外科医生，缝的第一针，用的就是那根白线。

第三夜，巷口停电。来的是个年轻警察，他追查三年的旧案卷宗总是缺最后一页。汤面浮起的，是一片焦黄的纸角。他冲回局里翻出封存的卷宗——缺失的那页，折角处正是他自己父亲的名字。

雨停的那天，面摊消失了。巷口的青石板上只留下一圈浅浅的油痕，像个没说完的故事。
"""

@app.post("/api/projects/example")
def projects_create_example():
    """P2（审查报告 §新手引导）：一键载入示例项目——预置短篇样本小说（book.txt），
    用户直接在流水线点「全部生成」即可体验完整五阶段闭环；可随时删除（默认归档可恢复）。"""
    name = EXAMPLE_PROJECT
    root = PROJECTS_DIR / name
    if root.is_dir():
        return {"ok": True, "name": name, "existed": True}
    root.mkdir(parents=True)
    (root / "book.txt").write_text(EXAMPLE_NOVEL, encoding="utf-8")
    return {"ok": True, "name": name, "existed": False}


@app.delete("/api/projects/{pid}")
def projects_delete(pid: str, hard: bool = False):
    """删除项目。P2（审查报告）：默认=归档（可恢复，回收站语义）；hard=true 才整目录 rmtree
    （彻底删除——前端二次确认写明删除范围）。归档目录 projects_archived/<pid>__<归档时间>。"""
    _check_pid(pid)
    root = PROJECTS_DIR / pid
    if not root.is_dir():
        raise HTTPException(404, f"项目不存在：{pid}")
    import shutil
    if hard:
        shutil.rmtree(root)
        return {"ok": True, "deleted": pid, "mode": "hard"}
    arch_dir = PROJECTS_DIR.parent / "projects_archived"
    arch_dir.mkdir(exist_ok=True)
    stamp = _time.strftime("%Y%m%d-%H%M%S")
    dest = arch_dir / f"{pid}__{stamp}"
    n = 0
    while dest.exists() and n < 99:                     # 同秒重名防呆
        n += 1
        dest = arch_dir / f"{pid}__{stamp}_{n}"
    root.rename(dest)
    return {"ok": True, "archived": pid, "to": str(dest)}


@app.get("/api/projects-archived")
def projects_archived_list():
    """归档（回收站）清单：目录名 + 归档时间 + 项目名。"""
    arch_dir = PROJECTS_DIR.parent / "projects_archived"
    rows = []
    if arch_dir.is_dir():
        for d in sorted(arch_dir.iterdir(), key=lambda x: x.stat().st_mtime, reverse=True):
            if d.is_dir() and "__" in d.name:
                name, _, ts = d.name.rpartition("__")   # 从右分割：项目名本身含 __ 也不误切
                rows.append({"dir": d.name, "name": name, "ts": ts,
                             "mtime": _time.strftime("%Y-%m-%d %H:%M", _time.localtime(d.stat().st_mtime))})
    return {"projects": rows}


@app.post("/api/projects-archived/{dir_name}/restore")
def projects_archived_restore(dir_name: str):
    """从归档恢复项目：目录名非法字符防呆 + 同名冲突拒绝（先删/改名现项目再恢复）。"""
    if "/" in dir_name or "\\" in dir_name or ".." in dir_name:
        raise HTTPException(400, "非法归档目录名")
    src = PROJECTS_DIR.parent / "projects_archived" / dir_name
    if not src.is_dir():
        raise HTTPException(404, f"归档不存在：{dir_name}")
    name, sep, ts = dir_name.rpartition("__")   # 从右分割：项目名本身含 __ 也不误切
    if not sep or not name:
        raise HTTPException(400, "归档目录名格式不正确（缺时间戳后缀）")
    dest = PROJECTS_DIR / name
    if dest.exists():
        raise HTTPException(409, f"项目「{name}」已存在——先处理同名项目再恢复")
    src.rename(dest)
    return {"ok": True, "restored": name}


@app.delete("/api/projects-archived/{dir_name}")
def projects_archived_purge(dir_name: str):
    """归档彻底删除（回收站清空单项）：整目录 rmtree，不可恢复。"""
    if "/" in dir_name or "\\" in dir_name or ".." in dir_name:
        raise HTTPException(400, "非法归档目录名")
    src = PROJECTS_DIR.parent / "projects_archived" / dir_name
    if not src.is_dir():
        raise HTTPException(404, f"归档不存在：{dir_name}")
    import shutil
    shutil.rmtree(src)
    return {"ok": True, "purged": dir_name}


class ProjectFullIn(BaseModel):
    """新建项目向导（三步）：项目名 + 小说原文 + 出生设定（导入时定死，全链只读）。"""
    name: str
    book_text: str = ""
    aspect: str = pj.DEFAULTS["aspect"]            # 9:16 竖版 / 16:9 横版
    tier: str = pj.DEFAULTS["tier"]                # low=128 验证档 / hd=512 正式档
    maxShotSeconds: int = pj.DEFAULTS["maxShotSeconds"]  # 单镜时长上限（分镜固化门）


def _infer_series(book_text: str) -> tuple[int, int]:
    """按小说体量推断改编规模基线（2026-11-29 定案：创建时不让用户猜集数）。

    体量档位（中文字符数）：<2万=4集×2分 · <6万=8集×2分 · <15万=12集×3分
    · <30万=20集×3分 · 其余=30集×3分。仅是规划基线——正式分集以大纲阶段
    LLM 对故事弧/密度的分析为准（可整段推翻此基线）。
    """
    n = len((book_text or "").strip())
    if n < 20_000:
        return 4, 2
    if n < 60_000:
        return 8, 2
    if n < 150_000:
        return 12, 3
    if n < 300_000:
        return 20, 3
    return 30, 3


def _vram_mp() -> float:
    """资产档默认 MP（2026-11-30 用户纠偏定案：资产图是视频参考，不是日常出图）。

    消费端实测：视频输出 480×864（0.41MP），r2v ref_image_size="max" 短边≤2048
    只缩不放——参考图短边 >~1024 后细节边际收益骤减，而 conditioning latent token
    随面积线性涨（VAE encode + DiT 注意力），批量资产 4MP = 4 倍时长换不到对应质量。
    故资产统一 1MP（长边≈视频长边量级）；显存档（vram_default_megapixels）只用于
    生成台手动单张出图，两者用途不同、默认分档。"""
    return 1.0


@app.post("/api/projects/full")
async def projects_full(
    name: str = Form(...),
    aspect: str = Form("9:16"),
    tier: str = Form("low"),
    max_shot_seconds: int = Form(15),
    image_mp: float | None = Form(None),    # None=按本机显存自动选档（2026-11-30 用户定案）
    video_aspect: str = Form(""),
    video_mp: float = Form(1.5),
    style_anchor: str = Form(""),
    style_anchor_file: UploadFile | None = File(None),
    prompt_lang: str = Form("en"),          # 提示词语言（2026-11-28）：LLM 输出单一语言，默认英语
    episodes: int | None = Form(None),      # None=按小说体量自动推断（2026-11-29 定案：前期不让用户猜数）
    minutes_per_episode: int | None = Form(None),
    book_text: str = Form(""),
    book_file: UploadFile | None = File(None),
):
    """新建项目（向导）：项目名 + 小说 txt 文件（或粘贴文本降级）。

    2026-11-29 定案（向导极简化）：前期只收「项目名 + 小说」。
    集数/单集时长由小说体量自动推断（规划基线；正式分集以大纲阶段 LLM 分析为准）；
    单段上限/画幅/质量/分辨率全走默认，生成时按需覆盖，不再在创建时问用户。
    """
    name = name.strip()
    import re as _re
    if not name or _re.search(r'[\\/:*?"<>|]', name):
        raise wb_errors.WorkbenchError("CONFIG", '项目名不合法（不能含 \\/:*?"<>|）')
    if aspect not in ("9:16", "16:9"):
        raise wb_errors.WorkbenchError("CONFIG", f"画幅只能是 9:16/16:9，收到 {aspect}")
    if tier not in ("low", "hd"):
        raise wb_errors.WorkbenchError("CONFIG", f"清晰度档只能是 low/hd，收到 {tier}")
    if max_shot_seconds < 2 or max_shot_seconds > 60:
        raise wb_errors.WorkbenchError("CONFIG", f"单段上限 2-60 秒，收到 {max_shot_seconds}")
    if prompt_lang not in ("en", "zh"):
        raise wb_errors.WorkbenchError("CONFIG", f"提示词语言只能是 en/zh，收到 {prompt_lang}")
    root = PROJECTS_DIR / name
    if root.exists():
        raise wb_errors.WorkbenchError("CONFIG", f"项目已存在：{name}（换个名字）", status=409)

    if book_file is not None:
        raw = await book_file.read()
        if not raw:
            raise wb_errors.WorkbenchError("CONFIG", "小说文件为空")
        book_text = ""
        for enc in ("utf-8-sig", "utf-8", "gb18030"):
            try:
                book_text = raw.decode(enc)
                break
            except UnicodeDecodeError:
                continue
        if not book_text.strip():
            raise wb_errors.WorkbenchError("CONFIG", "小说文件解码失败（只支持 txt）")
    else:
        book_text = (book_text or "").strip()   # 粘贴文本路径：别覆盖 Form 参数本身

    # 集数/单集时长：未提供 → 按小说体量推断（解码后再算；规划基线，正式分集以大纲阶段 LLM 分析为准）
    if episodes is None or minutes_per_episode is None:
        _ep, _min = _infer_series(book_text)
        episodes = episodes if episodes is not None else _ep
        minutes_per_episode = minutes_per_episode if minutes_per_episode is not None else _min
    if not (1 <= episodes <= 100):
        raise wb_errors.WorkbenchError("CONFIG", f"目标集数 1-100，收到 {episodes}")
    if minutes_per_episode not in (1, 2, 3, 5):
        raise wb_errors.WorkbenchError("CONFIG", f"单集时长只能是 1/2/3/5 分钟，收到 {minutes_per_episode}")

    novel.project_dir(name)
    (root / "book.txt").write_text(book_text or f"《{name}》（新建项目，小说原文待导入）", encoding="utf-8")
    # 画风锚点图（#9）：projects/<pid>/images/style-anchor/ 归一落盘，引用相对路径
    if style_anchor_file is not None and (style_anchor_file.filename or "").strip():
        raw_anchor = await style_anchor_file.read()
        if raw_anchor:
            import shutil as _shutil
            _ext = Path(style_anchor_file.filename).suffix.lower() or ".png"
            if _ext not in (".png", ".jpg", ".jpeg", ".webp"):
                _ext = ".png"
            anchor_dir = root / "images" / "style-anchor"
            anchor_dir.mkdir(parents=True, exist_ok=True)
            _anchor_rel = f"images/style-anchor/anchor{_ext}"
            _shutil.copyfileobj(io.BytesIO(raw_anchor), open(root / _anchor_rel, "wb"))
            cfg_style_file = _anchor_rel
        else:
            cfg_style_file = ""
    else:
        cfg_style_file = ""
    import json as _json
    cfg = {"aspect": aspect, "tier": tier, "maxShotSeconds": max_shot_seconds,
           "promptLang": prompt_lang,
           "episodes": episodes, "minutesPerEpisode": minutes_per_episode,
           # 分辨率出生设定（2026-11-28）：生成时可单独覆盖（imgqueue/H3Shot 的请求级参数）。
           # image_mp 缺省 = 资产档 1MP（视频参考用途，见 _vram_mp 注释；创建时
           # 算好写死，项目内分辨率选择框仍可逐请求覆盖）
           "resolution": {"image_mp": float(image_mp) if image_mp else _vram_mp(),
                          "video_aspect": (video_aspect or "").strip() or aspect,
                          "video_mp": float(video_mp)},
           "style": {"anchor": (style_anchor or "").strip(), "anchor_file": cfg_style_file}}
    (root / "project.json").write_text(_json.dumps(cfg, ensure_ascii=False, indent=1), encoding="utf-8")
    # 画风蒸馏（2026-11-30 设计定案）：带锚图但无文本 → 自动看图蒸馏出画风文本。
    # 锚图自此只是蒸馏输入，不进生成 refs（污染结构性规避）；失败不阻断创建，
    # 资料库可随时 POST /api/style-anchor/distill/{pid} 重试。
    distilled = {"ok": False}
    if cfg_style_file and not (style_anchor or "").strip():
        import asyncio as _asyncio
        try:
            distilled = await _asyncio.to_thread(_distill_style_text, root)
        except Exception as e:  # noqa: BLE001
            distilled = {"ok": False, "reason": settings.sanitize_error(str(e))}
    return {"ok": True, "name": name, "book_chars": len(book_text), "settings": cfg,
            "style_distilled": distilled}


def _read_json(path):
    """安全读 JSON 文件（不存在/格式错返回 None）。"""
    from pathlib import Path as _P
    p = _P(path)
    if not p.is_file():
        return None
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, UnicodeDecodeError):
        return None


# ---------- 导演审核状态（文档二：生产态/质量态/导演审核态三态分离） ----------

@app.get("/api/library/{pid}")
def library_bundle(pid: str):
    """资料库聚合端点：projects/<pid>/cast.json + art.json 直读。
    - characters[].id 经 outline.json 名称映射回填（前端以 id 关联跳转与补齐状态）
    - characters[].quotes 取自 cast.json persona.evidence（金句证据行原文，取前 2 条）
    - image.file = 已生成资产的回填路径（未生成的为 null，前端按待生成计数）
    - cast.json / art.json 缺失 → 404 detail（契约文件未就绪）"""
    pid = _check_pid(pid)
    root = PROJECTS_DIR / pid
    if not root.is_dir():
        raise HTTPException(404, f"项目不存在：{pid}")
    cast_p, art_p, outline_p, cfg_p = root / "cast.json", root / "art.json", root / "outline.json", root / "project.json"
    # 有什么给什么（2026-11-25）：cast 过门就该能看到角色，不再因 art 未生成整体 404 连坐；
    # 缺的契约文件以 missing 字段告知前端（前端按需提示）。
    missing = [p.name for p in (cast_p, art_p) if not p.is_file()]
    cast = _read_json(cast_p) if cast_p.is_file() else {"characters": []}
    art = _read_json(art_p) if art_p.is_file() else {"scenes": [], "props": []}
    id_by_name = {}
    if outline_p.is_file():
        try:
            id_by_name = {c.get("name"): c.get("id") for c in _read_json(outline_p).get("characters", [])}
        except Exception as e:  # noqa: BLE001
            log.warning("library: outline.json 解析失败（%s），id 以角色名兜底", e)

    def _image(img):
        if not isinstance(img, dict):
            return {}
        return {k: img.get(k) for k in ("prompt", "promptLocal", "negativePrompt", "tags", "file")}

    def _history(entry):
        """image.history 版本链（count>1 多张生成追加 [{file, seed, ts},...]）；缺省空数组。"""
        h = entry.get("history")
        return h if isinstance(h, list) else []

    characters = []
    for c in cast.get("characters", []):
        per = c.get("persona") or {}
        characters.append({
            "id": id_by_name.get(c.get("name")) or c.get("name"),
            "name": c.get("name"),
            "aliases": c.get("aliases", []),
            "importance": c.get("importance"),
            "oneLiner": c.get("oneLiner"),
            "persona": {k: per.get(k) for k in ("gender", "ageRange", "identity", "appearance",
                                                "personality", "temperament", "motivation", "arc")},
            "image": _image(c.get("image")),
            "history": _history(c),
            "quotes": list((per.get("evidence") or [])[:2]),
        })
    # 构图铁律（2026-11-30）：角色 prompt 下发前剥离景别/构图指令——生成台预填与
    # 队列组装同源干净（cast.image.prompt 的两个读出口都过 strip_framing_directives）
    for c in characters:
        if isinstance(c.get("image"), dict) and c["image"].get("prompt"):
            c["image"]["prompt"] = strip_framing_directives(c["image"]["prompt"])

    def _scene(s):
        return {"id": s.get("id"), "name": s.get("name"), "primary": bool(s.get("primary")),
                "summary": s.get("summary"),
                "anchors": [{"name": a.get("name"), "desc": a.get("desc")} for a in s.get("anchors", [])],
                "lighting": [{"state": l.get("state"), "prompt": l.get("prompt")} for l in s.get("lighting", [])],
                "image": _image(s.get("image")),
                "history": _history(s),
                "usage": {"episodes": (s.get("usage") or {}).get("episodes", []),
                          "beats": (s.get("usage") or {}).get("beats", [])}}

    def _prop(p):
        return {"id": p.get("id"), "name": p.get("name"), "scale": p.get("scale"),
                "summary": p.get("summary"),
                "anchors": [{"name": a.get("name"), "desc": a.get("desc")} for a in p.get("anchors", [])],
                "relatedScenes": p.get("relatedScenes", []),
                "image": _image(p.get("image")),
                "history": _history(p),
                "usage": {"episodes": (p.get("usage") or {}).get("episodes", []),
                          "beats": (p.get("usage") or {}).get("beats", [])}}

    cfg = {}
    if cfg_p.is_file():
        try:
            cfg = _read_json(cfg_p)
        except Exception:  # noqa: BLE001
            cfg = {}
    # 情节卡数据源：outline.json episodes[]（编排库「选集」列表：梗概/钩子/悬念/出场人物/场景）。
    episodes = []
    if outline_p.is_file():
        try:
            for e in _read_json(outline_p).get("episodes", []):
                if not isinstance(e, dict):
                    continue
                episodes.append({
                    "ep": e.get("ep"), "synopsis": e.get("synopsis"), "hook": e.get("hook"),
                    "suspense": e.get("suspense"),
                    "sceneIds": e.get("sceneIds") if isinstance(e.get("sceneIds"), list) else [],
                    "characterIds": e.get("characterIds") if isinstance(e.get("characterIds"), list) else [],
                    "crowdPlan": e.get("crowdPlan"),
                })
        except Exception as e:  # noqa: BLE001
            log.warning("library: outline.json episodes 解析失败（%s），情节卡降级为空", e)

    # 剧本模式数据源：script.json（台词流 flow + 节奏参数 charsPerSecond 等）。
    script = None
    sc_p = root / "script.json"
    if sc_p.is_file():
        try:
            scj = _read_json(sc_p)
            script = {
                "params": scj.get("params") or {},
                "episodes": [{
                    "ep": se.get("ep"), "targetSeconds": se.get("targetSeconds"),
                    "hook": se.get("hook"), "cliff": se.get("cliff"),
                    "scenes": [{
                        "sceneId": s.get("sceneId"), "lighting": s.get("lighting"),
                        "characters": s.get("characters") if isinstance(s.get("characters"), list) else [],
                        "flow": s.get("flow") if isinstance(s.get("flow"), list) else [],
                    } for s in se.get("scenes", []) if isinstance(s, dict)],
                } for se in scj.get("episodes", []) if isinstance(se, dict)],
            }
        except Exception as e:  # noqa: BLE001
            log.warning("library: script.json 解析失败（%s），剧本模式降级为空", e)

    # storyboard 段常缺 sceneId（只有 sceneIndex）→ 用 script 场景序号 join 回 sceneId，
    # 供前端资料库分镜卡场景名 / 编排库剧本模式按场归段（sceneIndex 为 1-based）。
    script_scene_ids = {}
    if script:
        for se in script.get("episodes", []):
            script_scene_ids[se.get("ep")] = [s.get("sceneId") for s in se.get("scenes", [])]

    def _seg_scene_id(ep_no, seg):
        sid = seg.get("sceneId") or seg.get("scene") or ""
        if sid:
            return sid
        try:
            si = int(seg.get("sceneIndex") or 0)
        except (TypeError, ValueError):
            return ""
        ids = script_scene_ids.get(ep_no) or []
        return ids[si - 1] if 1 <= si <= len(ids) else ""

    # 分镜首帧卡数据源：storyboard.json segments[].cuts[] → frames[]（编排库分镜卡平铺）。
    # characters = cut 引用的角色 id（编排库分镜卡头像小图的数据源）；history = 首帧版本链。
    grids = []   # 段级自适应分镜宫格（2026-11-30 关键帧概念退役）
    shots = []   # 分镜台本数据源：segments[].cuts[] 全字段（镜号/秒数/景别/运镜/认领节拍/首帧产物）
    sb_p = root / "storyboard.json"
    from pipeline import gridplan as _gp
    if sb_p.is_file():
        try:
            sbj = _read_json(sb_p)
            for epj in sbj.get("episodes", []):
                ep_no = epj.get("ep")
                segs_out = []
                for seg in epj.get("segments", []):
                    segs_out.append({
                        "id": seg.get("id", ""),
                        "sceneIndex": seg.get("sceneIndex"),
                        "sceneId": _seg_scene_id(ep_no, seg),
                        "cuts": [c for c in seg.get("cuts", []) if isinstance(c, dict)],
                    })
                    if not isinstance(seg, dict) or not seg.get("cuts"):
                        continue
                    cuts = [c for c in seg.get("cuts", []) if isinstance(c, dict)]
                    plan = seg.get("gridPlan") or {}
                    panels = [p for p in (plan.get("panels") or []) if isinstance(p, dict)]
                    # 每段剧情可直接编辑（2026-11-30）：附带每个 cut 的文本与来源键，
                    # 前端按行编辑 → assetPatch grid.cutTexts 写回同一来源键（frame/action/dialogue）。
                    def _cut_text(c):
                        for key in ("action", "dialogue", "frame"):
                            if str(c.get(key) or "").strip():
                                return str(c[key]), key
                        return "", "frame"
                    _ct = [_cut_text(c) for c in cuts]
                    # Prompt 全文 = 程序拼装的真实出图提示词（全局模板 + 段内 INPUT 块 +
                    # panel 计划/兜底）——与 imgqueue 队列组装完全同源（2026-11-30
                    # 用户实测抽屉里"该帧还没有首帧提示词"：关键帧时代遗留字段未接）。
                    try:
                        from pipeline.imgqueue import _grid_prompt as _gp_full
                        _full_prompt = _gp_full(root, seg)
                    except Exception as _e:                  # noqa: BLE001
                        _full_prompt = ""
                        log.warning("grid prompt 组装失败 %s：%s", seg.get("id"), _e)
                    try:
                        from pipeline import h3plan as _h3p
                        _sn, _cn, _sf, _cf = _h3p.seg_ref_plan(root, seg)
                        _ref_names = ([f"场景/{x}" for x in _sn if _sf]
                                      + [x for x in _cn if _cf])
                    except Exception:                        # noqa: BLE001
                        _ref_names = []
                    grids.append({
                        "id": seg.get("id", ""),
                        "ep": ep_no,
                        "sceneId": _seg_scene_id(ep_no, seg),
                        "seconds": round(sum(float(c.get("seconds") or 0) for c in cuts), 2),
                        "cutTexts": [t for t, _ in _ct],          # 可编辑：每个 cut 的剧情文本
                        "cutTextKeys": [k for _, k in _ct],       # 写回时用的来源键
                        "action": " / ".join(
                            (c.get("action") or c.get("dialogue")
                             or c.get("frameBrief") or c.get("frame") or "").strip()
                            for c in cuts[:3])[:160],
                        "prompt": _full_prompt or "\n".join(
                            f"Panel {i + 1} | {p.get('t0')}-{p.get('t1')}s | {p.get('shot')} | {p.get('action')}"
                            for i, p in enumerate(panels)) or "",
                        "refs": _ref_names,
                        "file": seg.get("gridImage") or "",
                        "use": bool(seg.get("gridUse")),
                        "panelCount": len(panels),
                        "planSource": plan.get("source") or "",
                        "stale": bool(panels)
                        and plan.get("fingerprint") != _gp._seg_fingerprint(seg),
                        "characters": [str(x) for x in (seg.get("characters") or [])],
                        "props": [str(x) for x in (seg.get("props") or [])],
                        "history": _history(seg),
                    })
                shots.append({"ep": ep_no, "segments": segs_out})
        except Exception as e:  # noqa: BLE001
            log.warning("library: storyboard.json 解析失败（%s），分镜卡降级为空", e)
    return {
        "project": {"pid": pid, "name": pid,
                    **{k: cfg.get(k) for k in ("aspect", "tier", "maxShotSeconds", "promptLang")},
                    "resolution": cfg.get("resolution") or {},
                    "style": cfg.get("style") or {}},
        "characters": characters,
        # 场景按 id 排序（S01..Sn）：art.json 导入顺序可能打乱，卡片顺序以编号为准
        "scenes": sorted((_scene(s) for s in art.get("scenes", [])),
                         key=lambda s: str(s.get("id") or "")),
        "props": [_prop(p) for p in art.get("props", [])],
        "grids": grids,
        "episodes": episodes,
        "script": script,
        "shots": shots,
        "missing": missing,   # 未就绪的契约文件（如 art.json 未生成），前端按需提示
    }


class AssetFileIn(BaseModel):
    file: str


@app.post("/api/library/{pid}/asset/{kind}/{aid}/file")
def asset_set_file(pid: str, kind: str, aid: str, body: AssetFileIn):
    """「历史版本设为当前」持久化：把选中 history 项的 file 写回契约条目。

    - kind=character：aid 为资料库卡 id（outline id 或角色名）→ 反查 cast 名 → image.file
    - kind=scene|prop：aid 为 art.json id → image.file
    - kind=grid：aid 为段 id → storyboard.json segment.gridImage
    只回写产物引用，不动 prompt / history 链（版本链只由 imgqueue 追加）。
    """
    pid = _check_pid(pid)
    root = PROJECTS_DIR / pid
    if not root.is_dir():
        raise HTTPException(404, f"项目不存在：{pid}")
    if kind not in ("character", "scene", "prop", "grid"):
        raise wb_errors.WorkbenchError("CONFIG", f"未知资产类型 {kind}（可选 character/scene/prop/grid）")
    file = (body.file or "").strip().replace("\\", "/")
    if not file:
        raise wb_errors.WorkbenchError("CONFIG", "file 不能为空")

    if kind == "character":
        path = root / "cast.json"
        obj = _read_json(path) or {}
        # outline id → 角色名 反查（资料库卡 id 可能是 outline 映射 id）
        name_by_id = {}
        outline = _read_json(root / "outline.json")
        if outline:
            name_by_id = {c.get("id"): c.get("name") for c in outline.get("characters", [])}
        target = name_by_id.get(aid) or aid
        hit = next((c for c in obj.get("characters", []) if c.get("name") == target), None)
        if hit is None:
            raise HTTPException(404, f"角色不存在：{aid}")
        hit.setdefault("image", {})["file"] = file
    elif kind in ("scene", "prop"):
        path = root / "art.json"
        obj = _read_json(path) or {}
        pool = obj.get("scenes" if kind == "scene" else "props", [])
        hit = next((x for x in pool if x.get("id") == aid), None)
        if hit is None:
            raise HTTPException(404, f"{kind} 不存在：{aid}")
        hit.setdefault("image", {})["file"] = file
    else:  # grid
        path = root / "storyboard.json"
        obj = _read_json(path) or {}
        hit = None
        for epj in obj.get("episodes", []):
            for seg in epj.get("segments", []):
                if seg.get("id") == aid:
                    hit = seg
                    break
        if hit is None:
            raise HTTPException(404, f"分镜段不存在：{aid}")
        hit["gridImage"] = file

    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(obj, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(path)
    log.info("资产设为当前 %s/%s/%s → %s", pid, kind, aid, file)
    return {"ok": True, "kind": kind, "id": aid, "file": file}


class AssetHistoryDeleteIn(BaseModel):
    file: str


@app.delete("/api/library/{pid}/asset/{kind}/{aid}/history")
def asset_history_delete(pid: str, kind: str, aid: str, body: AssetHistoryDeleteIn):
    """删除历史版本：摘除契约 history 链条目 + 删除磁盘文件（回收存储）。

    当前指针版本也可删（2026-11-30 用户定案：只有一张图也要可删）——删后指针
    回落到 history 最新一条，删空则清指针（资产回「未生成」态）；file 越界/
    不属于该条目拒绝。"""
    pid = _check_pid(pid)
    root = PROJECTS_DIR / pid
    if not root.is_dir():
        raise HTTPException(404, f"项目不存在：{pid}")
    if kind not in ("character", "scene", "prop", "grid"):
        raise wb_errors.WorkbenchError("CONFIG", f"未知资产类型 {kind}")
    file = (body.file or "").strip().replace("\\", "/")
    if not file:
        raise wb_errors.WorkbenchError("CONFIG", "file 不能为空")
    target = (root / file).resolve()
    if not target.is_relative_to(root.resolve()):
        raise wb_errors.WorkbenchError("CONFIG", "file 越界（禁止穿越项目目录）")

    def _locate():
        if kind == "character":
            path = root / "cast.json"
            obj = _read_json(path) or {}
            name_by_id = {}
            outline = _read_json(root / "outline.json")
            if outline:
                name_by_id = {c.get("id"): c.get("name") for c in outline.get("characters", [])}
            tgt = name_by_id.get(aid) or aid
            hit = next((c for c in obj.get("characters", []) if c.get("name") == tgt), None)
            return path, obj, hit, (hit or {}).get("image", {}).get("file")
        if kind in ("scene", "prop"):
            path = root / "art.json"
            obj = _read_json(path) or {}
            pool = obj.get("scenes" if kind == "scene" else "props", [])
            hit = next((x for x in pool if x.get("id") == aid), None)
            return path, obj, hit, (hit or {}).get("image", {}).get("file")
        path = root / "storyboard.json"
        obj = _read_json(path) or {}
        hit = None
        for epj in obj.get("episodes", []):
            for seg in epj.get("segments", []):
                if seg.get("id") == aid:
                    hit = seg
                    break
        return path, obj, hit, (hit or {}).get("gridImage")

    path, obj, hit, cur = _locate()
    if hit is None:
        raise HTTPException(404, f"{kind} 不存在：{aid}")
    history = hit.get("history") or []
    hit2 = next((h for h in history if str(h.get("file") or "").replace("\\", "/") == file), None)
    is_cur = (file == cur)
    if hit2 is None and not is_cur:
        raise wb_errors.WorkbenchError("CONFIG", f"history 链里没有这条版本：{file}")
    if hit2 is not None:
        hit["history"] = [h for h in history if h is not hit2]
    if is_cur:
        # 当前指针版本允许删除（2026-11-30 用户定案：只有一张图也要可删）——
        # 指针回落：history 还有其他版本 → 最新一条顶上；删空 → 清指针（资产回「未生成」态）。
        remaining = [h for h in history
                     if str(h.get("file") or "").replace("\\", "/") != file]
        new_cur = str(remaining[-1].get("file") or "").replace("\\", "/") if remaining else ""
        if kind == "grid":
            if new_cur:
                hit["gridImage"] = new_cur
            else:
                hit.pop("gridImage", None)
        else:
            img = hit.setdefault("image", {})
            if new_cur:
                img["file"] = new_cur
            else:
                img.pop("file", None)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(obj, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(path)
    try:
        target.unlink()
    except FileNotFoundError:
        pass                                   # 磁盘文件已不在——链摘除即达成
    log.info("历史版本删除 %s/%s/%s → %s（当前指针%s）", pid, kind, aid, file,
             "已回落" if is_cur else "未变动")
    return {"ok": True, "kind": kind, "id": aid, "file": file,
            "history_left": len(hit.get("history") or [])}


class AssetPromptIn(BaseModel):
    prompt: str
    negativePrompt: str = ""


@app.post("/api/library/{pid}/asset/{kind}/{aid}/prompt")
def asset_set_prompt(pid: str, kind: str, aid: str, body: AssetPromptIn):
    """「保存为资产默认」持久化（生成台专用）：把编辑后的提示词写回契约条目。

    与生成时的「本次使用」覆盖相对——本端点只在用户明确点「保存为默认」后调用。
    - character：aid（outline id 或角色名）→ cast.json 该角色 image.prompt/negativePrompt
    - scene|prop：art.json 对应条目 image.prompt/negativePrompt
    - grid：不支持——宫格提示词由全局模板组装（提示词与规则微调弹窗改模板）
    """
    pid = _check_pid(pid)
    root = PROJECTS_DIR / pid
    if not root.is_dir():
        raise HTTPException(404, f"项目不存在：{pid}")
    if kind not in ("character", "scene", "prop", "grid"):
        raise wb_errors.WorkbenchError("CONFIG", f"未知资产类型 {kind}")
    if kind == "grid":
        raise wb_errors.WorkbenchError(
            "CONFIG", "宫格图提示词由全局模板 + 分镜内容组装——到「提示词与规则微调」"
                      "弹窗编辑宫格模板，分镜剧情在分镜台本里改")
    prompt = (body.prompt or "").strip()
    if not prompt:
        raise wb_errors.WorkbenchError("CONFIG", "prompt 不能为空")

    def _apply(hit: dict):
        hit.setdefault("image", {})["prompt"] = prompt
        if body.negativePrompt.strip():
            hit["image"]["negativePrompt"] = body.negativePrompt.strip()

    if kind == "character":
        path = root / "cast.json"
        obj = _read_json(path) or {}
        name_by_id = {}
        outline = _read_json(root / "outline.json")
        if outline:
            name_by_id = {c.get("id"): c.get("name") for c in outline.get("characters", [])}
        target = name_by_id.get(aid) or aid
        hit = next((c for c in obj.get("characters", []) if c.get("name") == target), None)
        if hit is None:
            raise HTTPException(404, f"角色不存在：{aid}")
        _apply(hit)
    elif kind in ("scene", "prop"):
        path = root / "art.json"
        obj = _read_json(path) or {}
        pool = obj.get("scenes" if kind == "scene" else "props", [])
        hit = next((x for x in pool if x.get("id") == aid), None)
        if hit is None:
            raise HTTPException(404, f"{kind} 不存在：{aid}")
        _apply(hit)

    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(obj, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(path)
    log.info("资产默认提示词保存 %s/%s/%s（%d 字）", pid, kind, aid, len(prompt))
    return {"ok": True, "kind": kind, "id": aid}


# ---------- 资料手动维护：上传归一 / 视觉反推 / 字段补全 / 原始 JSON 编辑 ----------

_ASSET_KINDS = ("character", "scene", "prop", "grid")
_PERSONA_KEYS = {"gender", "ageRange", "identity", "appearance",
                 "personality", "temperament", "motivation", "arc"}
# 手动补全白名单（键 → 类型）；character 的 persona.* 自动归位 persona 子对象，结构键一律不动
_PATCH_FIELDS = {
    "character": {"oneLiner": str, "aliases": list,
                  "gender": str, "ageRange": str, "identity": str, "appearance": str,
                  "personality": list, "temperament": str, "motivation": str, "arc": str},
    "scene": {"name": str, "summary": str},
    "prop": {"name": str, "summary": str, "scale": str},
    # 宫格卡分段剧情走 cutTexts（见 asset_patch 的 grid 分支），这里仅占位说明
    "grid": {},
}
_RAW_CONTRACTS = {"cast": "cast.json", "art": "art.json", "outline": "outline.json"}


def _find_asset_entry(root: Path, kind: str, aid: str):
    """按资料库卡 id 定位契约条目 → (path, obj, hit)；character 的 aid 是 outline id 或角色名。"""
    if kind not in _ASSET_KINDS:
        raise wb_errors.WorkbenchError("CONFIG", f"未知资产类型 {kind}")
    if kind == "character":
        path, obj = root / "cast.json", _read_json(root / "cast.json") or {}
        name_by_id = {}
        outline = _read_json(root / "outline.json")
        if outline:
            name_by_id = {c.get("id"): c.get("name") for c in outline.get("characters", [])}
        target = name_by_id.get(aid) or aid
        hit = next((c for c in obj.get("characters", []) if c.get("name") == target), None)
    elif kind in ("scene", "prop"):
        path, obj = root / "art.json", _read_json(root / "art.json") or {}
        pool = obj.get("scenes" if kind == "scene" else "props", [])
        hit = next((x for x in pool if x.get("id") == aid), None)
    else:  # grid：aid = 段 id → storyboard.json segment
        path, obj = root / "storyboard.json", _read_json(root / "storyboard.json") or {}
        hit = None
        for epj in obj.get("episodes", []):
            for seg in epj.get("segments", []):
                if seg.get("id") == aid:
                    hit = seg
                    break
    if hit is None:
        raise HTTPException(404, f"资产不存在：{kind}/{aid}")
    return path, obj, hit


def _write_json_atomic(path: Path, obj) -> None:
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(obj, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(path)


def _pick_vision_provider() -> dict:
    """挑识图档案：当前档案勾了「支持识图」优先，否则第一个可用的多模态档案。"""
    data = settings.load()
    active = next((p for p in data["providers"] if p.get("id") == data.get("active_id")), None)
    if active and active.get("multimodal") and active.get("valid", True):
        return active
    for p in data["providers"]:
        if p.get("multimodal") and p.get("valid", True):
            return p
    raise wb_errors.WorkbenchError(
        "CONFIG", "没有勾选「支持识图」的 LLM 档案——到设置页编辑任一档案勾选后重试")


def _extract_json_obj(text: str) -> dict:
    """宽容解析 LLM 输出里的 JSON 对象（容忍代码围栏与前后杂文）。"""
    t = str(text or "").strip()
    if t.startswith("```"):
        t = t.strip("`")
        if t[:4].lower() == "json":
            t = t[4:]
        t = t.strip()
    try:
        obj = json.loads(t)
    except json.JSONDecodeError:
        m = re.search(r"\{.*\}", t, re.S)
        if not m:
            raise
        obj = json.loads(m.group(0))
    return obj if isinstance(obj, dict) else {}


@app.post("/api/library/{pid}/asset/{kind}/{aid}/upload")
async def asset_upload_image(pid: str, kind: str, aid: str, file: UploadFile = File(...)):
    """手动上传图片，与自动出图**同一版本链归一**：
    文件落 projects/<pid>/images/<kind>/，history 追加 {file, seed:None, ts}，file 指向最新——
    版本链/设为当前/历史展示全部复用既有机制，无特殊分支。"""
    pid = _check_pid(pid)
    root = PROJECTS_DIR / pid
    if not root.is_dir():
        raise HTTPException(404, f"项目不存在：{pid}")
    path, obj, hit = _find_asset_entry(root, kind, aid)
    data = await file.read()
    if not data or len(data) > 20 * 1024 * 1024:
        raise wb_errors.WorkbenchError("CONFIG", "图片为空或超过 20MB")
    suffix = Path(file.filename or "").suffix.lower()
    if suffix not in (".png", ".jpg", ".jpeg", ".webp", ".gif"):
        raise wb_errors.WorkbenchError("CONFIG", f"不支持的图片格式：{suffix or '(无后缀)'}")
    safe_aid = re.sub(r"[^0-9A-Za-z_-]+", "-", aid).strip("-") or "asset"
    out_dir = root / "images" / kind
    out_dir.mkdir(parents=True, exist_ok=True)
    fname = f"manual-{safe_aid}-{_time.strftime('%Y%m%d-%H%M%S')}{suffix}"
    (out_dir / fname).write_bytes(data)
    rel = f"images/{kind}/{fname}"
    from pipeline.imgqueue import _append_history, _archive_displaced, _now
    # 被替换的旧当前图兜底入链（2026-11-30 用户反馈「上传/重生成后旧版本消失」）
    _cur = hit.get("gridImage") if kind == "grid" else (hit.get("image") or {}).get("file")
    _archive_displaced(hit, _cur, root)
    _append_history(hit, [{"file": rel, "seed": None, "ts": _now()}])
    if kind == "grid":
        hit["gridImage"] = rel
    else:
        hit.setdefault("image", {})["file"] = rel
    _write_json_atomic(path, obj)
    log.info("手动上传归一 %s/%s/%s → %s", pid, kind, aid, rel)
    return {"ok": True, "file": rel, "kind": kind, "id": aid}


class AssetReverseIn(BaseModel):
    file: str = ""    # 指定图片（项目相对路径）；空 = 当前 image.file / gridImage


@app.post("/api/library/{pid}/asset/{kind}/{aid}/reverse")
def asset_reverse_prompt(pid: str, kind: str, aid: str, body: AssetReverseIn | None = None):
    """视觉反推：用「支持识图」的 LLM 档案看图反推文生图提示词。
    只返回文本由用户编辑确认，不直接写契约（落盘走「保存为默认」）。"""
    pid = _check_pid(pid)
    root = PROJECTS_DIR / pid
    if not root.is_dir():
        raise HTTPException(404, f"项目不存在：{pid}")
    _, _, hit = _find_asset_entry(root, kind, aid)
    rel = str(body.file or "").strip() if body else ""
    rel = rel or (hit.get("gridImage") if kind == "grid"
                  else (hit.get("image") or {}).get("file") or "")
    if not rel:
        raise wb_errors.WorkbenchError("CONFIG", "该资产还没有图片——先上传或生成一张")
    img = (root / rel).resolve()
    if not img.is_relative_to(root.resolve()) or not img.is_file():
        raise wb_errors.WorkbenchError("CONFIG", f"图片不存在：{rel}")
    mime = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
            ".webp": "image/webp", ".gif": "image/gif"}.get(img.suffix.lower())
    if not mime:
        raise wb_errors.WorkbenchError("CONFIG", f"不支持的图片格式：{img.suffix}")
    import base64 as _b64
    b64 = _b64.b64encode(img.read_bytes()).decode("ascii")

    provider = _pick_vision_provider()
    system = ("你是文生图提示词反推专家。看图反推一条可直接用于文生图的中文提示词："
              "主体特征、构图景别、风格、光照，一段写完；negativePrompt 用英文列应避免的缺陷。"
              "只输出 JSON：{\"prompt\": \"...\", \"negativePrompt\": \"...\"}")
    try:
        text = llm_client.complete(provider, system, "反推这张图片的文生图提示词。",
                                   json_mode=True, images=[(mime, b64)])
        parsed = _extract_json_obj(text)
    except json.JSONDecodeError as e:
        raise wb_errors.WorkbenchError("LLM_CALL", "反推结果不是有效 JSON，可重试一次") from e
    except Exception as e:  # noqa: BLE001
        raise wb_errors.WorkbenchError("LLM_CALL", settings.sanitize_error(str(e))) from e
    prompt = str(parsed.get("prompt") or "").strip()
    neg = str(parsed.get("negativePrompt") or "").strip()
    if not prompt:
        raise wb_errors.WorkbenchError("LLM_CALL", "反推结果缺少 prompt——重试或换档案")
    log.info("视觉反推 %s/%s/%s（%s，%d 字）", pid, kind, aid, provider.get("id"), len(prompt))
    return {"ok": True, "prompt": prompt, "negativePrompt": neg, "provider": provider.get("id")}


class AssetPatchIn(BaseModel):
    fields: dict


def _distill_style_text(root: Path) -> dict:
    """锚点图 → 画风文本蒸馏（2026-11-30 设计定案：画风唯一生成通道 = style.anchor
    文本，锚图永不进出图 refs——图像 conditioning 内容+风格不可分，人物特写/截图类
    锚图必然把人脸/水印信号带进所有 kind 的出图。蒸馏把「图」转成「文本」，污染在
    结构上不可能）。无锚图 / 无识图档案 / LLM 失败 → 诚实返回原因，不编造不阻断。"""
    pj = _read_json(root / "project.json") or {}
    style = pj.get("style") or {}
    rel = str(style.get("anchor_file") or "").strip()
    if not rel:
        return {"ok": False, "reason": "no_anchor_file"}
    img = root / rel
    if not img.is_file():
        return {"ok": False, "reason": f"anchor_file_missing:{rel}"}
    mime = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
            ".webp": "image/webp"}.get(img.suffix.lower())
    if not mime:
        return {"ok": False, "reason": f"unsupported_format:{img.suffix}"}
    provider = _pick_vision_provider()
    if not provider:
        return {"ok": False, "reason": "no_vision_provider"}
    import base64 as _b64
    b64 = _b64.b64encode(img.read_bytes()).decode("ascii")
    system = ("你是美术指导。这张图只作为画风参考素材——**忽略画面里的具体人物/物体/"
              "文字/水印/UI**，从中提炼纯画风描述：媒介与渲染质感、光影、调色、线条、"
              "颗粒/柔焦等。输出一段可直接拼进文生图提示词的英文画风描述（60-90 词），"
              "禁止描述画面内容主体（人/物/场景布局）。只输出 JSON：{\"style\": \"...\"}")
    try:
        text = llm_client.complete(provider, system, "提炼这张参考图的画风。",
                                   json_mode=True, images=[(mime, b64)])
        parsed = _extract_json_obj(text)
    except Exception as e:  # noqa: BLE001
        raise wb_errors.WorkbenchError("LLM_CALL", settings.sanitize_error(str(e))) from e
    style_text = str(parsed.get("style") or "").strip()
    if not style_text:
        raise wb_errors.WorkbenchError("LLM_CALL", "蒸馏结果缺少 style——重试或换识图档案")
    pj.setdefault("style", {})["anchor"] = style_text
    (root / "project.json").write_text(
        json.dumps(pj, ensure_ascii=False, indent=1), encoding="utf-8")
    log.info("画风蒸馏 %s（%s，%d 字）——锚图仅作蒸馏输入，不再进生成 refs",
             root.name, provider.get("id"), len(style_text))
    return {"ok": True, "style": style_text, "provider": provider.get("id")}


@app.post("/api/style-anchor/distill/{pid}")
def style_anchor_distill(pid: str):
    """锚点图 → 画风文本蒸馏（旧项目补蒸馏；文本已存在时覆盖为最新蒸馏结果）。"""
    pid = _check_pid(pid)
    root = PROJECTS_DIR / pid
    if not root.is_dir():
        raise HTTPException(404, f"项目不存在：{pid}")
    return _distill_style_text(root)


@app.post("/api/library/{pid}/asset/{kind}/{aid}/patch")
def asset_patch(pid: str, kind: str, aid: str, body: AssetPatchIn):
    """资料手动补全：白名单字段浅合并写回契约（persona.* 自动归位）。
    结构键（image/history/anchors/usage…）不在白名单，人工编辑不可能破坏契约结构。"""
    pid = _check_pid(pid)
    root = PROJECTS_DIR / pid
    if not root.is_dir():
        raise HTTPException(404, f"项目不存在：{pid}")
    path, obj, hit = _find_asset_entry(root, kind, aid)
    fields = dict(body.fields or {})
    if kind == "grid":
        # 宫格分段剧情：按行写回每个 cut 的来源字段（frame/action/dialogue），不新增结构键
        texts = fields.pop("cutTexts", None)
        if texts is not None:
            if not isinstance(texts, list) or not all(isinstance(x, str) for x in texts):
                raise wb_errors.WorkbenchError("CONFIG", "分段剧情应为文本数组")
            cuts = [c for c in (hit.get("cuts") or []) if isinstance(c, dict)]
            if len(texts) != len(cuts):
                raise wb_errors.WorkbenchError("CONFIG", f"分段剧情行数 {len(texts)} 与镜头数 {len(cuts)} 不一致")
            for c, txt in zip(cuts, texts):
                key = next((k for k in ("action", "dialogue", "frame") if str(c.get(k) or "").strip()), "frame")
                c[key] = txt.strip()
        if not fields:
            _write_json_atomic(path, obj)
            log.info("资料补全 %s/grid/%s：分段剧情 %d 行", pid, aid, len(texts or []))
            return {"ok": True, "kind": kind, "id": aid}
    for k, v in fields.items():
        if k not in _PATCH_FIELDS.get(kind, {}):
            raise wb_errors.WorkbenchError("CONFIG", f"字段 {k} 不允许补全")
        exp = _PATCH_FIELDS[kind][k]
        if exp is str and not isinstance(v, str):
            raise wb_errors.WorkbenchError("CONFIG", f"字段 {k} 应为字符串")
        if exp is list and not isinstance(v, list):
            raise wb_errors.WorkbenchError("CONFIG", f"字段 {k} 应为列表")
        if k in _PERSONA_KEYS:
            hit.setdefault("persona", {})[k] = v
        else:
            hit[k] = v
    _write_json_atomic(path, obj)
    log.info("资料补全 %s/%s/%s：%s", pid, kind, aid, ",".join(body.fields or {}))
    return {"ok": True, "kind": kind, "id": aid}


class RawJsonIn(BaseModel):
    text: str


@app.get("/api/library/{pid}/raw/{name}")
def library_raw_get(pid: str, name: str):
    """原始契约 JSON 直读（编辑器）：cast/art/outline，文本即 indent=1 已美化格式。"""
    pid = _check_pid(pid)
    if name not in _RAW_CONTRACTS:
        raise HTTPException(404, f"不支持的契约文件 {name}")
    p = PROJECTS_DIR / pid / _RAW_CONTRACTS[name]
    if not p.is_file():
        raise HTTPException(404, f"{_RAW_CONTRACTS[name]} 未生成（对应流水线阶段未完成）")
    return {"name": name, "file": _RAW_CONTRACTS[name], "text": p.read_text(encoding="utf-8")}


@app.put("/api/library/{pid}/raw/{name}")
def library_raw_put(pid: str, name: str, body: RawJsonIn):
    """原始契约 JSON 保存：先 json.loads 校验——坏 JSON 明确拒绝不落盘；统一 indent=1 美化后原子写。"""
    pid = _check_pid(pid)
    if name not in _RAW_CONTRACTS:
        raise HTTPException(404, f"不支持的契约文件 {name}")
    try:
        obj = json.loads(body.text)
    except json.JSONDecodeError as e:
        raise wb_errors.WorkbenchError(
            "CONFIG", f"JSON 解析失败（第 {e.lineno} 行 第 {e.colno} 列）：{e.msg}") from e
    p = PROJECTS_DIR / pid / _RAW_CONTRACTS[name]
    _write_json_atomic(p, obj)
    log.info("契约 JSON 手工保存 %s/%s", pid, _RAW_CONTRACTS[name])
    return {"ok": True, "file": _RAW_CONTRACTS[name]}


_MEDIA_SUFFIX = {".png", ".jpg", ".jpeg", ".webp", ".gif", ".mp4", ".wav", ".mp3"}


@app.get("/api/char-image-template")
def char_image_template_get():
    """角色图三视图要求模板（微调弹窗编辑；空覆盖=内置默认）。"""
    from pipeline.imgqueue import CHAR_SHEET_TEMPLATE_DEFAULT, char_sheet_template
    text = char_sheet_template(PROJECTS_DIR)
    return {"text": text, "isDefault": text == CHAR_SHEET_TEMPLATE_DEFAULT}


@app.put("/api/char-image-template")
def char_image_template_put(body: dict):
    """保存三视图模板（空 = 清空覆盖回退默认）。"""
    from pipeline.imgqueue import save_char_sheet_template, char_sheet_template
    save_char_sheet_template(PROJECTS_DIR, str(body.get("text") or ""))
    return {"ok": True, "text": char_sheet_template(PROJECTS_DIR)}


@app.post("/api/media-services/stop/{kind}")
def media_services_stop(kind: str):
    """UI「终止引擎」：确认孤儿后立刻杀服务进程树（taskkill /t /f），显存立即归还。

    与 restart/{kind} 的区别：不重新拉起——下次生成 ensure_service 自动重拉
    （冷装载慢是代价；孤儿显存优先）。"""
    if kind not in ("image", "video"):
        raise HTTPException(400, f"未知服务类型 {kind}（可选 image/video）")
    from media.media_service_supervisor import kill_by_port
    r = kill_by_port(kind)
    if not r.get("ok"):
        raise HTTPException(404, r.get("msg") or "服务未在跑")
    wb_jobs.logline(f"手动终止 {kind} 引擎（孤儿/用户操作）：{r.get('msg')}")
    return r


_media_health_cache: dict = {"ts": 0.0, "value": None}   # 短缓存：引导页 8s 轮询别反复付探活代价


@app.get("/api/media-services/health")
def media_services_health():
    """双媒体服务探活聚合（执行队列引擎卡数据源）。只探活，不自动拉起。
    性能要点（2026-11-30 用户反馈引导页进入 4 秒）：
    - 本机 Python socket 连未监听端口会挂满 timeout（实测 2s/次，curl 却是毫秒级拒绝）
      → timeout 压到 0.8s，且两路并行探活
    - 显式绕过系统代理（ProxyHandler({})）——127.0.0.1 探活绝不走 HTTP_PROXY
    - 结果缓存 8s（与引导页轮询周期对齐），未启动是常态不必每次实探"""
    import urllib.request
    import concurrent.futures
    now = _time.monotonic()
    if _media_health_cache["value"] is not None and now - _media_health_cache["ts"] < 8.0:
        return _media_health_cache["value"]
    from media.config import load_media_config
    cfg = load_media_config()
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    def probe(kind: str):
        try:
            with opener.open(cfg.base_url(kind) + "/health", timeout=0.5) as resp:
                return kind, {"up": True, **json.loads(resp.read().decode("utf-8"))}
        except Exception as e:                           # noqa: BLE001 —— 未启动/不可达是常态
            return kind, {"up": False, "error": f"{type(e).__name__}: {e}"}

    out = {}
    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as ex:
        for kind, res in ex.map(probe, ("image", "video")):
            out[kind] = res
    # 孤儿判定（2026-11-28 用户定案「UI 时刻能复原引擎任务，孤儿立刻停止」）：
    # 引擎 current.tag（请求随带的 jobId）不在后端 running 集合 → 孤儿。
    running = {str(j.get("jobId")) for j in wb_jobs.list_jobs(limit=50)
               if j.get("status") == "running"}
    for kind in ("image", "video"):
        cur = (out.get(kind) or {}).get("current") or {}
        tag = str(cur.get("tag") or "")
        if out.get(kind, {}).get("up") and tag:
            out[kind]["orphan"] = tag not in running
    _media_health_cache["ts"] = _time.monotonic()
    _media_health_cache["value"] = out
    return out


def _media_env_auto_restart(source: str) -> dict:
    """设置改动（引擎模式 / CF 拉起配置 / 自定义工作流导入删除）→ 自动重启双媒体
    服务使新 spawn env 生效（2026-11-30 用户定案「设置完成需要自动重启」）。

    红线约束：**有任务在跑绝不重启**——running/pending > 0 时转后台线程轮询，
    任务清空后再重启（上限 15 分钟，超时放弃并记日志）。立即重启分支也是先查后动。"""
    import threading
    import time as _t

    log = logging.getLogger("workbench.api")

    def _busy() -> int:
        try:
            jobs = wb_jobs.list_jobs(limit=50)
            return sum(1 for j in jobs
                       if (j.get("status") or "").lower() in ("running", "pending"))
        except Exception:                                  # noqa: BLE001
            return 0                                       # 查询失败按空闲处理（宁可重启）

    def _restart_both() -> dict:
        out: dict = {}
        for kind in ("image", "video"):
            try:
                sup = _make_supervisor(kind)
                sup.stop()
                info = sup.start()
                out[kind] = {"reused": bool(info.get("reused")),
                             "pid": info.get("pid")}
            except Exception as e:                         # noqa: BLE001
                out[kind] = {"error": str(e)[:200]}
        log.info(f"媒体服务已按新设置自动重启（{source}）：{out}")
        return out

    if _busy() == 0:
        # 2026-11-30 深夜改：空闲路径也转后台线程——同步重启（等 /health/live 可达 180s 上限）
        # 曾把 PUT 响应拖到几十秒，前端 toast 与用户后续点击交叉错乱（"切换反了"观感根源之一）。
        threading.Thread(target=_restart_both, daemon=True,
                         name=f"wb-auto-restart-{source}").start()
        return {"restarting": True, "source": source}

    def _wait_then():
        deadline = _t.time() + 900
        while _t.time() < deadline:
            if _busy() == 0:
                _restart_both()
                return
            _t.sleep(5)
        log.warning(f"等任务空闲超时（15 分钟），放弃自动重启媒体服务（{source}）"
                    "——请到设置页手动点重启")

    threading.Thread(target=_wait_then, daemon=True,
                     name=f"wb-auto-restart-{source}").start()
    return {"restarted": False, "deferred": True, "source": source,
            "note": "有任务在跑——任务结束后自动重启（上限 15 分钟）"}


def _make_supervisor(kind: str):
    """按当前配置构造服务监管器（ensure_service 同款参数 + python 解释器）。"""
    from media.config import load_media_config
    from media.media_service_supervisor import MediaServiceSupervisor
    cfg = load_media_config()
    return MediaServiceSupervisor(
        kind, base_url=cfg.base_url(kind), mode=cfg.mode(kind),
        python=(cfg.image_python if kind == "image" else cfg.video_python) or None,
        models_root=cfg.model_assets_root or None,
        input_root=cfg.input_root or None,
        plan=cfg.image_plan if kind == "image" else None,
        megapixels=cfg.image_megapixels if kind == "image" else None,
        startup_timeout_s=180.0)


class GridUseIn(BaseModel):
    use: bool


@app.post("/api/storyboard/{pid}/{sid}/grid-use")
def storyboard_grid_use(pid: str, sid: str, body: GridUseIn):
    """宫格图视频参考开关（2026-12-01 用户定案「使用/未使用」两态）：
    写 seg.gridUse → 同步 h3-prompt.json 该段 shot 的 gridUse/gridRef →
    程序拥有区（参考声明行等）按新参考集重建落盘——下次视频提交声明与注入一致。"""
    pid = _check_pid(pid)
    root = PROJECTS_DIR / pid
    sbp = root / "storyboard.json"
    if not sbp.is_file():
        raise wb_errors.WorkbenchError("FILE", "项目还没有分镜数据")
    sb = json.loads(sbp.read_text(encoding="utf-8"))
    hit = None
    for ep in sb.get("episodes", []):
        for seg in ep.get("segments", []):
            if seg.get("id") == sid:
                hit = seg
                break
    if hit is None:
        raise wb_errors.WorkbenchError("FILE", f"分镜段不存在：{sid}")
    hit["gridUse"] = bool(body.use)
    tmp = sbp.with_suffix(".tmp")
    tmp.write_text(json.dumps(sb, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(sbp)
    # 同步 h3-prompt.json：shot.gridUse/gridRef + 程序拥有区重建
    changed = False
    hp_path = root / "h3-prompt.json"
    if hp_path.is_file():
        doc = json.loads(hp_path.read_text(encoding="utf-8"))
        for sh in (doc.get("shots") or []):
            if sh.get("shotId") == sid:
                sh["gridUse"] = bool(body.use)
                gr = str(hit.get("gridImage") or "")
                sh["gridRef"] = (gr if (body.use and gr
                                        and (root / gr).is_file()) else None)
                changed = True
        if changed:
            from pipeline import h3prompt as _h3p
            _h3p.refresh_program_sections(root, doc, persist=True)
            hp_path.write_text(json.dumps(doc, ensure_ascii=False, indent=1),
                               encoding="utf-8")
    return {"ok": True, "id": sid, "use": bool(body.use),
            "declSynced": bool(changed)}


@app.post("/api/media-services/restart/{kind}")
def media_service_restart(kind: str):
    """重启媒体服务进程（执行队列引擎卡「重启」按钮）：stop → start（等 /health/live）。
    模型装载是惰性的（首图 execute 时才装），本端点秒级返回；重启后首图重付装载时间。"""
    if kind not in ("image", "video"):
        raise HTTPException(400, f"未知服务类型：{kind}（image / video）")
    sup = _make_supervisor(kind)
    sup.stop()                     # 拉起中的进程优雅终止（超时强杀）
    info = sup.start()             # 重新 spawn + 等就绪
    return {"ok": True, "kind": kind, **info}


def _start_backend_heartbeat() -> None:
    """双向恢复·心跳：每 5s touch backend/logs/backend.heartbeat——媒体服务看门狗
    据此判断「后端活着」；丢心跳 + 无重启宽限 = 孤儿 → 服务自杀释放显存。"""
    # 与 logsetup / jobs 共用 WB_DATA_DIR：安装包只读 + 数据目录外置时，心跳仍可写，
    # 否则媒体服务看门狗 35s 后判定孤儿自杀（2026-11-30 分发优化）
    from robust.logsetup import LOG_DIR
    hb = LOG_DIR / "backend.heartbeat"
    hb.parent.mkdir(parents=True, exist_ok=True)
    import threading as _th

    def _loop() -> None:
        while True:
            try:
                hb.touch()
            except Exception:
                pass
            _time.sleep(5)

    _th.Thread(target=_loop, daemon=True, name="wb-heartbeat").start()


_start_backend_heartbeat()


@app.post("/api/system/restart-backend")
def system_restart_backend():
    """自重启后端（App.vue 侧栏「重启」按钮）：派生分离辅助进程——
    1.2s 后强杀当前 uvicorn 进程，再 0.8s 后以同解释器重新拉起 api.py。
    本端点立即返回 200；前端收到后轮询 /api/projects，通了即 location.reload()。"""
    import subprocess
    cur_pid = os.getpid()
    py = sys.executable
    backend_dir = Path(__file__).resolve().parent
    # CREATE_BREAKAWAY_FROM_JOB（2026-11-29）：派生进程必须脱离父 Job Object——
    # 某些宿主（后台任务壳/守护壳）用 kill-on-close Job 包住后端，不加 breakaway
    # 时 helper/新后端随父进程回收被连带全杀（实测两次：重启后服务悄然消失）。
    # 但 Job 未开 BREAKAWAY_OK 时 breakaway 会 WinError 5 拒绝访问（实测 02:36）——
    # 逐级降级：带 breakaway → 不带 NO_WINDOW 组合 → DETACHED 组合，保证必有一档成功。
    BREAKAWAY = 0x01000000
    helper = (
        "import sys,time,subprocess,os\n"
        "pid=int(sys.argv[1]); py=sys.argv[2]; cwd=sys.argv[3]\n"
        "lg=os.path.join(cwd,'logs'); os.makedirs(lg,exist_ok=True)\n"
        "open(os.path.join(lg,'restart.handoff'),'w').close()   # 双向恢复：媒体服务收养宽限标记\n"
        "time.sleep(1.2)\n"
        "subprocess.run(['taskkill','/PID',str(pid),'/F'],capture_output=True,creationflags=0x08000000)\n"
        "time.sleep(0.8)\n"
        "log=open(os.path.join(cwd,'backend_restart.log'),'ab')\n"
        "for fl in (0x08000000|0x00000200|0x01000000, 0x08000000|0x00000200, 0x00000008|0x00000200):\n"
        "    try:\n"
        "        subprocess.Popen([py,'api.py'],cwd=cwd,stdout=log,stderr=subprocess.STDOUT,creationflags=fl)\n"
        "        break\n"
        "    except OSError:\n"
        "        continue\n"
    )
    last_err = None
    for fl in (0x08000000 | 0x00000200 | BREAKAWAY,          # NO_WINDOW|NEW_GROUP|BREAKAWAY
               0x08000000 | 0x00000200,                      # NO_WINDOW|NEW_GROUP（Job 禁 breakaway 时）
               0x00000008 | 0x00000200):                     # DETACHED|NEW_GROUP（最后兜底）
        try:
            subprocess.Popen([py, "-c", helper, str(cur_pid), py, str(backend_dir)],
                             cwd=str(backend_dir), creationflags=fl, close_fds=True)
            return {"ok": True, "msg": "backend restarting in ~2s; poll /api/projects then reload"}
        except OSError as e:
            last_err = e
    raise wb_errors.WorkbenchError("INTERNAL", f"重启派生失败（所有 creationflags 组合被拒）：{last_err}")


@app.get("/api/media/{pid}/{fpath:path}")
def media_file(pid: str, fpath: str):
    """项目产物文件直读（编排库卡片显示真图）：projects/<pid>/<fpath>。
    守卫：pid 合法 + 目标必须 resolve 在项目目录内 + 只允许媒体后缀（防穿越/防任意读）。"""
    pid = _check_pid(pid)
    root = (PROJECTS_DIR / pid).resolve()
    if not root.is_dir():
        raise HTTPException(404, f"项目不存在：{pid}")
    # 下载软件（迅雷/IDM）按 URL 扩展名嗅探：前端 blob 拉流请求伪装后缀 ".s"
    # （…/E01-01.mp4.s）——这里剥掉再落盘定位，URL 不再以 .mp4 结尾（2026-11-29）
    if fpath.endswith(".s"):
        fpath = fpath[:-2]
    target = (root / fpath).resolve()
    if not target.is_relative_to(root):
        raise HTTPException(400, "路径越界（禁止穿越项目目录）")
    if target.suffix.lower() not in _MEDIA_SUFFIX:
        raise HTTPException(400, f"不支持的文件类型：{target.suffix or '(无后缀)'}")
    if not target.is_file():
        raise HTTPException(404, f"文件不存在：{fpath}")
    from fastapi.responses import FileResponse
    mt = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".webp": "image/webp",
          ".gif": "image/gif", ".mp4": "video/mp4", ".wav": "audio/wav", ".mp3": "audio/mpeg"}
    return FileResponse(target, media_type=mt[target.suffix.lower()])


@app.get("/api/media-probe/{pid}/{fpath:path}")
def media_probe(pid: str, fpath: str):
    """媒体文件存在性探测（JSON 应答）：审片成片探测用——不走 video/mp4 响应，
    避免下载软件（迅雷/IDM）嗅探 Range+媒体类型弹窗拦截（2026-11-29）。"""
    pid = _check_pid(pid)
    root = (PROJECTS_DIR / pid).resolve()
    target = (root / fpath).resolve()
    ok = root.is_dir() and target.is_relative_to(root) and target.is_file() \
        and target.suffix.lower() in _MEDIA_SUFFIX
    return {"ok": ok, "size": target.stat().st_size if ok else 0}


@app.get("/api/media-stream/{pid}/{fpath:path}")
def media_stream(pid: str, fpath: str):
    """视频拉流端点（前端 blob 播放专用，2026-11-29 反 IDM 拦截）：
    - content-type 用 application/octet-stream（不是 video/mp4）——IDM 网络层
      按媒体类型嗅探失效；
    - 前端请求 URL 伪装后缀 ".s"（…/E01-01.mp4.s）——URL 扩展名匹配失效；
    - 消费方一律 fetch→blob→objectURL（Initiator=blob，IDM 钩子不识别）。
    守卫与 media_file 相同。"""
    pid = _check_pid(pid)
    root = (PROJECTS_DIR / pid).resolve()
    if not root.is_dir():
        raise HTTPException(404, f"项目不存在：{pid}")
    if fpath.endswith(".s"):
        fpath = fpath[:-2]
    target = (root / fpath).resolve()
    if not target.is_relative_to(root):
        raise HTTPException(400, "路径越界（禁止穿越项目目录）")
    if target.suffix.lower() not in _MEDIA_SUFFIX:
        raise HTTPException(400, f"不支持的文件类型：{target.suffix or '(无后缀)'}")
    if not target.is_file():
        raise HTTPException(404, f"文件不存在：{fpath}")
    from fastapi.responses import FileResponse
    return FileResponse(target, media_type="application/octet-stream")


# ---------- 外部物料往返（导出完整物料包 / 导入回填，pipeline.exim） ----------

@app.get("/api/history/{pid}/{stage}")
def history_list(pid: str, stage: str):
    """阶段产物历史版本列表（新→旧）。"""
    _check_pid(pid)
    from pipeline import history as wb_history
    return {"history": wb_history.list_history(novel.project_dir(pid), stage)}


@app.get("/api/history/{pid}/{stage}/{fname}")
def history_read(pid: str, stage: str, fname: str):
    """读取某历史版本内容。"""
    _check_pid(pid)
    from pipeline import history as wb_history
    return wb_history.read_history_file(novel.project_dir(pid), stage, fname)


@app.post("/api/history/{pid}/{stage}/{fname}/restore")
def history_restore(pid: str, stage: str, fname: str):
    """还原历史版本（当前值自动留档，还原动作可撤销）。"""
    _check_pid(pid)
    from pipeline import history as wb_history
    return wb_history.restore(novel.project_dir(pid), stage, fname)


@app.get("/api/export/{pid}")
def export_bundle(pid: str):
    """导出完整物料包（一段 JSON 合并全部契约 + pending 待生成清单），下载 attachment。

    用户拿去外部模型生成全部物料；生成完把产物引用/base64 填回包里走 POST /api/import/{pid}。
    """
    pid = _check_pid(pid)
    root = PROJECTS_DIR / pid
    if not root.is_dir():
        raise HTTPException(404, f"项目不存在：{pid}")
    zpath = exim.export_zip(pid)
    from urllib.parse import quote
    from fastapi.responses import FileResponse
    # header 只认 latin-1：中文文件名全部走 RFC 5987 filename* 编码，ASCII 名做 fallback
    ascii_name = zpath.name.encode("ascii", "ignore").decode() or "bundle.zip"
    encoded = quote(zpath.name)
    return FileResponse(zpath, media_type="application/zip",
                        headers={"Content-Disposition":
                                 f"attachment; filename=\"{ascii_name}\"; "
                                 f"filename*=UTF-8''{encoded}"})


@app.get("/api/mmxpack/{pid}")
def export_mmxpack(pid: str, ep: int | None = None):
    """导出 MiniMax H3 Director 导演包（*.mmxpack.zip）：段→素材组、Picture 槽位同源。

    ep 省略=全部剧集；只影响导出范围，不改项目契约。文件名走 RFC 5987（中文项目名）。
    """
    pid = _check_pid(pid)
    root = PROJECTS_DIR / pid
    if not root.is_dir():
        raise HTTPException(404, f"项目不存在：{pid}")
    from pipeline import mmxpack
    zpath = mmxpack.export_mmxpack(pid, episode=ep)
    from urllib.parse import quote
    from fastapi.responses import FileResponse
    name = f"{pid}-director-{ep if ep is not None else 'all'}.mmxpack.zip"
    ascii_name = name.encode("ascii", "ignore").decode() or "director.mmxpack.zip"
    return FileResponse(zpath, media_type="application/zip",
                        headers={"Content-Disposition":
                                 f"attachment; filename=\"{ascii_name}\"; "
                                 f"filename*=UTF-8''{quote(name)}"})


@app.post("/api/import/{pid}")
async def import_bundle(pid: str, pack_file: UploadFile | None = File(None), bundle: str | None = Form(None)):
    """导入物料包（body=bundle 本体）：白名单回填产物引用 + 可选内容覆盖（过质量门）。

    只接受 file / frameFile / 配音 file 等产物引用字段（含 base64 物料 → imports/）；
    内容覆盖（cast/art/storyboard_override）必须过本项目对应质量门；出生设定永不被覆盖。
    """
    pid = _check_pid(pid)
    root = PROJECTS_DIR / pid
    if not root.is_dir():
        raise HTTPException(404, f"项目不存在：{pid}")
    import tempfile, os as _os
    tmp = Path(tempfile.gettempdir()) / f"import-{pid}-{int(_time.time())}.zip"
    if pack_file is not None:
        tmp.write_bytes(await pack_file.read())
    elif bundle:
        tmp.write_text(bundle, encoding="utf-8")
    else:
        raise wb_errors.WorkbenchError("CONFIG", "缺少物料包（zip 文件或 JSON 文本）")
    try:
        return exim.import_zip(pid, tmp)
    except wb_errors.WorkbenchError as e:
        # 结构化透传（dict detail → http_error_handler 原样返回 code/hint/detail）——
        # 此前 str() 降级后 from_message 推断把 FILE 误归 INTERNAL
        raise HTTPException(e.status, {"code": e.code, "hint": e.hint, "detail": e.detail}) from e
    except Exception as e:  # noqa: BLE001
        raise wb_errors.classify(e) from e
    finally:
        tmp.unlink(missing_ok=True)


# ---------- 长任务 job 机制（POST 建任务后台线程跑，GET 轮询进度/日志流/错误） ----------

JOB_KINDS = ("pipeline", "imgqueue", "gridplan", "compose", "submission",
             "h3prompt_batch")   # voice 已移出主链（H3 直出声音）


class JobIn(BaseModel):
    kind: str                       # pipeline | imgqueue | compose | submission
    project: str
    params: dict = {}
    minimal: bool = False           # pipeline/script 专用：极简验收档（params.minimal 优先）


@app.post("/api/jobs")
def jobs_create(body: JobIn):
    """job 化启动：返回 {job_id, taskId}，前端轮询 GET /api/jobs/{job_id}。"""
    if body.kind not in JOB_KINDS:
        raise HTTPException(400, f"未知 job 类型 {body.kind}（可选：{'/'.join(JOB_KINDS)}）")
    _check_pid(body.project)        # job 隔离：project 显式携带且合法（worker 全程按它读写）
    params = dict(body.params or {})
    params.setdefault("minimal", body.minimal)
    job = wb_jobs.submit(body.kind, body.project,
                         lambda: _dispatch_job(body.kind, body.project, params),
                         stage=params.get("stage"), params=params)
    return {"job_id": job["jobId"], "taskId": job["taskId"], "kind": job["kind"],
            "project": job["project"], "stage": job["stage"], "status": job["status"]}


@app.get("/api/jobs")
def jobs_list(project: str | None = None, limit: int = 20):
    """最近任务列表（崩溃后恢复轮询 / 排障）。顺手 touch_ui()：通知双通道去重——
    UI 在线（页面开着，浏览器/exe 都算）时后端不发 WinRT Toast，由前端 Web Notification 负责。"""
    try:
        from glue.notify import touch_ui
        touch_ui()
    except Exception:                                      # noqa: BLE001
        pass
    return {"jobs": wb_jobs.list_jobs(project, limit)}


# ---------- 全局通知设置（Windows 标准通知渠道 2026-11-29） ----------

@app.get("/api/media/videoplans")
def media_video_plans():
    """视频工作流档案清单（2026-12-01 命名档案：官方长视频/极速视频）——生成设置下拉。

    档案取代旧 plan 文件名直选：official=builtin 冻结图；custom=设置页导入的
    自定义 API 工作流（极速视频 DWD）。default=设置页选的通用默认。"""
    from config import workflow_profiles as wfp
    plans = [{"name": p["id"], "workflow": p["name"], "label": p["name"],
              "source": p["source"]} for p in wfp.list_profiles("video")]
    return {"plans": plans, "default": wfp.get_default("video")}


@app.get("/api/settings/notify")
def notify_settings_get():
    try:
        from glue.notify import _config
        return _config()
    except Exception:                                      # noqa: BLE001
        return {"enabled": True, "on_job_done": True, "on_job_error": True,
                "on_engine_event": False}


@app.put("/api/settings/notify")
def notify_settings_put(body: dict):
    from config import settings as wb_settings
    data = wb_settings.load()
    cur = data.get("notify") or {}
    cur.update({k: bool(v) for k, v in (body or {}).items()
                if k in ("enabled", "on_job_done", "on_job_error", "on_engine_event")})
    data["notify"] = cur
    wb_settings.save(data)
    return cur


# ---- 模型设置（设置页入口；默认项目内 models/ + ComfyUI 目录结构） ----


@app.get("/api/settings/models")
def model_settings_get():
    from config import model_settings as ms
    return ms.view()


# ---- 服务模式（2026-11-30：设置勾选本地服务模式，支持浏览器/局域网访问 9100）----

@app.get("/api/settings/server-mode")
def server_mode_get():
    from config import server_settings as ss
    return {**ss.load(), "lan_addresses": ss.lan_addresses(9100),
            "host": ss.host(), "env_override": bool(os.environ.get("WB_HOST"))}


class ServerModeIn(BaseModel):
    lan_mode: bool


@app.put("/api/settings/server-mode")
def server_mode_put(body: ServerModeIn):
    """保存服务模式；**重启后端后生效**（host 绑定在启动时决定）。"""
    from config import server_settings as ss
    return {**ss.save(body.lan_mode), "restart_required": True,
            "lan_addresses": ss.lan_addresses(9100)}


# ---- 生成引擎模式（2026-11-30「CF API 交互模式」：编译图投用户自己的 ComfyUI）----

@app.get("/api/settings/engine-mode")
def engine_mode_get():
    from config import engine_mode as em
    return em.load()


class EngineModeIn(BaseModel):
    mode: str
    base_url: str = ""


@app.put("/api/settings/engine-mode")
def engine_mode_put(body: EngineModeIn):
    """保存引擎模式；自动重启媒体服务使新 spawn env 生效（有任务在跑则等空闲再重启）。"""
    from config import engine_mode as em
    try:
        data = em.save({"mode": body.mode, "base_url": body.base_url})
    except ValueError as e:
        raise wb_errors.WorkbenchError("CONFIG", str(e))
    restart = _media_env_auto_restart("engine-mode")
    return {"ok": True, **data, **restart}


@app.post("/api/settings/engine-selfcheck")
def engine_selfcheck(body: dict):
    """对目标 ComfyUI 逐类核对工作流节点与模型文件在位情况（object_info）。"""
    from media.plan_export import selfcheck_external
    url = str((body or {}).get("base_url") or "")
    try:
        return selfcheck_external(url)
    except ValueError as e:
        raise wb_errors.WorkbenchError("CONFIG", str(e))


@app.get("/api/engine/workflow/{kind}/export")
def engine_workflow_export(kind: str):
    """导出 CF 可导入的工作流（ComfyUI API 格式 JSON；0.46.x 前端可直接加载）。"""
    if kind not in ("image", "video"):
        raise wb_errors.WorkbenchError("CONFIG", f"未知工作流类型 {kind!r}")
    from media.plan_export import export_workflow_api
    try:
        exp = export_workflow_api(kind)
    except Exception as e:                                 # noqa: BLE001
        raise wb_errors.WorkbenchError("FILE", f"导出失败：{e}")
    return JSONResponse(content=exp, headers={
        "Content-Disposition":
            f'attachment; filename="workbench-{kind}-workflow.api.json"'})



# ---- 导入自定义工作流（2026-11-30「工作流导入入口」：用户改好的 API 格式图回来接）----

class CustomWorkflowIn(BaseModel):
    workflow_text: str


@app.get("/api/engine/custom-workflow/{kind}")
def custom_workflow_get(kind: str):
    """导入状态（meta/classes/warnings/placeholders；不含工作流本体）。"""
    from config import custom_workflow as cw
    return cw.status(kind)


@app.put("/api/engine/custom-workflow/{kind}")
def custom_workflow_put(kind: str, body: CustomWorkflowIn):
    """导入用户工作流（质量门：API 格式 + {{PROMPT}} 必填；警告不拦）。"""
    from config import custom_workflow as cw
    try:
        r = cw.save(kind, body.workflow_text)
    except ValueError as e:
        raise wb_errors.WorkbenchError("CONFIG", str(e))
    r.update(_media_env_auto_restart(f"custom-workflow/{kind}"))
    return r


@app.delete("/api/engine/custom-workflow/{kind}")
def custom_workflow_delete(kind: str):
    from config import custom_workflow as cw
    try:
        r = cw.delete(kind)
    except ValueError as e:
        raise wb_errors.WorkbenchError("CONFIG", str(e))
    r.update(_media_env_auto_restart(f"custom-workflow/{kind}/delete"))
    return r


# ---- ComfyUI 自动拉起（2026-11-30 用户定案：comfyapi 模式不用先手动开 CF） ----

class ComfyLauncherIn(BaseModel):
    install_dir: str | None = None
    extra_args: str | None = None
    enabled: bool | None = None


@app.get("/api/engine/comfy-launcher")
def comfy_launcher_get():
    """拉起配置 + 实时状态（可达性 / 记录 pid / 入口探测）。"""
    from config import comfy_launcher as cl
    from h3_shared.comfy_autolaunch import detect_entry
    from config.engine_mode import load as _em_load
    cfg = cl.load()
    det = {"mode": "none", "cmd_hint": "", "notes": []}
    if cfg["install_dir"]:
        p = Path(cfg["install_dir"])
        if p.is_dir():
            det = detect_entry(p)
        else:
            det = {"mode": "none", "cmd_hint": "", "notes": ["目录不存在"]}
    st = {}
    try:
        from h3_shared.comfy_autolaunch import status as _st
        st = _st(_em_load()["base_url"])
    except Exception as e:                                 # noqa: BLE001
        st = {"reachable": False, "error": str(e)}
    return {"ok": True, **cfg, "entry": det, "status": st}


@app.put("/api/engine/comfy-launcher")
def comfy_launcher_put(body: ComfyLauncherIn):
    from config import comfy_launcher as cl
    try:
        data = cl.save(body.model_dump(exclude_none=True))
    except ValueError as e:
        raise wb_errors.WorkbenchError("CONFIG", str(e))
    restart = _media_env_auto_restart("comfy-launcher")
    return {"ok": True, **data, **restart}


@app.post("/api/engine/comfy-launcher/start")
def comfy_launcher_start():
    """立即拉起 ComfyUI 并等端口就绪（首次启动可能 1-3 分钟）。"""
    from config import comfy_launcher as cl
    from config.engine_mode import load as _em_load
    from h3_shared.comfy_autolaunch import ensure_running
    cfg = cl.load()
    if not cfg["install_dir"]:
        raise wb_errors.WorkbenchError("CONFIG", "请先填 ComfyUI 安装目录")
    try:
        r = ensure_running(_em_load()["base_url"], Path(cfg["install_dir"]),
                           extra_args=cfg["extra_args"], wait_s=240.0,
                           auto=False)   # 用户手动拉起 = 保持驻留意图，看门狗不回收
    except Exception as e:                                 # noqa: BLE001
        raise wb_errors.classify(e)
    return {"ok": True, **r}


@app.post("/api/engine/comfy-launcher/stop")
def comfy_launcher_stop():
    from h3_shared.comfy_autolaunch import stop
    try:
        return {"ok": True, **stop()}
    except Exception as e:                                 # noqa: BLE001
        raise wb_errors.classify(e)


# ---- 工作流档案（2026-12-01「命名档案 + 通用默认 + 生成级切换」） ----

@app.get("/api/engine/workflow-profiles")
def workflow_profiles_get():
    """每个 kind 的档案清单 + 当前通用默认（设置页/生成台共用）。"""
    from config import workflow_profiles as wfp
    return {"ok": True, **wfp.summary()}


class WorkflowDefaultIn(BaseModel):
    kind: str      # video / image
    id: str        # official / sigma / custom


@app.put("/api/engine/workflow-defaults")
def workflow_defaults_put(body: WorkflowDefaultIn):
    """设置通用默认工作流（生成时未单独指定就用它）。"""
    from config import workflow_profiles as wfp
    if body.kind not in ("video", "image"):
        raise wb_errors.WorkbenchError("CONFIG", f"未知类型 {body.kind!r}（video/image）")
    try:
        return wfp.set_default(body.kind, body.id)
    except ValueError as e:
        raise wb_errors.WorkbenchError("CONFIG", str(e))


@app.put("/api/settings/models")
def model_settings_put(body: dict):
    """保存模型设置并回写工作流 plan（模型 / LoRA 真实生效）；需重启媒体服务。"""
    from config import model_settings as ms
    try:
        return ms.save(body or {})
    except (ValueError, OSError) as e:
        raise wb_errors.WorkbenchError("CONFIG", str(e))


@app.post("/api/settings/models/reset-plan")
def model_settings_reset_plan(body: dict):
    """重置某工作流：清掉用户对该工作流模型的覆盖，plan JSON 还原为出厂 .bak。"""
    from config import model_settings as ms
    kind, plan = str((body or {}).get("kind") or ""), str((body or {}).get("plan") or "")
    if not kind or not plan:
        raise wb_errors.WorkbenchError("CONFIG", "请指定 kind 和 plan")
    try:
        return {"ok": True, **ms.reset_plan(kind, plan)}
    except (ValueError, OSError) as e:
        raise wb_errors.WorkbenchError("CONFIG", str(e))


@app.post("/api/settings/models/init-dirs")
def model_settings_init_dirs(body: dict | None = None):
    """在模型根下创建 ComfyUI 结构目录（不改动已有文件）。"""
    from config import model_settings as ms
    root = (body or {}).get("root") if body else None
    return {"ok": True, "created": ms.ensure_dirs(root)}


@app.post("/api/settings/models/link")
def model_settings_link(body: dict):
    """从外部 ComfyUI 模型仓零拷贝链接（Windows junction）到项目内模型根。"""
    from config import model_settings as ms
    source = str((body or {}).get("source") or "")
    if not source:
        raise wb_errors.WorkbenchError("CONFIG", "请先填写外部 ComfyUI 模型仓目录")
    try:
        return {"ok": True, **ms.link_from(source, (body or {}).get("root"))}
    except (ValueError, OSError) as e:
        raise wb_errors.WorkbenchError("CONFIG", str(e))


@app.get("/api/jobs/{job_id}")
def jobs_status(job_id: str):
    """job 轮询端点：progress={stage,step,done,total,detail} + log 流 + error={code,hint,detail}。"""
    job = wb_jobs.get(job_id)
    if job is None:
        raise HTTPException(404, f"job 不存在或已被清理: {job_id}")
    return job


@app.post("/api/jobs/{job_id}/cancel")
def jobs_cancel(job_id: str):
    """请求停止生成：worker 在安全点（单元边界 / LLM 流 delta 间隙）检查后退出，
    终态 cancelled；已完成单元缓存保留，断点续跑不重复烧 LLM。"""
    r = wb_jobs.request_cancel(job_id)
    if not r.get("ok"):
        raise HTTPException(409, {"code": "CANCEL_NOT_ALLOWED", "hint": r.get("reason", ""),
                                  "detail": r.get("reason", "")})
    return r


@app.post("/api/jobs/{job_id}/rerun")
def jobs_rerun(job_id: str):
    """同参数重跑一个已结束的 job（调度中心「重跑」按钮数据通道）。

    前提：job 行存有 params（jobs_create / submissions 端点都会存）；没有 = 参数不可回放 → 409
    诚实拒绝（指向发起页）。运行中不可重跑；重跑 = 新 job（旧行保留可追溯）。
    断点语义随各自 worker（imgqueue 已完成条目跳过 / submission 断点续跑）。
    """
    old = wb_jobs.get(job_id)
    if old is None:
        raise HTTPException(404, f"job 不存在或已被清理: {job_id}")
    if not old.get("done"):
        raise HTTPException(409, {"code": "RERUN_NOT_ALLOWED", "hint": "任务还在运行——等结束或先停止再重跑",
                                  "detail": "running 任务不可重跑"})
    params = old.get("params")
    if not isinstance(params, dict) or params.get("_too_large"):
        raise HTTPException(409, {"code": "RERUN_NOT_ALLOWED",
                                  "hint": "该任务的完整参数未随任务行留存（参数不可回放）——到对应发起页重新操作",
                                  "detail": f"kind={old.get('kind')} 无可回放 params"})
    kind = old.get("kind")
    if kind not in JOB_KINDS:
        raise HTTPException(400, f"未知 job 类型 {kind}")
    project = old.get("project") or ""
    _check_pid(project)
    replay = dict(params)
    job = wb_jobs.submit(kind, project,
                         lambda: _dispatch_job(kind, project, replay),
                         stage=replay.get("stage"), params=replay,
                         label=(old.get("label") or kind) + " · 重跑")
    return {"job_id": job["jobId"], "taskId": job["taskId"], "kind": job["kind"],
            "project": job["project"], "stage": job["stage"], "status": job["status"],
            "rerun_of": job_id}


def _dispatch_job(kind: str, project: str, params: dict):
    """job worker 分派（wb_jobs 线程里跑：report/note/logline 打点，异常统一分类）。"""
    if kind == "pipeline":
        return _job_pipeline(project, params)
    if kind == "imgqueue":
        return _job_imgqueue(project, params)
    if kind == "gridplan":
        return _job_gridplan(project, params)
    if kind == "compose":
        return _job_compose(project, params)
    if kind == "submission":
        # JOB_KINDS 宣告了 submission 就必须能走（params.submission_id 指定提交）
        sub_id = params.get("submission_id") or ""
        if not sub_id:
            raise wb_errors.WorkbenchError("CONFIG", "kind=submission 需要 params.submission_id（outline/cast/art/script_scenes/storyboard）")
        return _job_submission(project, sub_id, params.get("params") or {},
                               bool(params.get("force")), params.get("only_unit"))
    if kind == "h3prompt_batch":
        # 批量 H3 提示词：params.batch_ids 是逐镜清单（重跑精确重放同一批）
        ids = [str(s) for s in (params.get("batch_ids") or [])]
        if not ids:
            raise wb_errors.WorkbenchError("CONFIG", "kind=h3prompt_batch 需要 params.batch_ids")
        return _job_h3prompt_batch(project, ids, bool(params.get("force")))
    raise wb_errors.WorkbenchError("CONFIG", f"未知 job 类型 {kind}")


def _job_pipeline(pid: str, params: dict) -> dict:
    """固化管线：唯一路径 = submissions_runner（读 registry.json 声明，含 director-assistant 规则链）。

    params.minimal=True 时 script 走极简验收档；params.stage 指定单阶段；缺省自动续跑全链。
    """
    provider = settings.get_active()
    if not provider:
        raise wb_errors.WorkbenchError("CONFIG", "未配置 LLM 档案：请先到设置页添加并激活")

    # 提交注册表顺序（唯一管线，站位已砍）
    from pipeline.submissions.runner import run_submission, load_registry
    reg = load_registry()
    subs = reg.get("submissions", reg) if isinstance(reg, dict) else reg
    sub_list = subs if isinstance(subs, list) else list(subs.values())
    order = [s["id"] for s in sub_list]

    stage = params.get("stage")
    paths = _proj_paths(pid)

    # 产物存在 = 已完成
    output_map = {s["id"]: s.get("output_file", "") for s in sub_list}
    def _done(sid):
        of = output_map.get(sid, "")
        return bool(of) and (paths.get("root", PROJECTS_DIR / pid) / of).is_file()

    if stage:
        if stage not in order:
            raise wb_errors.WorkbenchError("CONFIG", f"未知提交 {stage}（可选：{'/'.join(order)}）")
        todo = [stage]
    else:
        todo = [s for s in order if not _done(s)]
        if not todo:
            return {"ok": True, "stages": [], "message": "全部提交已完成"}

    results = []
    for sid in todo:
        wb_jobs.report(sid, "开始", 0, 0, f"LLM：{provider.get('name', '')}")
        wb_jobs.logline(f"▶ 提交 {sid} 开始（规则链 + 全本小说 → LLM → 质量门）")
        sub_params = dict(params)
        r = submissions_runner.run_submission(pid, sid, provider,
                                              params=sub_params,
                                              force=params.get("force", False))
        wb_jobs.logline(f"✓ 提交 {sid} 过门落盘")
        results.append(r)
    return {"ok": True, "stages": todo, "last": results[-1] if results else None}


# ---------- 提交注册表 + 通用执行器（唯一推荐管线路径；旧 stages.py 保留作对照） ----------

class SubmissionRunIn(BaseModel):
    project: str
    submission_id: str                   # registry.json 里的提交 id（outline/cast/art/script_scenes/storyboard）
    params: dict = {}                    # 运行时覆盖（temperature/max_tokens/seed/size/quality/negative/positive…），不改声明
    force: bool = False                  # True 强制重跑（断点续跑默认跳过已完成部分）


class SubmissionUnitRunIn(BaseModel):
    params: dict = {}
    force: bool = False
    unit_key: str | None = None         # per-shot 提交（h3_prompt）只跑这一镜（导演台「AI 生成 H3 提示词」语义）


def _job_submission(pid: str, sub_id: str, params: dict, force: bool,
                    only_unit: str | None = None) -> dict:
    """提交 job worker：按注册表声明跑一次提交（四件套 → LLM → 声明式门 → 修复 → 落盘）。"""
    provider = settings.get_active()
    if not provider:
        raise wb_errors.WorkbenchError("CONFIG", "未配置 LLM 档案：请先到设置页添加并激活")
    r = submissions_runner.run_submission(pid, sub_id, provider, params=params or {},
                                          force=force, only_unit=only_unit)
    if r.get("skipped"):
        wb_jobs.logline(f"提交 {sub_id}：产物已存在，断点续跑跳过")
    return r


def _job_imgqueue(pid: str, params: dict) -> dict:
    """补齐队列 job worker（真调 pipeline.imgqueue，串行逐张，绝不并行）。

    params.kind = character | scene | prop | grid；params.id 指定单张（资料库单卡「生成图片」），
    已有图的单卡按重生成处理；params.positive/ratio/seed 为本次运行覆盖
    （只随本次生效，不写回契约声明）；params.count>1 = 每条目出 N 张（种子互不相同，
    全部版本 append 进契约条目 history——资料库「生成 ×3」语义，imgqueue.py 已交付）。

    **批量包批（2026-11-28 #3 方案 B）**：params.batch_items=[{kind,id,count,overrides}]
    ——一次 job 串行跑完整个勾选清单，progress = 第 i 条/共 N 条（调度中心显示 1/13）；
    停止 = cancel_check 在条目/每张边界生效，已完成条目保留。前端长循环退役
    （刷新页面/路由切换不再丢批量）。
    """
    from pipeline import imgqueue
    root = novel.project_dir(pid)
    batch = params.get("batch_items") or []
    skip_done = bool(params.get("skip_done"))
    if batch:
        total = len(batch)
        mp = params.get("megapixels")
        results: list[dict] = []
        ok_n = 0
        skip_n = 0
        # skip_done 防呆：按 kind 一次收集「真缺图」清单——已有图的条目直接跳过
        # （未补齐视图勾选状态过期 / 被打断任务续跑时，不重画已完成的；全部重生成视图 skip_done=False 不受影响）
        missing_by_kind: dict[str, set] = {}
        if skip_done:
            for k in {str(it.get("kind") or "character") for it in batch}:
                if k in imgqueue.RATIO:
                    missing_by_kind[k] = {x["id"] for x in imgqueue.collect(root, k, include_done=False)}
        # 断点续跑（2026-11-30 用户反馈「重跑还会重复刚生成的」）：同项目最近 60 分钟内
        # 被重启中断的批量 job，其已完成对象本次自动跳过——兑现失败卡「断点续跑会自动
        # 跳过已完成部分」的承诺（全部视图重跑同样生效；要刻意重画请用单卡重新生成）。
        resume_keys: set[tuple[str, str]] = set()
        try:
            import datetime as _dt
            _now_t = _dt.datetime.now()
            for prev in wb_jobs.list_jobs(project=pid, limit=20):
                _err_code = str((prev.get("error") or {}).get("code") or "")
                _interrupted = prev.get("status") == "error" and _err_code == "INTERRUPTED"
                _cancelled = prev.get("status") == "cancelled"   # 用户手动停止 = 明确想续跑
                if (not _interrupted and not _cancelled) \
                        or not (prev.get("params") or {}).get("batch_items"):
                    continue
                _upt = str(prev.get("updated") or prev.get("ts") or "")
                try:
                    _age_min = (_now_t - _dt.datetime.strptime(_upt[:19], "%Y-%m-%d %H:%M:%S")).total_seconds() / 60
                except ValueError:
                    continue
                if _age_min > 60 or _age_min < 0:
                    continue
                for row in ((prev.get("result") or {}).get("results") or []):
                    if row.get("ok") and row.get("kind") and row.get("id"):
                        resume_keys.add((str(row["kind"]), str(row["id"])))
        except Exception:                                  # noqa: BLE001 —— 续跑探测失败不阻断
            resume_keys = set()
        if resume_keys:
            wb_jobs.logline(f"断点续跑：上次中断批量已完成 {len(resume_keys)} 个对象，本次自动跳过")
        wb_jobs.logline(f"批量包批启动：{total} 个对象（串行逐条"
                        + ("，已有图自动跳过）" if skip_done else "）"))
        for i, it in enumerate(batch, 1):
            wb_jobs.raise_if_cancelled()               # 条目边界安全点
            kind = str(it.get("kind") or "character")
            if kind not in imgqueue.RATIO:
                raise wb_errors.WorkbenchError("CONFIG", f"批量项未知队列类型 {kind}")
            if (kind, str(it.get("id") or "")) in resume_keys:
                skip_n += 1
                wb_jobs.logline(f"[{i}/{total}] {kind} {it.get('id')} 上次中断前已完成——跳过（续跑；要重画请单卡重新生成）")
                continue
            if skip_done and it.get("id") and it.get("id") not in missing_by_kind.get(kind, set()):
                skip_n += 1
                wb_jobs.logline(f"[{i}/{total}] {kind} {it.get('id')} 已有图——跳过（未补齐视图防呆；要重画请用「全部」视图）")
                continue
            ov = it.get("overrides") or {}
            _i, _k = i, kind

            def progress(step_i, step_total, step_id, _i=_i, _k=_k):
                wb_jobs.report("imgqueue", _k, _i, total, f"{step_id}（第 {_i}/{total} 对象）")
                wb_jobs.logline(f"[{_i}/{total}] 出图 {step_i}/{step_total}：{step_id}")

            r = imgqueue.run(root, kind, only_id=it.get("id"),
                             count=int(it.get("count") or 1),
                             prompt_override=ov.get("positive"),
                             ratio=ov.get("ratio"), seed=ov.get("seed"),
                             megapixels=(mp if mp is not None else it.get("megapixels")),
                             progress=progress,
                             cancel_check=wb_jobs.raise_if_cancelled)
            for row in r.get("results", []):
                row.setdefault("kind", kind)
                results.append(row)
                if row.get("ok"):
                    ok_n += 1
                else:
                    wb_jobs.logline(f"✗ [{_i}/{total}] {kind} {row.get('id')} 失败：{str(row.get('error', ''))[:200]}")
        wb_jobs.logline(f"批量包批完成：成功 {ok_n} / 失败 {total - ok_n - skip_n} / 跳过 {skip_n}（对象数 {total}）")
        if any(row.get("ok") and row.get("kind") in ("character", "scene", "prop")
               for row in results):
            _refresh_h3prompt_program_sections(pid, root, {"ok": 1}, "character")
        return {"batch": True, "total": total, "ok": ok_n, "failed": total - ok_n - skip_n,
                "skipped": skip_n,
                "results": results,
                "cancelled": wb_jobs.current_job() is not None
                and (wb_jobs.current_job().get("status") == "cancelled")}

    kind = params.get("kind") or "character"
    if kind not in imgqueue.RATIO:
        raise wb_errors.WorkbenchError("CONFIG", f"未知队列类型 {kind}（可选：{'/'.join(imgqueue.RATIO)}）")
    tier_base = pj.load(root).get("tier_base")     # 面积基准跟项目出生设定（low=128 / hd=512）
    only_id = params.get("id") or None
    count = params.get("count") or 1     # None/0 → 1（缺省单张；>1 = 每条目出 N 张进版本链）
    pending = imgqueue.collect(root, kind, include_done=bool(only_id),
                               count=count if count is not None else 1)
    if only_id:
        pending = [it for it in pending if it["id"] == only_id]
        if not pending:
            return {"kind": kind, "total": 0, "ok": 0, "failed": 0, "results": [],
                    "message": f"队列里没有 id={only_id} 的条目（检查源契约文件）"}
    if not pending:
        return {"kind": kind, "total": 0, "ok": 0, "failed": 0, "results": [],
                "message": "没有待补齐项（对应 JSON 里的图都已生成）"}
    wb_jobs.logline(f"队列 {kind}" + (f" · 单张 {only_id}" if only_id else "")
                    + f"：待出图 {len(pending)} 项（base={tier_base}）")

    def progress(i, total, item_id):
        wb_jobs.report("imgqueue", kind, i, total, item_id)
        wb_jobs.logline(f"出图 {i}/{total}：{item_id}")

    r = imgqueue.run(root, kind, base=tier_base, progress=progress, only_id=only_id,
                     prompt_override=params.get("positive"),
                     ratio=params.get("ratio"), seed=params.get("seed"),
                     count=count, megapixels=params.get("megapixels"),
                     cancel_check=wb_jobs.raise_if_cancelled)   # 停止生成：条目/每张边界安全点（2026-11-27 用户反馈）
    for it in r.get("results", []):
        if not it.get("ok"):
            wb_jobs.logline(f"✗ {it['id']} 失败：{str(it.get('error', ''))[:200]}")
    wb_jobs.logline(f"队列 {kind} 完成：成功 {r['ok']} / 失败 {r['failed']}")
    _refresh_h3prompt_program_sections(pid, root, r, kind)   # 设定图更新 → h3-prompt 程序拥有区落盘刷新（弹窗自动带出）
    return r


def _refresh_h3prompt_program_sections(pid: str, root, r: dict, kind: str) -> None:
    """设定图（人物/场景/道具）出图成功后，刷新 h3-prompt.json 程序拥有区并落盘——
    参考声明行/subject_definitions/retention_analysis 按当前契约（image.file 现存
    指针）重建：弹窗自动带出 @/Picture 对位，视频提交程序门对账不失配。
    失败只告警不阻断（出图本身已成功）。"""
    if kind not in ("character", "scene", "prop") or not (r or {}).get("ok"):
        return
    try:
        docp = (Path(root) / "h3-prompt.json")
        if not docp.is_file():
            return
        doc = h3prompt_mod.load_prompt_doc(root)
        if h3prompt_mod.refresh_program_sections(root, doc, persist=True):
            wb_jobs.logline("h3 提示词参考声明已刷新（设定图生成后自动带出）")
    except Exception as e:  # noqa: BLE001
        wb_jobs.logline(f"⚠ h3 提示词参考声明刷新失败（不阻断）：{str(e)[:160]}")


def _job_gridplan(pid: str, params: dict) -> dict:
    """宫格规划 job worker（2026-11-30 自适应分镜宫格）：逐段 LLM 导演级镜头规划
    → 三道质量门 → storyboard.json segments[].gridPlan（imgqueue kind=grid 出图消费）。"""
    from pipeline import gridplan
    root = novel.project_dir(pid)
    provider = settings.get_active()    # 无档案不报错：程序兜底（cuts 直转 panels，source 诚实标注）
    wb_jobs.report("gridplan", "plan", 0, 1, "宫格规划")
    wb_jobs.logline("宫格规划：逐段 LLM 导演级镜头规划（覆盖率/差异度/连续性三道质量门）")

    def progress(i, total, item_id):
        wb_jobs.report("gridplan", "plan", i, total, item_id)

    r = gridplan.plan_grids(root, provider, progress=progress,
                            cancel_check=wb_jobs.raise_if_cancelled)
    sc = r.get("source_counts") or {}
    wb_jobs.logline(f"宫格规划完成：{r['done']}/{r['total']} 段"
                    + ("，".join(f"{k}={v}" for k, v in sc.items()) or ""))
    return r


@app.get("/api/gridplan/{pid}")
def gridplan_state(pid: str):
    """宫格规划状态（planned/stale/done/total/source）——UI 第 6 阶段徽章数据源。"""
    pid = _check_pid(pid)
    root = novel.project_dir(pid)
    from pipeline import gridplan
    p = root / "storyboard.json"
    if not p.is_file():
        return {"planned": False, "stale": False, "done": 0, "total": 0}
    try:
        return gridplan.state(json.loads(p.read_text(encoding="utf-8")))
    except Exception as e:  # noqa: BLE001
        raise wb_errors.classify(e) from e


@app.get("/api/storyboard-grid-template")
def grid_template_get():
    """分镜宫格出图模板（全局，微调弹窗编辑；空覆盖=内置默认）。"""
    from pipeline import gridplan
    text = gridplan.grid_template(PROJECTS_DIR)
    return {"text": text, "isDefault": text == gridplan.GRID_TEMPLATE_DEFAULT}


@app.put("/api/storyboard-grid-template")
def grid_template_put(body: dict):
    """保存全局宫格模板（空 = 清空覆盖回退默认）。"""
    from pipeline import gridplan
    gridplan.save_grid_template(PROJECTS_DIR, str(body.get("text") or ""))
    return {"ok": True, "text": gridplan.grid_template(PROJECTS_DIR)}


def _job_compose(pid: str, params: dict) -> dict:
    """成片合成 job worker：真调 pipeline.compose（ffmpeg 拼接 + 配音铺轨，零 LLM）。"""
    from pipeline import compose
    root = novel.project_dir(pid)
    ep = int(params.get("ep") or 1)
    wb_jobs.report("compose", "collect", 0, 1, f"第 {ep} 集")
    wb_jobs.logline(f"成片合成 第 {ep} 集：收集 videos/ 视频段")
    r = compose.compose(root, ep)
    for m in r.get("missing", []):
        wb_jobs.logline(f"⚠ {m}")
    if not r.get("ok"):
        raise wb_errors.WorkbenchError("FILE", r.get("error") or "成片合成失败（详见后端日志）")
    wb_jobs.logline(f"合成完成：{r['segments']} 段 · 配音 {r.get('voice_lines', 0)} 行 · "
                    f"{r.get('seconds', 0)}s → {Path(r['final']).name}")
    return r


@app.get("/api/submissions/spec")
def submissions_spec():
    """提交注册表全量暴露：每条提交的规则文件原文/JSON schema/门命令/系统提示词默认——前端微调的数据源。"""
    reg = submissions_runner.load_registry()
    subs = reg.get("submissions", reg) if isinstance(reg, dict) else reg
    out = []
    for s_decl in (subs if isinstance(subs, list) else subs.values()):
        entry = dict(s_decl)
        # 规则原文全文（前端查看/编辑）；解析与运行时一致（skill: 前缀 / rules_dir）
        entry["rules_text"] = {}
        for rp in s_decl.get("rules", []):
            try:
                entry["rules_text"][rp] = submissions_runner.read_rules_text(s_decl, rp)
            except Exception:
                entry["rules_text"][rp] = None
        out.append(entry)
    # 已保存微调（projects/_overrides/<id>.json）：前端重开回显 + 拆分树重跑带 system_prompt 覆盖
    saved = {}
    ovr_dir = Path(__file__).parent / "data" / "overrides"
    if ovr_dir.is_dir():
        for p in ovr_dir.glob("*.json"):
            try:
                saved[p.stem] = json.loads(p.read_text(encoding="utf-8"))
            except Exception:
                pass
    return {"registry": out, "saved": saved,
            "defaults": {"system_prompt": "你是短剧改编管线引擎。严格遵守规则文档；只输出一个 JSON 对象。",
                         "note": "system_prompt 可在项目级(project.json)或提交级(params)覆盖"}}


class SpecSaveIn(BaseModel):
    submission_id: str
    system_prompt: str | None = None
    rules_overrides: dict = {}      # {规则文件名: 覆盖文本}——落 submissions/overrides/


@app.post("/api/submissions/spec")
def submissions_spec_save(body: SpecSaveIn):
    """保存微调：每次保存自动创建版本快照（版本号递增），支持还原到任意版本或原始默认。"""
    import json as _json
    import shutil as _shutil
    ovr_dir = Path(__file__).parent / "data" / "overrides"
    ver_dir = ovr_dir / "versions" / body.submission_id
    ovr_dir.mkdir(parents=True, exist_ok=True)
    ver_dir.mkdir(parents=True, exist_ok=True)

    # 计算下一个版本号
    existing = sorted(ver_dir.glob("v*.json"))
    next_ver = len(existing) + 1

    # 当前值（如果有）先存为历史版本
    cur_path = ovr_dir / f"{body.submission_id}.json"
    if cur_path.is_file():
        cur_data = _json.loads(cur_path.read_text(encoding="utf-8"))
        cur_ver = cur_data.get("version", 0)
        _shutil.copy2(cur_path, ver_dir / f"v{cur_ver}.json")

    # 写新版本
    data = {
        "version": next_ver,
        "system_prompt": body.system_prompt,
        "rules_overrides": body.rules_overrides,
        "updated_at": _time.strftime("%Y-%m-%d %H:%M:%S"),
    }
    cur_path.write_text(_json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    return {"ok": True, "version": next_ver, "saved": str(cur_path)}


@app.get("/api/submissions/spec/{submission_id}/versions")
def submissions_spec_versions(submission_id: str):
    """版本历史列表（新→旧）：[{version, updated_at, system_prompt_preview}]。

    批次④修复：函数内缺少 `import json as _json` → NameError 被自身
    `except Exception: pass` 静默吞掉 → 版本历史永远返回空列表。
    修复 = 与相邻 save/restore 端点同模式，函数首行局部导入 `_json`。
    """
    import json as _json
    import shutil as _shutil
    ovr_dir = Path(__file__).parent / "data" / "overrides"
    ver_dir = ovr_dir / "versions" / submission_id
    if not ver_dir.is_dir():
        return {"versions": []}
    versions = []
    for p in sorted(ver_dir.glob("v*.json"), reverse=True):
        try:
            d = _json.loads(p.read_text(encoding="utf-8"))
            versions.append({
                "version": d.get("version", 0),
                "updated_at": d.get("updated_at", ""),
                "system_prompt_preview": (d.get("system_prompt") or "")[:80],
            })
        except Exception:
            pass
    return {"versions": sorted(versions, key=lambda x: -x["version"])}


@app.post("/api/submissions/spec/{submission_id}/restore")
def submissions_spec_restore(submission_id: str, body: dict):
    """还原：body.version=N 还原到版本 N；body.version="original" 还原到原始默认（清空覆盖）。"""
    import json as _json
    import shutil as _shutil
    ovr_dir = Path(__file__).parent / "data" / "overrides"
    cur_path = ovr_dir / f"{submission_id}.json"
    target = body.get("version")

    if target == "original":
        # 还原原始 = 清空覆盖文件（defaults 从 registry 重新读取）
        if cur_path.exists():
            # 先留档当前版本
            ver_dir = ovr_dir / "versions" / submission_id
            ver_dir.mkdir(parents=True, exist_ok=True)
            existing = sorted(ver_dir.glob("v*.json"))
            if cur_path.is_file():
                cur_data = _json.loads(cur_path.read_text(encoding="utf-8"))
                _shutil.copy2(cur_path, ver_dir / f"v{len(existing)+1}.json")
            cur_path.unlink(missing_ok=True)
        return {"ok": True, "restored": "original"}

    # 还原到指定版本
    ver_file = ovr_dir / "versions" / submission_id / f"v{target}.json"
    if not ver_file.is_file():
        raise HTTPException(404, f"版本 v{target} 不存在")
    if cur_path.is_file():
        cur_data = _json.loads(cur_path.read_text(encoding="utf-8"))
        ver_dir.mkdir(parents=True, exist_ok=True)
        existing = sorted(ver_dir.glob("v*.json"))
        _shutil.copy2(cur_path, ver_dir / f"v{len(existing)+1}.json")
    _shutil.copy2(ver_file, cur_path)
    return {"ok": True, "restored": f"v{target}"}


@app.post("/api/submissions/run")
def submissions_run(body: SubmissionRunIn):
    """提交注册表入口（job 化，带 pid+submission_id）：返回 job_id，前端轮询 GET /api/jobs/{job_id}。"""
    pid = _check_pid(body.project)
    try:
        submissions_runner.get_submission(submissions_runner.load_registry(), body.submission_id)
    except wb_errors.WorkbenchError as e:
        raise wb_errors.WorkbenchError("CONFIG", e.detail) from e
    job = wb_jobs.submit("submission", pid,
                         lambda: _job_submission(pid, body.submission_id, body.params, body.force),
                         stage=body.submission_id,
                         label=f"提交 {body.submission_id}",
                         params={"submission_id": body.submission_id, "params": body.params or {},
                                 "force": bool(body.force)})
    return {"job_id": job["jobId"], "taskId": job["taskId"], "kind": job["kind"],
            "project": job["project"], "stage": job["stage"], "status": job["status"]}


@app.post("/api/submissions/{pid}/{unit}/run")
def submission_unit_run(pid: str, unit: str, body: SubmissionUnitRunIn):
    """单单元操作端点：跑单个提交（unit=提交 id）；params 覆盖只改本次运行；
    断点续跑=已 done 单元自动跳过，force:true 强制重跑。job 化轮询同上。"""
    pid = _check_pid(pid)
    try:
        submissions_runner.get_submission(submissions_runner.load_registry(), unit)
    except wb_errors.WorkbenchError as e:
        raise wb_errors.WorkbenchError("CONFIG", e.detail) from e
    job = wb_jobs.submit("submission", pid,
                         lambda: _job_submission(pid, unit, body.params, body.force,
                                                 only_unit=body.unit_key),
                         stage=unit, label=f"提交 {unit}" + (f" · {body.unit_key}" if body.unit_key else ""),
                         params={"submission_id": unit, "params": body.params or {},
                                 "force": bool(body.force), "only_unit": body.unit_key})
    return {"job_id": job["jobId"], "taskId": job["taskId"], "kind": job["kind"],
            "project": job["project"], "stage": job["stage"], "status": job["status"]}


# ---------- H3 提示词双出口（自动喂=生成端取 h3-prompt.json；用户可调=本组端点） ----------

class H3PromptEditIn(BaseModel):
    prompt: str


@app.get("/api/h3prompt/{pid}")
def h3prompt_list(pid: str):
    """该项目的按镜提示词全集（h3-prompt.json；拆分树每镜详情面板数据源）。

    每行附 provenance（B 方案 2026-11-28 徽章数据源）：edited=用户改过；
    refined=该镜跑过 h3_prompt 提交且 LLM 单元 done（提交记录
    submissions/h3_prompt--<shotId>.json）；未 refined 即程序拼装版。"""
    pid = _check_pid(pid)
    root = novel.project_dir(pid)
    doc = h3prompt_mod.load_prompt_doc(root)
    h3prompt_mod.refresh_program_sections(root, doc)   # 程序拥有区按当前契约刷新（弹窗自动带出 @/Picture 对位）
    from pipeline.submissions import runner as _runner
    for row in doc.get("shots", []):
        if not isinstance(row, dict):
            continue
        rec = _runner.read_record(root, f"h3_prompt--{row.get('shotId')}")
        row["refined"] = bool(rec) and rec.get("status") == "done"
    return doc


@app.get("/api/h3prompt/{pid}/{shot_id}")
def h3prompt_get(pid: str, shot_id: str):
    """单镜提示词（含 edited 标记——用户改过的不被重拼/修复覆盖；refined=AI 生成过）。
    程序拥有区（参考声明行等）按当前契约刷新——设定图生成后弹窗自动带出。"""
    pid = _check_pid(pid)
    root = novel.project_dir(pid)
    doc = h3prompt_mod.load_prompt_doc(root)
    h3prompt_mod.refresh_program_sections(root, doc)
    for row in doc.get("shots", []):
        if isinstance(row, dict) and str(row.get("shotId")) == str(shot_id):
            from pipeline.submissions import runner as _runner
            rec = _runner.read_record(root, f"h3_prompt--{shot_id}")
            row["refined"] = bool(rec) and rec.get("status") == "done"
            return row
    raise wb_errors.WorkbenchError("FILE", f"还没有镜头 {shot_id} 的提示词"
                                           "（到导演台该镜点「AI 生成 H3 提示词」）")


@app.put("/api/h3prompt/{pid}/{shot_id}")
def h3prompt_edit(pid: str, shot_id: str, body: H3PromptEditIn):
    """用户改单镜提示词（双出口·用户可调）；链式生成自动取用改后文本。"""
    pid = _check_pid(pid)
    try:
        return h3prompt_mod.save_prompt_edit(novel.project_dir(pid), shot_id, body.prompt)
    except Exception as e:  # noqa: BLE001
        raise wb_errors.classify(e) from e


@app.post("/api/h3prompt/{pid}/assemble-all")
def h3prompt_assemble_all(pid: str):
    """全部镜程序拼装落盘（2026-11-28 用户定案「所有分镜全部自动生成」）：

    存量项目兜底——storyboard.json 已有但 h3-prompt.json 缺行/含旧拼装行时，
    整本重拼并同步（edited/AI 行不动）。纯 CPU 秒级，幂等。"""
    pid = _check_pid(pid)
    root = novel.project_dir(pid)
    board = _read_json(root / "storyboard.json")
    if not board:
        raise wb_errors.WorkbenchError("FILE", "分镜（storyboard.json）未生成——先跑流水线分镜阶段")
    script = _read_json(root / "script.json") or {}
    cast = _read_json(root / "cast.json") or {}
    cast_by_name = {c["name"]: c for c in (cast.get("characters") or []) if c.get("name")}
    from pipeline import storyboard_fix as sbf
    doc = sbf._rebuild_h3_prompts(board, script, cast_by_name, root=root)
    r = submissions_runner._sync_h3prompt_file(root, doc)
    # storyboard.json 段内 h3Prompt 同步落盘（2026-11-30 替罪羊实测缺口：旧导入包
    # 重拼只更新了 h3-prompt.json，seg.h3Prompt 还是旧废话——质量门/导出/导演台
    # 读的都是 storyboard.json，必须一起换新。剥私有键后原子写。）
    (root / "storyboard.json").write_text(
        json.dumps(sbf._strip_private(doc), ensure_ascii=False, indent=1), encoding="utf-8")
    return {"ok": True, "written": r.get("written", 0), "storyboard_synced": True}


@app.post("/api/h3prompt/{pid}/{shot_id}/assemble")
def h3prompt_assemble(pid: str, shot_id: str):
    """单段程序拼装 H3 提示词（不烧 LLM，秒出）：storyboard_fix 结构权威拼装。

    结果写 h3-prompt.json 该镜行（source=assembled，不置 edited）；该镜已有用户
    编辑版（edited=true）时不落盘、只把拼装文本随响应返回——前端可当草稿预览，
    由用户手动「保存为该镜默认」决定是否覆盖（编辑权最高原则）。"""
    pid = _check_pid(pid)
    root = novel.project_dir(pid)
    board = _read_json(root / "storyboard.json")
    if not board:
        raise wb_errors.WorkbenchError("FILE", "分镜（storyboard.json）未生成——先跑流水线分镜阶段")
    script = _read_json(root / "script.json") or {}
    cast = _read_json(root / "cast.json") or {}
    cast_by_name = {c["name"]: c for c in (cast.get("characters") or []) if c.get("name")}
    from pipeline import storyboard_fix as sbf
    doc = sbf._rebuild_h3_prompts(board, script, cast_by_name, root=root)
    built = None
    for ep in doc.get("episodes", []):
        for seg in ep.get("segments", []):
            if str(seg.get("id")) == str(shot_id):
                built = seg
                break
        if built:
            break
    if built is None:
        raise wb_errors.WorkbenchError("FILE", f"分镜里没有 {shot_id}")
    text = str(built.get("h3Prompt") or "").strip()
    if not text:
        raise wb_errors.WorkbenchError("FILE", f"{shot_id} 拼装结果为空（检查该段切镜描述）")
    docp = h3prompt_mod.load_prompt_doc(root)
    rows = docp.setdefault("shots", [])
    row = next((r for r in rows if isinstance(r, dict) and str(r.get("shotId")) == str(shot_id)), None)
    conflict = bool(row and row.get("edited"))
    if not conflict:
        if row:
            row["prompt"] = text
            row["source"] = "assembled"
        else:
            rows.append({"shotId": str(shot_id), "prompt": text, "source": "assembled"})
        import time as _time
        row_or_new = row if row else rows[-1]
        row_or_new["updated_at"] = _time.strftime("%Y-%m-%d %H:%M:%S")
        p = root / "h3-prompt.json"
        tmp = p.with_suffix(".tmp")
        tmp.write_text(json.dumps(docp, ensure_ascii=False, indent=1), encoding="utf-8")
        tmp.replace(p)
    return {"ok": True, "conflict": conflict, "shotId": str(shot_id), "prompt": text}


class ScriptBeatIn(BaseModel):
    ep: int
    scene_id: str
    beat_index: int                  # flow 数组下标
    action: str | None = None        # 动作节拍文本（{action} 形态）
    speaker: str | None = None       # 说话人（{speaker,line,delivery} 形态）
    line: str | None = None
    delivery: str | None = None


@app.patch("/api/script/{pid}/beat")
def script_beat_edit(pid: str, body: ScriptBeatIn):
    """剧本节拍编辑（提示词工作台·原料栏写回）：改 script.json 该拍文本。

    只允许改已存在节拍的字段（action 或 speaker/line/delivery），不增删节拍——
    结构级变更（增删/重排）走流水线剧本阶段重跑。"""
    pid = _check_pid(pid)
    root = novel.project_dir(pid)
    p = root / "script.json"
    if not p.is_file():
        raise wb_errors.WorkbenchError("FILE", "剧本（script.json）未生成——先跑流水线剧本阶段")
    doc = _read_json(p)
    scene = None
    for ep in doc.get("episodes", []):
        if int(ep.get("ep") or 0) == int(body.ep):
            scene = next((s for s in (ep.get("scenes") or []) if str(s.get("sceneId")) == str(body.scene_id)), None)
            break
    if scene is None:
        raise wb_errors.WorkbenchError("FILE", f"第 {body.ep} 集里没有场次 {body.scene_id}")
    flow = scene.setdefault("flow", [])
    if body.beat_index < 0 or body.beat_index >= len(flow):
        raise wb_errors.WorkbenchError("FILE", f"节拍下标越界（该场共 {len(flow)} 拍）")
    beat = flow[body.beat_index]
    changed = []
    for k in ("action", "speaker", "line", "delivery"):
        v = getattr(body, k)
        if v is not None:
            beat[k] = str(v)
            changed.append(k)
    import time as _time
    beat.setdefault("_edited", True)
    scene["flowEditedAt"] = _time.strftime("%Y-%m-%d %H:%M:%S")
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(doc, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(p)
    return {"ok": True, "changed": changed, "beat": beat}


# ---------- 批量生成 H3 提示词（2026-11-28 用户需求：中文视频提示词 → H3 英文提示词，单条已有 + 批量） ----------

class H3PromptBatchIn(BaseModel):
    shot_ids: list[str] = []             # 要生成的镜（h3plan shotId）；缺省 = 全部未生成镜
    force: bool = False                  # True 强制重跑（缺省断点续跑：已有正式提示词的镜自动跳过）


def _job_h3prompt_batch(pid: str, ids: list[str], force: bool) -> dict:
    """批量 H3 提示词 job worker：逐镜串行跑 h3_prompt 提交（only_unit=该镜）。

    force=False 时 run_submission 断点续跑自动跳过已 done 的镜（不重复烧 LLM）；
    单镜失败不中断整批（记录 error 继续下一镜）；停止在镜边界生效。"""
    results: list[dict] = []
    total = len(ids)
    for i, sid in enumerate(ids, 1):
        wb_jobs.raise_if_cancelled()                       # 镜边界安全点
        wb_jobs.report("h3_prompt", sid, i, total, f"{sid}（第 {i}/{total} 镜）")
        try:
            _job_submission(pid, "h3_prompt", {}, force=force, only_unit=sid)
            results.append({"shotId": sid, "ok": True})
            wb_jobs.logline(f"[{i}/{total}] {sid} H3 提示词完成")
        except wb_jobs.JobCancelled:
            raise
        except Exception as e:  # noqa: BLE001 —— 单镜失败不拖垮整批
            we = wb_errors.classify(e)
            results.append({"shotId": sid, "ok": False, "error": str(we.detail or we.hint)[:200]})
            wb_jobs.logline(f"✗ [{i}/{total}] {sid} 失败：{str(we.detail or we.hint)[:160]}")
    ok_n = sum(1 for r in results if r["ok"])
    wb_jobs.logline(f"批量 H3 提示词完成：成功 {ok_n} / 失败 {total - ok_n}")
    return {"total": total, "ok": ok_n, "failed": total - ok_n, "results": results}


@app.post("/api/h3prompt/{pid}/batch-generate")
def h3prompt_batch_generate(pid: str, body: H3PromptBatchIn):
    """批量「中文视频提示词 → H3 英文提示词」：单 job 逐镜串行（单条走 /api/submissions/{pid}/h3_prompt/run）。

    shot_ids 缺省 = 全项目未生成镜（h3plan 全量里挑没有正式提示词的）；
    force=False 断点续跑（已 done 镜自动跳过）；进度 n/N 直达调度中心；job 行存可回放 params（重跑按钮可用）。"""
    pid = _check_pid(pid)
    root = novel.project_dir(pid)
    provider = settings.get_active()
    if not provider:
        raise wb_errors.WorkbenchError("CONFIG", "未配置 LLM 档案：请先到设置页添加并激活")
    from pipeline import h3plan as _hplan
    all_shots = _hplan.build_plan(root).get("shots", [])
    valid = {str(s.get("shotId")) for s in all_shots if s.get("shotId")}
    if body.shot_ids:
        ids = [str(s) for s in body.shot_ids if str(s) in valid]
        unknown = [str(s) for s in body.shot_ids if str(s) not in valid]
        if unknown:
            wb_jobs.logline(f"⚠ 忽略不在分镜计划里的 shotId：{unknown[:8]}")
    else:
        ids = [str(s.get("shotId")) for s in all_shots if not s.get("promptReady")]
    if not ids:
        return {"job_id": None, "message": "没有需要生成的镜（所选镜都已有正式 H3 提示词）"}
    params = {"submission_id": "h3_prompt", "params": {}, "force": bool(body.force),
              "batch_ids": ids, "batch": True}
    job = wb_jobs.submit("h3prompt_batch", pid,
                         lambda: _job_h3prompt_batch(pid, ids, bool(body.force)),
                         stage="h3_prompt", label=f"批量 H3 提示词 · {len(ids)} 镜",
                         params=params)
    return {"job_id": job["jobId"], "taskId": job["taskId"], "total": len(ids),
            "shot_ids": ids, "status": job["status"]}


# ---------- 统一翻译（2026-11-29：提示词单语言规则的收尾动作） ----------

class H3PromptTranslateIn(BaseModel):
    lang: str | None = None             # 目标语言 en/zh；缺省 = 项目出生设定 promptLang
    shot_ids: list[str] = []            # 缺省 = 全部已有终稿的镜


_TRANSLANG_NAME = {"en": "English", "zh": "Simplified Chinese"}


@app.post("/api/llm/translate")
def llm_translate(body: dict):
    """通用单段翻译（同步，一次 LLM 调用，不落盘）：图片提示词「译」按钮消费。
    body: {text, lang?}——lang 缺省 en。只做查看层，永不写回契约。"""
    text = str((body or {}).get("text") or "").strip()
    if not text:
        raise wb_errors.WorkbenchError("CONFIG", "text 不能为空")
    lang = str((body or {}).get("lang") or "en").strip().lower()
    if lang not in _TRANSLANG_NAME:
        raise wb_errors.WorkbenchError("CONFIG", f"目标语言只能是 en/zh，收到 {lang}")
    provider = settings.get_active()
    if not provider:
        raise wb_errors.WorkbenchError("CONFIG", "未配置 LLM 档案：请先到设置页添加并激活")
    from glue import gateway
    system = (
        "You are a professional translator for image-generation prompts. "
        f"Translate the user's prompt into {_TRANSLANG_NAME[lang]}. "
        "Keep proportions/composition terms accurate; preserve line breaks; "
        'output JSON only: {"prompt": "<translated>"}'
    )
    try:
        r = gateway.llm_complete(provider, system, text, role="repair_writer")
    except Exception as e:  # noqa: BLE001
        raise wb_errors.classify(e) from e
    out = str((r or {}).get("prompt") or "").strip()
    if not out:
        raise wb_errors.WorkbenchError("LLM_EMPTY", "LLM 翻译返回为空")
    return {"lang": lang, "text": out}


def _job_h3prompt_translate(pid: str, ids: list[str], lang: str) -> dict:
    """统一翻译 job worker：逐镜串行 LLM 翻译终稿 → 候选流（不落盘）。

    诚实边界：只产候选（old/new 对照），应用走 PUT /api/h3prompt/{pid}/{shot}
    由用户逐镜或全部确认——翻译永不覆盖 edited 行（编辑权最高原则）。
    结构令牌（<Subject n>/<Picture n>/<d>…</d> 对白标签/小节头）硬规则保持原样。"""
    provider = settings.get_active()
    if not provider:
        raise wb_errors.WorkbenchError("CONFIG", "未配置 LLM 档案：请先到设置页添加并激活")
    root = novel.project_dir(pid)
    docp = h3prompt_mod.load_prompt_doc(root)
    rows = {str(r.get("shotId")): r for r in docp.get("shots", [])
            if isinstance(r, dict) and r.get("shotId")}
    from glue import gateway
    system = (
        "You are a professional translator for video-generation engine prompts. "
        f"Translate the user's video prompt into {_TRANSLANG_NAME.get(lang, lang)}. "
        "Hard rules:\n"
        "1. Keep ALL structural tokens EXACTLY as-is and untranslated: <Subject n>, "
        "<Picture n>, <d>...</d> dialogue tags, language markers like [Chinese], "
        "speaker labels, and section headers such as subject_definitions:, summary:, "
        "retention_analysis:, detailed_description:, overall_soundscape:, "
        "non_diegetic_music:.\n"
        "2. Dialogue text inside <d>...</d> must NOT be translated (it is spoken "
        "audio content).\n"
        "3. Preserve line breaks and overall structure; translate prose only.\n"
        '4. Output JSON only: {"prompt": "<translated prompt>"}'
    )
    candidates: list[dict] = []
    total = len(ids)
    for i, sid in enumerate(ids, 1):
        wb_jobs.raise_if_cancelled()                       # 镜边界安全点
        row = rows.get(sid) or {}
        old = str(row.get("prompt") or "").strip()
        if not old:
            candidates.append({"shotId": sid, "ok": False, "error": "该镜还没有终稿提示词"})
            continue
        wb_jobs.report("h3_translate", sid, i, total, f"{sid}（第 {i}/{total} 镜）")
        try:
            r = gateway.llm_complete(provider, system, old, target=sid,
                                     role="repair_writer")
            new = str((r or {}).get("prompt") or "").strip()
            if not new:
                raise ValueError("LLM 返回为空")
            candidates.append({"shotId": sid, "ok": True, "old": old, "new": new,
                               "edited": bool(row.get("edited")),
                               "source": str(row.get("source") or "")})
            wb_jobs.logline(f"[{i}/{total}] {sid} 翻译完成（{len(old)} → {len(new)} 字）")
        except wb_jobs.JobCancelled:
            raise
        except Exception as e:  # noqa: BLE001 —— 单镜失败不拖垮整批
            we = wb_errors.classify(e)
            candidates.append({"shotId": sid, "ok": False,
                               "error": str(we.detail or we.hint)[:200]})
            wb_jobs.logline(f"✗ [{i}/{total}] {sid} 翻译失败：{str(we.detail or we.hint)[:160]}")
    ok_n = sum(1 for c in candidates if c.get("ok"))
    wb_jobs.logline(f"统一翻译完成：成功 {ok_n} / 失败 {total - ok_n}（候选流，未落盘）")
    return {"lang": lang, "candidates": candidates,
            "total": total, "ok": ok_n, "failed": total - ok_n}


@app.post("/api/h3prompt/{pid}/translate")
def h3prompt_translate(pid: str, body: H3PromptTranslateIn):
    """统一翻译按钮：把该项目全部（或所选）镜的终稿提示词一次性转目标语言。

    目标语言缺省 = 项目出生设定 promptLang（提示词单语言规则 2026-11-28 定案）。
    结果为候选流（job 结果带 old/new 对照），应用与否由用户在弹窗逐镜/全部决定；
    本端点不写 h3-prompt.json。"""
    pid = _check_pid(pid)
    root = novel.project_dir(pid)
    lang = str(body.lang or "").strip().lower()
    if not lang:
        cfg = {}
        try:
            cfg = _read_json(root / "project.json") or {}
        except Exception:                                  # noqa: BLE001
            cfg = {}
        lang = str(cfg.get("promptLang") or "en")
    if lang not in _TRANSLANG_NAME:
        raise wb_errors.WorkbenchError("CONFIG", f"目标语言只能是 en/zh，收到 {lang}")
    docp = h3prompt_mod.load_prompt_doc(root)
    rows = [r for r in docp.get("shots", []) if isinstance(r, dict) and r.get("shotId")]
    valid = {str(r.get("shotId")) for r in rows}
    if body.shot_ids:
        ids = [str(s) for s in body.shot_ids if str(s) in valid]
    else:
        ids = [str(r.get("shotId")) for r in rows
               if str(r.get("prompt") or "").strip()]
    if not ids:
        return {"job_id": None, "message": "没有可翻译的镜（还没有终稿提示词）"}
    job = wb_jobs.submit("h3prompt_translate", pid,
                         lambda: _job_h3prompt_translate(pid, ids, lang),
                         stage="h3_translate", label=f"统一翻译 · {len(ids)} 镜 → {lang}",
                         params={"lang": lang, "shot_ids": ids})
    return {"job_id": job["jobId"], "taskId": job["taskId"], "lang": lang,
            "shot_ids": ids, "status": job["status"]}


# ---------- 项目设置（system_prompt 可调 + prompt_style） ----------

class ProjectSettingsIn(BaseModel):
    system_prompt: str | None = None     # h3_prompt 等提交的项目级系统提示词（params 可再覆盖）
    prompt_style: str | None = None      # h3=复杂格式（现状）/ sd25=白话+时间轴（占位）
    # 分辨率全局块（2026-11-29）：一处设置全项目记住——图片/视频生成入口只显示当前值
    resolution: dict | None = None       # {image_mp, image_aspect?, video_aspect, video_mp}


def _project_settings_view(cfg: dict) -> dict:
    return {"system_prompt": cfg.get("system_prompt"),
            "prompt_style": cfg.get("prompt_style"),
            "aspect": cfg.get("aspect", "16:9"),
            "maxShotSeconds": cfg.get("maxShotSeconds"),
            "resolution": cfg.get("resolution") or {}}


@app.get("/api/projects/{pid}/settings")
def project_settings_get(pid: str):
    pid = _check_pid(pid)
    p = novel.project_dir(pid) / "project.json"
    cfg = json.loads(p.read_text(encoding="utf-8")) if p.is_file() else {}
    return _project_settings_view(cfg if isinstance(cfg, dict) else {})


@app.put("/api/projects/{pid}/settings")
def project_settings_put(pid: str, body: ProjectSettingsIn):
    """写 project.json 可选字段（只动出现的键）；system_prompt 为空串=清除。"""
    pid = _check_pid(pid)
    root = novel.project_dir(pid)
    root.mkdir(parents=True, exist_ok=True)
    p = root / "project.json"
    cfg = json.loads(p.read_text(encoding="utf-8")) if p.is_file() else {}
    if not isinstance(cfg, dict):
        cfg = {}
    updates = body.model_dump(exclude_none=True)
    for k, v in updates.items():
        if v == "":
            cfg.pop(k, None)             # 空串=清除该字段（回落注册表默认）
        else:
            cfg[k] = v
    if body.resolution is not None:      # 分辨率块：整体合并（只动出现的键，None=删键）
        _ASPECTS = {"1:1", "2:3", "3:4", "9:16", "16:9", "4:3", "3:2", "21:9"}
        res = dict(cfg.get("resolution") or {})
        for rk, rv in body.resolution.items():
            if rv is None or rv == "":
                res.pop(rk, None)
                continue
            if rk == "video_aspect" and str(rv) not in _ASPECTS:
                raise wb_errors.WorkbenchError(
                    "CONFIG", f"video_aspect={rv} 不在官方枚举 {sorted(_ASPECTS)}")
            if rk in ("image_mp", "video_mp"):
                try:
                    rv = float(rv)
                except (TypeError, ValueError):
                    raise wb_errors.WorkbenchError("CONFIG", f"{rk}={rv!r} 非法（需 0.1~16）")
                if not 0.1 <= rv <= 16:
                    raise wb_errors.WorkbenchError("CONFIG", f"{rk}={rv} 超界（0.1~16）")
            res[rk] = rv
        cfg["resolution"] = res or None
        if not res:
            cfg.pop("resolution", None)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(cfg, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(p)
    return _project_settings_view(cfg)


# ---------- 固化管线（shuohao 契约：流程=代码，AI 只填内容，每步过质量门） ----------

class StoryboardEditIn(BaseModel):
    plan: dict


@app.post("/api/storyboard/plan/{pid}")
def storyboard_plan(pid: str, ep: int = 1, scene_idx: int = 0):
    """一幕戏 → AI 分镜表（固化校验+参考集挂接）。"""
    pid = _check_pid(pid)
    provider = settings.get_active()
    if not provider:
        raise wb_errors.WorkbenchError("CONFIG", "未配置 LLM 档案：请先到设置页添加并激活")
    try:
        plan = sb.plan_scene(novel.project_dir(pid), ep=ep, scene_idx=scene_idx, provider=provider)
        return plan
    except Exception as e:  # noqa: BLE001
        raise wb_errors.classify(e) from e


@app.post("/api/storyboard/{pid}/save")
def storyboard_save(pid: str, body: StoryboardEditIn):
    """人工编辑后的分镜表保存（固化门重跑）。"""
    pid = _check_pid(pid)
    try:
        return sb.save_edited(novel.project_dir(pid), body.plan)
    except Exception as e:  # noqa: BLE001
        raise wb_errors.classify(e) from e


def _load_h3_shot(root: Path, shot_id: str) -> dict:
    """镜头定位：优先 h3plan（storyboard.json 派生，现行管线产物），legacy shots-plan 兜底。"""
    from pipeline import h3plan
    try:
        return h3plan.find_shot(root, shot_id)
    except KeyError:
        raise wb_errors.WorkbenchError(
            "FILE", f"镜头 {shot_id} 不存在（storyboard.json 分镜段里没有该 id；"
                    "先跑分镜提交生成段结构）")


def _video_refs_for_shot(root: Path, shot: dict) -> list[str]:
    """视频 Ref2VA 参考图（现存文件绝对路径，有序）——**顺序即服务端槽位序**，
    必须与提示词 Picture 声明一致（2026-11-29 用户定案「提示词图1和实际对应」）：
    场景锚点（Picture 1..k）→ 人物（Picture k+1..）→ 风格。
    2026-11-30 关键帧退役：keyframeFile 垫后注入已删（宫格图与视频链解耦）。

    Ref2VA 官方分支要求参考图——服务端 _apply_refs 按槽位序对位注入；
    全缺 = 服务端 MEDIA_INPUT_MISSING 诚实报错。"""
    refs: list[str] = []
    for f in list(shot.get("sceneRefs") or []) + list(shot.get("charRefs") or []) \
            + list(shot.get("styleRefs") or []):
        p = Path(str(f))
        if not p.is_absolute():
            p = root / str(f)
        if p.is_file() and str(p) not in refs:
            refs.append(str(p.resolve()))
    refs = refs[:8]
    # 2026-12-01 宫格参考开关：gridUse=True 且宫格图现存 → 殿后追加（声明行同步编号）
    gr = shot.get("gridRef")
    if gr:
        p = Path(str(gr))
        if not p.is_absolute():
            p = root / str(gr)
        if p.is_file() and str(p.resolve()) not in refs:
            refs.append(str(p.resolve()))
    return refs


def _h3_chain_prev(root: Path, shot_id: str) -> str | None:
    from pipeline import h3plan
    return h3plan.prev_shot_id(root, shot_id)


class H3ShotRunIn(BaseModel):
    seconds: float | None = None       # 缺省=段内 cuts seconds 求和
    width: int = 256
    height: int = 448
    lowvram: bool = False
    chain: bool = False                # 链式续接：上段成片尾 22 帧锚定（上一段缺成片→FILE 错）
    prev_shot: str | None = None       # 显式指定上段（缺省=同集前一段）
    seed: int | None = None
    prompt: str | None = None          # 本次覆盖（缺省=h3-prompt.json > promptEn/action 兜底）
    aspect_ratio: str | None = None    # 画幅（"9:16" 等；None=项目出生设定 video_aspect）
    megapixels: float | None = None    # 分辨率面积 MP（0.1–16；None=项目出生设定 video_mp）
    video_plan: str | None = None      # 视频工作流 plan（engine/ 下 .json；None=项目出生设定 video_plan）
    video_workflow: str | None = None  # 工作流档案（2026-12-01：official=官方长视频 / custom=极速视频；None=项目出生设定 > 全局默认）


def _resolve_video_workflow(requested: str | None, res_cfg: dict) -> str:
    """工作流档案解析：请求级 > 项目出生设定 resolution.video_workflow > 设置页通用默认。
    返回服务端 workflow 参数值（custom / builtin）。"""
    from config import workflow_profiles as _wfp
    try:
        pid, _fell = _wfp.resolve("video", requested,
                                  (res_cfg or {}).get("video_workflow"))
    except ValueError as e:
        raise wb_errors.WorkbenchError("CONFIG", str(e))
    return "custom" if pid == "custom" else "builtin"


def _execute_cancellable(client, payload, *, timeout_s):
    """阻塞 execute + 取消轮询：execute 放后台线程，当前 job 线程每 2s 查
    cancel_requested——被停止时不再等待 HTTP 返回（服务端 GPU 计算无法中途打断，
    当前段会继续算完但结果被丢弃；要硬停 GPU 用引擎卡「重启」）。
    心跳（2026-11-29）：后台线程每 5s wb_jobs.note() 刷新 detail——长装载/推理
    期间调度中心不再显示僵死的「排队」，用户能看到已等待时长。"""
    import threading
    job_ref = wb_jobs.current_job()
    box: dict = {}
    t0 = _time.monotonic()
    hb_stop = threading.Event()

    def _heartbeat():
        while not hb_stop.wait(5.0):
            waited = int(_time.monotonic() - t0)
            tail = "（停止可中断等待；硬停 GPU 用引擎卡「重启」）"
            # 真实进度（2026-11-29）：轮询引擎 /health 的 tqdm 快照——采样步/装载条
            try:
                hp = client.health_full().get("progress") or {}
                n, total = hp.get("n"), hp.get("total")
                if total and total > 1 and n is not None:
                    eta = hp.get("eta_s")
                    eta_txt = f" · 剩约 {int(eta)}s" if eta else ""
                    wb_jobs.note(f"{hp.get('desc') or '采样'} {n}/{total}"
                                 f"（{hp.get('pct')}%）· 本阶段已跑 {int(hp.get('elapsed_s') or 0)}s"
                                 f"{eta_txt}{tail}")
                    continue
            except Exception:                      # noqa: BLE001 —— 进度拉不到按原心跳
                pass
            try:
                wb_jobs.note(f"引擎装载/推理中…已等待 {waited}s{tail}")
            except Exception:                      # noqa: BLE001
                pass

    def _run():
        try:
            box["ok"] = client.execute(payload, timeout_s=timeout_s)
        except BaseException as e:  # noqa: BLE001 —— 原样转交主线程分类上抛
            box["err"] = e

    hb = threading.Thread(target=_heartbeat, daemon=True)
    hb.start()
    # 引擎串行锁占用（孤儿执行/另一路生成）自动等待：MEDIA_GPU_BUSY 不立刻判死，
    # 每 15s 重发一次（上限 10 分钟），等待期间响应取消（停止 → 立即退出）。
    deadline = _time.monotonic() + 600.0
    t = threading.Thread(target=_run, daemon=True)
    t.start()
    while True:
        t.join(timeout=2.0)
        if not t.is_alive():
            if "err" not in box:
                break                                   # 正常完成
            if getattr(box["err"], "code", "") != "MEDIA_GPU_BUSY" or _time.monotonic() >= deadline:
                raise box["err"]                        # 真异常 / 超上限
            wb_jobs.logline(f"引擎忙（上次任务残留执行中）——15s 后重发"
                            f"（上限 10 分钟，等待期可随时停止）")
            _time.sleep(15.0)
            box.clear()
            t = threading.Thread(target=_run, daemon=True)
            t.start()
            continue
        if job_ref is not None and job_ref.get("cancel_requested"):
            # 真停（2026-11-29 用户定案）：不搞「采样步后中止」的温和中断——直接杀
            # 引擎进程树，显存+内存 OS 级立即全释放；服务按需拉起，下次生成自动重拉。
            try:
                from media.media_service_supervisor import kill_by_port
                r = kill_by_port("video")
                wb_jobs.logline(r.get("msg") or "视频引擎进程已终止——显存/内存立即释放"
                                "（下次生成自动重拉，首段需重新装载）")
            except Exception:                      # noqa: BLE001 —— fail-open
                pass
            raise wb_jobs.JobCancelled(
                "生成已被用户停止（引擎进程已终止，显存/内存已全部释放）")
    hb_stop.set()
    if "err" in box:
        raise box["err"]
    return box["ok"]


class H3CutRunIn(BaseModel):
    """单切生成入参（2026-11-29 切级生成）：秒数缺省=该切权威重算值；chain=锚定前一切。"""
    seconds: float | None = None
    width: int = 256
    height: int = 448
    seed: int | None = None
    chain: bool = False                  # 锚定前切成片尾帧（boundary=continuous_take 时建议）
    prompt: str | None = None            # 本次覆盖（缺省=build_cut_prompt 程序拼装）
    aspect_ratio: str | None = None
    megapixels: float | None = None
    video_workflow: str | None = None    # 工作流档案（2026-12-01：official/custom；None=默认链）
    video_plan: str | None = None


def _get_seg_cuts(root: Path, shot_id: str) -> tuple[dict, list[dict]]:
    """段级原始 cuts（storyboard.json 直读）：秒数/边界/所属段。"""
    from pipeline import h3plan as _h3p
    board = _h3p._board(root)
    for ep in board.get("episodes", []):
        for seg in ep.get("segments", []):
            if isinstance(seg, dict) and str(seg.get("id")) == str(shot_id):
                return seg, [c for c in (seg.get("cuts") or []) if isinstance(c, dict)]
    raise wb_errors.WorkbenchError("FILE", f"storyboard.json 里没有段 {shot_id}")


def _job_h3cut(pid: str, shot_id: str, cut_idx: int, body: H3CutRunIn) -> dict:
    """H3 单切 Job worker（2026-11-29 切级生成）：

    提示词 = build_cut_prompt（该切 desc + 段级参考声明/声线/风格锁 + 边界上下文）；
    boundary=continuous_take 且前切成片存在 → 前切尾帧锚定（fl2v，refs 旁路）；
    产物 videos/<shot>-cNN.mp4 → cuts.json 清单更新（dirty 标记段未重拼）。"""
    from pipeline import storyboard_fix as sfix
    from media.media_service_supervisor import ensure_service
    import shutil as _shutil
    root = novel.project_dir(pid)
    seg, cuts = _get_seg_cuts(root, shot_id)
    if not (1 <= cut_idx <= len(cuts)):
        raise wb_errors.WorkbenchError("CONFIG", f"切号 {cut_idx} 越界（该段 {len(cuts)} 切）")
    cut = cuts[cut_idx - 1]
    seconds = float(body.seconds or cut.get("seconds") or 1.0)
    bounds = [str(c.get("boundary") or "hard_cut") for c in cuts]
    boundary_in = bounds[cut_idx - 1] if cut_idx > 1 else "hard_cut"

    # 锚定路由：continuous_take（或显式 chain）→ 前切成片尾帧；缺成片诚实报错
    _ff = None
    want_chain = body.chain or (cut_idx > 1 and boundary_in == "continuous_take")
    if cut_idx > 1 and want_chain:
        _prev = h3plan_cut_product(root, shot_id, cut_idx - 1)
        if not _prev.is_file():
            raise wb_errors.WorkbenchError(
                "CONFIG",
                f"切 {shot_id}-c{cut_idx:02d} 边界为 continuous_take，需前切成片 "
                f"{_prev.name}——先生成前一切，或用硬切边界独立生成")
        _ff = str(_extract_tail_frame(_prev))
        wb_jobs.logline(f"[h3cut] {shot_id}-c{cut_idx:02d} 锚定前切尾帧（fl2v）")

    prompt = body.prompt or sfix.build_cut_prompt(root, shot_id, cut_idx)
    from pipeline.imgqueue import resolve_at_mentions
    prompt, _at_refs = resolve_at_mentions(root, prompt or "")
    shot = _load_h3_shot(root, shot_id)
    _auto = _video_refs_for_shot(root, shot) or []
    _seen: set[str] = set()
    _merged: list[str] = []
    for _r in [r["file"] for r in _at_refs] + [str(f) for f in _auto]:
        _k = str(Path(_r).resolve())
        if _k in _seen:
            continue
        _seen.add(_k)
        _merged.append(_r)

    wb_jobs.report("h3cut", "连接引擎", 0, 1, f"{shot_id}-c{cut_idx:02d} · 引擎装载/推理")
    client = ensure_service("video")
    _pcfg = _read_json(root / "project.json") or {}
    _res = _pcfg.get("resolution") or {}
    _ar = body.aspect_ratio or _res.get("video_aspect") or _pcfg.get("aspect")
    _mp = body.megapixels if body.megapixels is not None else _res.get("video_mp")
    _plan = body.video_plan or _res.get("video_plan") or None
    _wf = _resolve_video_workflow(body.video_workflow, _res)
    payload = client.build_shot_video(
        prompt=prompt or "", seconds=seconds,
        width=int(body.width or 512), height=int(body.height or 512),
        seed=body.seed, aspect_ratio=_ar, megapixels=_mp, plan=_plan,
        workflow=_wf,
        refs=None if _ff else (_merged[:8] or None),
        first_frame=_ff)
    result = _execute_cancellable(client, payload, timeout_s=3600.0)
    src = client.artifact_file(result)
    dst = h3plan_cut_product(root, shot_id, cut_idx)
    # 视频版本保护（2026-11-30 检查结论：切级重生成此前同名覆盖、旧版直接丢）：
    # 旧切成片先快照进 history/（keep=3 滚动），再写新产物
    try:
        from pipeline.history import snapshot_before_save as _snap_v
        _snap_v(root, dst, keep=3)
    except Exception:                                   # noqa: BLE001 —— 快照失败不阻塞生成
        pass
    _shutil.copyfile(src, dst)
    # cuts.json 清单更新（dirty：有整段产物且未重拼）
    _manifest = h3plan_load_cuts_manifest(root, shot_id) or {
        "shotId": shot_id, "mode": "per-cut", "cuts": [], "concat_ok": False, "dirty": False}
    _entries = {e.get("idx"): e for e in _manifest.get("cuts", []) if isinstance(e, dict)}
    _entries[cut_idx] = {"idx": cut_idx, "file": f"videos/{dst.name}",
                         "seconds": seconds, "boundary_in": boundary_in,
                         "seed": body.seed, "mtime": _time.time()}
    _manifest["cuts"] = [_entries[i] for i in sorted(_entries)]
    _manifest["mode"] = "per-cut"
    _manifest["dirty"] = (root / "videos" / f"{shot_id}.mp4").is_file()
    _manifest["concat_ok"] = False
    h3plan_save_cuts_manifest(root, shot_id, _manifest)
    return {"file": f"videos/{dst.name}", "seconds": seconds, "cutIdx": cut_idx,
            "boundary_in": boundary_in, "anchored": bool(_ff),
            "timing": (result.get("artifact") or {}).get("timing")}


# 供 _job_h3cut 使用的 h3plan 助手短名（延迟绑定避免顶部 import 环）
def h3plan_cut_product(root, shot_id, cut_idx):
    from pipeline import h3plan
    return h3plan.cut_product(root, shot_id, cut_idx)


def h3plan_load_cuts_manifest(root, shot_id):
    from pipeline import h3plan
    return h3plan.load_cuts_manifest(root, shot_id)


def h3plan_save_cuts_manifest(root, shot_id, manifest):
    from pipeline import h3plan
    h3plan.save_cuts_manifest(root, shot_id, manifest)


def _extract_tail_frame(video: Path) -> Path:
    """抽视频尾帧（续接锚定，ffmpeg）：取结尾 0.4s 窗口最后一帧 → work/tailframes/。

    产物 ASCII 文件名（服务端 PyAV EINVAL 防线同口径）；失败抛错不静默。"""
    out_dir = Path(novel.PROJECTS_DIR) / "_tailframes"
    out_dir.mkdir(parents=True, exist_ok=True)
    out = out_dir / f"tail-{hashlib.sha1(str(video).encode()).hexdigest()[:12]}.png"
    if out.is_file() and out.stat().st_size > 0:
        return out
    import subprocess as _sp
    r = _sp.run(["ffmpeg", "-y", "-loglevel", "error", "-sseof", "-0.4",
                 "-i", str(video), "-frames:v", "1", str(out)],
                capture_output=True, text=True, timeout=60)
    if r.returncode != 0 or not out.is_file() or out.stat().st_size == 0:
        raise wb_errors.WorkbenchError(
            "MEDIA_INPUT_MISSING",
            f"尾帧抽取失败（{video.name}）：{(r.stderr or '').strip()[-200:] or 'ffmpeg 无输出'}")
    return out


def _job_h3shot(pid: str, shot_id: str, body: H3ShotRunIn) -> dict:
    """H3 单镜 Job worker（P4 新版执行模式）：video → h3-video-service 客户端。

    服务端跑官方长视频冻结图（Ref2VA 直生 / fl2v 续接双分支，Continuity-Aware）；
    产物落 videos/<shot_id>.mp4。模型装载/显存由服务进程自管（keep_loaded）。"""
    root = novel.project_dir(pid)
    shot = _load_h3_shot(root, shot_id)
    if shot.get("overLimit"):
        raise wb_errors.WorkbenchError(
            "CONFIG", f"段时长 {shot['seconds']}s 超单镜上限（project.json maxShotSeconds）——"
                      "先在分镜里调整该段切镜，出生设定全链只读")
    # 续接决策路由（Continuity-Aware 2026-11-29，已接入 fl2v 尾帧续接）：
    # 分镜标 continuation 的段 → 上段尾帧锚定（无上段成片则诚实报错，不静默降级）
    _c = shot.get("continuity") or {}
    _continuation_wanted = body.chain or str(_c.get("mode") or "") == "continuation"
    if _continuation_wanted:
        from pipeline import h3plan as _h3plan
        _prev_sid = body.prev_shot or _h3plan.prev_shot_id(root, shot["shotId"])
        if not _prev_sid:
            raise wb_errors.WorkbenchError(
                "CONFIG", f"{shot['shotId']} 要续接但本集没有上段——请用直接模式生成")
        _prev_video = root / "videos" / f"{_prev_sid}.mp4"
        if not _prev_video.is_file():
            raise wb_errors.WorkbenchError(
                "CONFIG", f"续接需上段成片：videos/{_prev_sid}.mp4 不存在——先生成上一段，或改直接模式")
        _tail = _extract_tail_frame(_prev_video)
        wb_jobs.logline(f"[h3shot] 续接模式：{_prev_sid} 尾帧 → {_tail.name}（fl2v 锚定）")
    from pipeline import h3prompt as h3prompt_mod
    from media.media_service_supervisor import ensure_service
    import shutil as _shutil
    prompt = body.prompt or h3prompt_mod.prompt_for_shot(root, shot_id)
    # 服务端 @ 兜底解析（@ 永不发给模型）：终稿/本次覆盖里的 @名称 → 契约回查 →
    # refs 前置于自动派生（按文件去重）；已解析的剥 @ 只留名称
    from pipeline.imgqueue import resolve_at_mentions
    prompt, _at_refs = resolve_at_mentions(root, prompt or "")
    _auto = _video_refs_for_shot(root, shot) or []
    _seen: set[str] = set()
    _merged: list[str] = []
    for _r in [r["file"] for r in _at_refs] + [str(f) for f in _auto]:
        _k = str(Path(_r).resolve())
        if _k in _seen:
            continue
        _seen.add(_k)
        _merged.append(_r)
    seconds = float(body.seconds or shot.get("seconds") or 1.0)
    wb_jobs.report("h3video", "连接引擎", 0, 1, f"{shot_id} · 拉起视频服务/装载模型（冷装载可达数分钟）")
    client = ensure_service("video")
    # 分辨率：请求级覆盖 > 项目出生设定（resolution.video_aspect/video_mp）
    # > 出生设定 aspect（2026-11-29 断链修复：老项目只有顶层 aspect="9:16"，
    #   也必须生效——不再回落 plan 默认 4:3）
    _pcfg = _read_json(root / "project.json") or {}
    _res = _pcfg.get("resolution") or {}
    _ar = body.aspect_ratio or _res.get("video_aspect") or _pcfg.get("aspect")
    _mp = body.megapixels if body.megapixels is not None else _res.get("video_mp")
    _plan = body.video_plan or _res.get("video_plan") or None   # 多工作流：请求级 > 项目出生设定
    _wf = _resolve_video_workflow(body.video_workflow, _res)
    payload = client.build_shot_video(
        prompt=prompt or "", seconds=seconds,
        width=int(body.width or 512), height=int(body.height or 512),
        seed=body.seed, aspect_ratio=_ar, megapixels=_mp, plan=_plan,
        workflow=_wf,
        refs=None if _continuation_wanted else (_merged[:8] or None),
        first_frame=str(_tail) if _continuation_wanted else None)
    compiled = {"prompt_source": "override" if body.prompt else
                ("h3-prompt.json" if prompt else "fallback:promptEn/action"),
                "shot": shot_id, "seconds": seconds, "engine": "h3_video_service",
                "aspect_ratio": _ar, "megapixels": _mp, "plan": _plan,
                "refs": [Path(r).name for r in _merged[:8]]}
    wb_jobs.report("h3video", "生成中", 0, 1,
                   f"{shot_id} · 引擎装载/推理（单段数分钟）· refs {len(_merged[:8])} 张"
                   + (f" · {_ar}" if _ar else ""))
    try:
        result = _execute_cancellable(client, payload, timeout_s=3600.0)
        wb_jobs.report("h3video", "回写产物", 1, 1, f"{shot_id} → videos/")
        src = client.artifact_file(result)
        (root / "videos").mkdir(parents=True, exist_ok=True)
        dst = root / "videos" / f"{shot_id}.mp4"
        # 视频版本保护（2026-11-30 检查结论：整段重生成此前同名覆盖、旧版直接丢）
        try:
            from pipeline.history import snapshot_before_save as _snap_v
            _snap_v(root, dst, keep=3)
        except Exception:                               # noqa: BLE001 —— 快照失败不阻塞生成
            pass
        _shutil.copyfile(src, dst)
        return {"file": f"videos/{shot_id}.mp4", "seconds": seconds,
                "engine": "h3_video_service",
                "timing": (result.get("artifact") or {}).get("timing")}
    except wb_jobs.JobCancelled:
        raise                                  # 用户停止：透传（_run 终态 cancelled，不再误报 INTERNAL）
    except wb_errors.WorkbenchError:
        raise
    except Exception as e:  # noqa: BLE001 —— MEDIA_* 原样分类上抛
        raise wb_errors.classify(e) from e


@app.post("/api/storyboard/{pid}/h3video/{shot_id}")
def storyboard_h3video(pid: str, shot_id: str, body: H3ShotRunIn):
    """分镜段 → H3 视频段（job 化——H3 一段数分钟，绝不占 HTTP worker 同步等待）。

    镜头定位走 storyboard.json 派生层（h3plan；legacy shots-plan.json 项目自动兼容）。
    提示词双出口自动喂：h3-prompt.json（含用户编辑版）> shot promptEn/action；
    body.prompt 本次覆盖（只影响本段生成，不写回契约——保存为该镜默认走 h3prompt PUT）。
    chain=True 开链式续接：上段成片尾 22 帧锚定（上一段缺成片 → FILE 错明确报）。
    """
    pid = _check_pid(pid)
    novel.project_dir(pid)
    _load_h3_shot(novel.project_dir(pid), shot_id)   # 先撞 FILE 错误，不进 job
    job = wb_jobs.submit("pipeline", pid,
                         lambda: _job_h3shot(pid, shot_id, body),
                         stage="h3video", label=f"生成视频段 {shot_id}")
    return {"job_id": job["jobId"], "taskId": job["taskId"], "kind": job["kind"],
            "project": job["project"], "stage": job["stage"], "status": job["status"]}


@app.get("/api/storyboard/{pid}/h3plan")
def storyboard_h3plan(pid: str):
    """H3 生成台镜头计划（全量）：每段 shotId/秒数/首帧/参考图/视频产物/提示词就绪状态。"""
    pid = _check_pid(pid)
    root = novel.project_dir(pid)
    from pipeline import h3plan
    return h3plan.build_plan(root)


# ---------- 切级生成（2026-11-29，设计见 docs/CUT-LEVEL-GENERATION-DESIGN.md） ----------

@app.get("/api/storyboard/{pid}/h3cuts/{shot_id}")
def storyboard_h3cuts(pid: str, shot_id: str):
    """该段切清单：秒数/边界/切产物状态/清单（manifest）+ 段来源与 dirty 标记。"""
    pid = _check_pid(pid)
    root = novel.project_dir(pid)
    from pipeline import h3plan
    _, cuts = _get_seg_cuts(root, shot_id)
    manifest = h3plan.load_cuts_manifest(root, shot_id) or {}
    items = []
    for i, c in enumerate(cuts, 1):
        prod = h3plan.cut_product(root, shot_id, i)
        e = next((x for x in (manifest.get("cuts") or []) if x.get("idx") == i), {})
        items.append({
            "idx": i, "seconds": float(c.get("seconds") or 0),
            "boundary": str(c.get("boundary") or "hard_cut") if i > 1 else "hard_cut",
            "shot": str(c.get("shot") or ""),
            "camera": str(c.get("camera") or ""),
            "exists": prod.is_file(),
            "file": f"videos/{prod.name}" if prod.is_file() else None,
            "anchored": bool(e.get("boundary_in") == "continuous_take") or None,
        })
    seg_video = root / "videos" / f"{shot_id}.mp4"
    return {"shotId": shot_id, "cuts": items,
            "mode": manifest.get("mode") or "whole",
            "concatOk": bool(manifest.get("concat_ok")),
            "dirty": bool(manifest.get("dirty")),
            "segVideoExists": seg_video.is_file(),
            "totalSeconds": round(sum(x["seconds"] for x in items), 2)}


@app.post("/api/storyboard/{pid}/h3cut/{shot_id}/{cut_idx}")
def storyboard_h3cut(pid: str, shot_id: str, cut_idx: int, body: H3CutRunIn):
    """单切生成（job 化）：提示词=build_cut_prompt 程序拼装；continuous 边界自动锚前切尾帧。"""
    pid = _check_pid(pid)
    novel.project_dir(pid)
    root = novel.project_dir(pid)
    _get_seg_cuts(root, shot_id)                      # 先撞 FILE 错误，不进 job
    job = wb_jobs.submit("pipeline", pid,
                         lambda: _job_h3cut(pid, shot_id, cut_idx, body),
                         stage="h3cut", label=f"切级 {shot_id}-c{cut_idx:02d}")
    return {"job_id": job["jobId"], "taskId": job["taskId"], "kind": job["kind"],
            "project": job["project"], "stage": job["stage"], "status": job["status"]}


@app.post("/api/storyboard/{pid}/h3concat/{shot_id}")
def storyboard_h3concat(pid: str, shot_id: str):
    """段重拼（纯 ffmpeg，零模型调用）：全部切产物齐 → concat 覆盖段成片（旧版入 history）。"""
    pid = _check_pid(pid)
    root = novel.project_dir(pid)
    from pipeline import h3plan
    from pipeline import compose
    _, cuts = _get_seg_cuts(root, shot_id)
    n = len(cuts)
    missing = [f"c{i:02d}" for i in range(1, n + 1)
               if not h3plan.cut_product(root, shot_id, i).is_file()]
    if missing:
        raise wb_errors.WorkbenchError(
            "CONFIG", f"切产物不齐（缺 {missing}）——先补齐再重拼")
    clips = [h3plan.cut_product(root, shot_id, i) for i in range(1, n + 1)]
    try:
        from pipeline.history import snapshot_before_save
        snapshot_before_save(root, root / "videos" / f"{shot_id}.mp4", keep=3)
    except Exception:                                   # noqa: BLE001 —— 快照失败不阻塞
        pass
    r = compose.concat_clips(clips, root / "videos" / f"{shot_id}.mp4")
    if not r.get("ok"):
        raise wb_errors.WorkbenchError("MEDIA_OUTPUT_MISSING", f"段重拼失败：{r.get('error')}")
    m = h3plan.load_cuts_manifest(root, shot_id) or {}
    m["concat_ok"] = True
    m["dirty"] = False
    m["concatAt"] = _time.time()
    h3plan.save_cuts_manifest(root, shot_id, m)
    return {"ok": True, "shotId": shot_id, "cuts": n, **{k: r[k] for k in ("mode",) if k in r}}


class SegmentCutEditIn(BaseModel):
    index: int                        # cuts 数组下标
    frame: str | None = None          # 画面描述（首帧 prompt 源）
    shot: str | None = None           # 镜头描述
    camera: str | None = None
    size: str | None = None           # 景别（中景/全景/特写…）
    lens: str | None = None
    seconds: float | None = None


class SegmentEditIn(BaseModel):
    soundscape: str | None = None     # 段级声音（optional 编辑）
    cuts: list[SegmentCutEditIn] = []


@app.patch("/api/storyboard/{pid}/segment/{seg_id}")
def storyboard_segment_edit(pid: str, seg_id: str, body: SegmentEditIn):
    """段级镜头编辑（Rev.3.0 分镜导演台数据源；导演不改 JSON——本端点是唯一写入口）。

    可编辑：切镜画面/镜头描述/景别/运镜/镜头/秒数、段级声音。
    契约校验（不过不写）：seconds>0、段总时长 ≤ maxShotSeconds（出生设定硬约束）、
    camera/size 非空保留原值。写前 history 快照（可回滚）；下游 h3Prompt 不自动重拼——
    前端提示「画面/台词已变更，提示词需复核」（变更传播由 UI 标黄，不自动烧 GPU）。
    """
    pid = _check_pid(pid)
    root = novel.project_dir(pid)
    board_p = root / "storyboard.json"
    board = _read_json(board_p)
    if board is None:
        raise wb_errors.WorkbenchError("FILE", "storyboard.json 不存在（先跑分镜提交）")
    cfg = _read_json(root / "project.json") or {}
    max_s = float(cfg.get("maxShotSeconds") or 15)

    hit_seg, hit_ep = None, None
    for ep in board.get("episodes", []):
        for seg in ep.get("segments", []):
            if isinstance(seg, dict) and str(seg.get("id")) == seg_id:
                hit_seg, hit_ep = seg, ep
                break
    if hit_seg is None:
        raise wb_errors.WorkbenchError("FILE", f"分镜段不存在：{seg_id}")

    cuts = hit_seg.get("cuts") or []
    changed = []
    for e in body.cuts:
        if not (0 <= e.index < len(cuts)):
            raise wb_errors.WorkbenchError("CONFIG", f"切镜下标越界：{e.index}（该段共 {len(cuts)} 切）")
        c = cuts[e.index]
        for field in ("frame", "shot", "camera", "size", "lens"):
            v = getattr(e, field)
            if v is not None:
                v = str(v).strip()
                if field in ("camera", "size") and not v:
                    continue                      # camera/size 不允许清空（保留原值）
                if c.get(field) != v:
                    c[field] = v
                    changed.append(f"cuts[{e.index}].{field}")
        if e.seconds is not None:
            if e.seconds <= 0 or e.seconds > 60:
                raise wb_errors.WorkbenchError("CONFIG", f"切镜秒数必须 0<s≤60，收到 {e.seconds}")
            if c.get("seconds") != e.seconds:
                c["seconds"] = e.seconds
                changed.append(f"cuts[{e.index}].seconds")
    if body.soundscape is not None and body.soundscape.strip() and \
            hit_seg.get("soundscape") != body.soundscape.strip():
        hit_seg["soundscape"] = body.soundscape.strip()
        changed.append("soundscape")

    total = sum(float(c.get("seconds") or 0) for c in cuts)
    if total > max_s + 0.5:
        raise wb_errors.WorkbenchError(
            "CONFIG", f"段总时长 {total:.1f}s 超出生设上限 {max_s}s——请调整各切镜秒数后再保存")

    if changed:
        from pipeline import history as _hist
        _hist.snapshot_before_save(root, board_p)          # 写前快照（可回滚）
        tmp = board_p.with_suffix(".tmp")
        tmp.write_text(json.dumps(board, ensure_ascii=False, indent=1), encoding="utf-8")
        tmp.replace(board_p)
    return {"ok": True, "shotId": seg_id, "changed": changed,
            "seconds_total": round(total, 2), "maxShotSeconds": max_s,
            "note": "画面/台词已变更——该段 h3Prompt/首帧/成片需复核（未自动重跑）" if changed else "无变更"}


class H3ChainRunIn(BaseModel):
    shot_ids: list[str]                  # 按序生成（第 N 段自动链上第 N-1 段产物）
    seed: int | None = None              # 采样种子（None=引擎自动；build_shot_video 有此参）
    seconds: float | None = None
    width: int = 256
    height: int = 448
    chain: bool = True
    concat: bool = False                 # 全部段成功后 ffmpeg 拼接（生成后外部，与链式无关）
    lowvram: bool = False
    aspect_ratio: str | None = None      # 画幅（None=项目出生设定 video_aspect）
    megapixels: float | None = None      # 分辨率面积 MP（None=项目出生设定 video_mp）
    video_plan: str | None = None        # 视频工作流 plan（None=项目出生设定 video_plan）
    video_workflow: str | None = None    # 工作流档案（2026-12-01：official/custom；None=默认链）


def _job_h3chain(pid: str, body: H3ChainRunIn) -> dict:
    """H3 链式 Job worker（P4 新版执行模式）：逐段 → h3-video-service 客户端。

    每段 = 一次服务 execute（Ref2VA 基线分支）；服务端续接（尾帧锚点）待接入，
    chain=True 当前为逐段独立生成并如实标注——单段失败即停（已产出段保留），
    不静默跳过失败段破坏拼接（方案 §5.8）。模型装载/显存由服务进程自管。
    """
    from pipeline import h3prompt as h3prompt_mod
    from pipeline import compose
    from pipeline import h3plan
    from media.media_service_supervisor import ensure_service
    import shutil as _shutil
    root = novel.project_dir(pid)
    ordered = []
    seen_ids = set()
    for sid in body.shot_ids:
        s = _load_h3_shot(root, sid)          # 段级定位（storyboard 派生 / legacy 兜底）
        if s.get("overLimit"):
            raise wb_errors.WorkbenchError(
                "CONFIG", f"段 {sid} 时长 {s['seconds']}s 超单镜上限——先调整分镜再链式生成")
        if s["shotId"] in seen_ids:
            raise wb_errors.WorkbenchError("CONFIG", f"镜头重复：{sid}")
        seen_ids.add(s["shotId"])
        ordered.append(s)
    plan_ids = [s["shotId"] for s in h3plan.build_plan(root).get("shots", [])]
    off_plan = [s["shotId"] for s in ordered if s["shotId"] not in plan_ids]
    if off_plan:
        raise wb_errors.WorkbenchError("FILE", f"镜头不存在（storyboard 分镜段里没有）：{off_plan}")

    client = ensure_service("video")
    if body.chain:
        wb_jobs.logline("[h3chain] 链式模式：分镜标 continuation 的段走 fl2v 尾帧续接，其余独立 Ref2VA")
    (root / "videos").mkdir(parents=True, exist_ok=True)
    _pcfg = _read_json(root / "project.json") or {}   # 出生设定 aspect 回退（与单镜同口径）
    _res = _pcfg.get("resolution") or {}              # 2026-11-29 断链修复：链式此前漏了
    _ar0 = body.aspect_ratio or _res.get("video_aspect") or _pcfg.get("aspect")
    _mp0 = body.megapixels if body.megapixels is not None else _res.get("video_mp")
    _plan0 = body.video_plan or _res.get("video_plan") or None
    _wf = _resolve_video_workflow(body.video_workflow, _res)
    results, prev_id = [], None
    _total = len(ordered)
    for i, shot in enumerate(ordered, 1):
        sid = shot["shotId"]
        wb_jobs.raise_if_cancelled()   # 链式逐段安全点：停止后不再开新段（已完成段保留）
        wb_jobs.report("h3video", f"{i}/{_total} 段", i - 1, _total,
                       f"{sid} · 引擎装载/推理（单段数分钟）")
        try:
            prompt = h3prompt_mod.prompt_for_shot(root, sid) or ""
            # 服务端 @ 兜底解析（@ 永不发给模型）——与单镜同口径
            from pipeline.imgqueue import resolve_at_mentions
            prompt, _at_refs = resolve_at_mentions(root, prompt)
            _auto = _video_refs_for_shot(root, shot) or []
            _seen: set[str] = set()
            _merged: list[str] = []
            for _r in [r["file"] for r in _at_refs] + [str(f) for f in _auto]:
                _k = str(Path(_r).resolve())
                if _k in _seen:
                    continue
                _seen.add(_k)
                _merged.append(_r)
            seconds = float(body.seconds or shot.get("seconds") or 1.0)
            # 续接路由（Continuity-Aware）：分镜标 continuation → 上段尾帧 fl2v 锚定；
            # 无上段/上段缺成片 → 诚实报错停批（不静默降级），已完成段保留
            _c = shot.get("continuity") or {}
            _want_cont = str(_c.get("mode") or "") == "continuation"
            _prev_file = Path(results[-1]["file"]) if results else None
            _ff = None
            if _want_cont:
                if _prev_file is None or not (_root_prev := root / _prev_file).is_file():
                    raise wb_errors.WorkbenchError(
                        "CONFIG",
                        f"{sid} 分镜标记续接上段，但{'本批它是第一段' if _prev_file is None else '上段成片缺失'}"
                        "——重新设计为独立镜头（continuity.mode=independent）或先生成上段")
                _ff = str(_extract_tail_frame(_root_prev))
                wb_jobs.logline(f"[h3chain] {sid} 续接：锚定 {_prev_file.name} 尾帧（fl2v）")
            payload = client.build_shot_video(
                prompt=prompt, seconds=seconds,
                width=int(body.width or 512), height=int(body.height or 512),
                seed=body.seed,
                aspect_ratio=_ar0, megapixels=_mp0, plan=_plan0,
                workflow=_wf,
                refs=None if _ff else (_merged[:8] or None),
                first_frame=_ff)
            result = _execute_cancellable(client, payload, timeout_s=3600.0)
            src = client.artifact_file(result)
            dst = root / "videos" / f"{sid}.mp4"
            # 视频版本保护（2026-11-30 检查结论：链式批量重生成此前同名覆盖、旧版直接丢）
            try:
                from pipeline.history import snapshot_before_save as _snap_v
                _snap_v(root, dst, keep=3)
            except Exception:                           # noqa: BLE001 —— 快照失败不阻塞生成
                pass
            _shutil.copyfile(src, dst)
            r = {"file": f"videos/{sid}.mp4", "seconds": seconds,
                 "engine": "h3_video_service",
                 "timing": (result.get("artifact") or {}).get("timing")}
            results.append(r)
            prev_id = sid                     # 语义占位：真实锚点续接待服务端支持
            wb_jobs.logline(f"[h3chain] 第 {i}/{len(ordered)} 段完成：{sid}")
        except wb_jobs.JobCancelled:
            raise                             # 用户停止：透传（已完成段保留在 results）
        except Exception as e:  # noqa: BLE001 —— 停在失败点；已产出段保留
            err = f"链式第 {i}/{len(ordered)} 段失败（{sid}）：{type(e).__name__}: {e}"
            wb_jobs.logline(f"✗ {err}")
            return {"ok": False, "shots": [s["shotId"] for s in ordered], "results": results,
                    "error": {"error": err, "failedShot": sid}}
    out = {"ok": True, "shots": [s["shotId"] for s in ordered], "chain": body.chain,
           "results": results}
    if body.concat:
        joined = root / "videos" / f"chain-{results[0]['shotId']}-{results[-1]['shotId']}.mp4"
        out["concat"] = compose.concat_clips([root / r["file"] for r in results], joined)
        out["ok"] = bool(out["concat"].get("ok"))
    return out


# ---- Rev.3.2-D2：Prompt Enhancer（GLM-VL 多模态增强，借鉴 Director） ----

class PromptEnhanceIn(BaseModel):
    prompt: str
    task_type: str = "h3_segment"      # h3_segment | grid | character
    image_paths: list[str] = []        # 参考图项目相对路径（喂 GLM-VL 视觉事实）
    language: str = "English"


@app.post("/api/prompt/enhance")
def prompt_enhance(body: PromptEnhanceIn):
    """提示词增强（同步，一次 GLM-VL 调用）：参考图 base64 + 当前 prompt → 改写版。
    生成台「增强」按钮消费；失败 CONFIG 明确报错（不静默用原文顶替）。"""
    pid = (body.__pydantic_extra__ or {}).get("pid")
    root = PROJECTS_DIR / pid if pid else None
    provider = settings.get_active()
    paths = [str(root / p2) for p2 in body.image_paths] if (root and body.image_paths) else []
    from pipeline import prompt_enhance as pe
    text, err = pe.enhance_prompt_sync(prompt=body.prompt, task_type=body.task_type,
                                       image_paths=paths, provider=provider,
                                       language=body.language)
    if err:
        raise wb_errors.WorkbenchError("CONFIG", err)
    return {"ok": True, "prompt": text}


# ---- Rev.3.2-P1-B：快照历史（Prompt Studio 追溯数据源） ----# ---- Rev.3.2-P1-B：快照历史（Prompt Studio 追溯数据源） ----

@app.get("/api/project/{pid}/snapshots")
def project_snapshots(pid: str, limit: int = 50):
    """生成快照列表（新→旧）：id/ts/target/adapter/error——详情读 JSON 文件。"""
    pid = _check_pid(pid)
    root = PROJECTS_DIR / pid
    d = root / "work" / "generation" / "snapshots"
    rows = []
    if d.is_dir():
        for f in sorted(d.glob("snap-*.json"), reverse=True)[:limit]:
            try:
                snap = _read_json(f)
                rows.append({"snapshot_id": snap.get("snapshot_id"), "ts": snap.get("ts"),
                             "target": (snap.get("request") or {}).get("target"),
                             "task_type": (snap.get("request") or {}).get("task_type"),
                             "adapter": (snap.get("profile") or {}).get("adapter_id"),
                             "error": snap.get("error"), "file": f.name})
            except Exception:  # noqa: BLE001
                continue
    return {"snapshots": rows}


@app.get("/api/project/{pid}/snapshots/{sid}")
def project_snapshot_detail(pid: str, sid: str):
    """快照详情：完整请求+编译 Prompt+asset_pins+effective_parameters（只读追溯）。"""
    pid = _check_pid(pid)
    f = PROJECTS_DIR / pid / "work" / "generation" / "snapshots" / f"{sid}.json"
    if not f.is_file():
        raise wb_errors.WorkbenchError("FILE", f"快照不存在：{sid}")
    return _read_json(f)


# ---- Rev.3.2-W-A：AI 原著理解与制作方案（向导重构数据源） ----# ---- Rev.3.2-W-A：AI 原著理解与制作方案（向导重构数据源） ----

class ProjectAnalyzeIn(BaseModel):
    book_name: str | None = None       # 原著文件名（缺省 book.txt）
    force: bool = False


@app.post("/api/project/{pid}/analyze")
def project_analyze(pid: str, body: ProjectAnalyzeIn | None = None):
    """阶段 1：AI 理解原著（job 化）——book.txt → content_analysis.json（产物持久化可重试）。"""
    pid = _check_pid(pid)
    root = PROJECTS_DIR / pid
    book = root / ((body.book_name if body and body.book_name else "book.txt"))
    if not book.is_file():
        raise wb_errors.WorkbenchError("FILE", f"原著文件缺失：{book.name}")
    provider = settings.get_active()
    force = bool(body.force) if body else False
    job = wb_jobs.submit("pipeline", pid,
                         lambda: __import__("pipeline.analysis", fromlist=["analyze"]).analyze_book(
                             root, book, provider, force=force),
                         stage="analysis", label="AI 原著理解")
    return {"job_id": job["jobId"], "taskId": job["taskId"], "kind": job["kind"],
            "project": job["project"], "stage": job["stage"], "status": job["status"]}


@app.post("/api/project/{pid}/plan")
def project_plan(pid: str, body: dict = None):
    """阶段 2：AI 制作方案（job 化）——分析 → production_plan.json（推荐+三备选+理由）。"""
    pid = _check_pid(pid)
    root = PROJECTS_DIR / pid
    provider = settings.get_active()
    force = bool((body or {}).get("force"))
    job = wb_jobs.submit("pipeline", pid,
                         lambda: __import__("pipeline.analysis", fromlist=["make_plan"]).make_plan(
                             root, provider, force=force),
                         stage="plan", label="AI 制作方案")
    return {"job_id": job["jobId"], "taskId": job["taskId"], "kind": job["kind"],
            "project": job["project"], "stage": job["stage"], "status": job["status"]}


@app.get("/api/project/{pid}/wizard")
def project_wizard(pid: str):
    """向导数据源一次拉取：content_analysis + production_plan（缺则 null）。"""
    pid = _check_pid(pid)
    root = PROJECTS_DIR / pid
    from pipeline import analysis as w_analysis
    return w_analysis.load_all(root)


# ---- 引导模式（docs/GUIDED-MODE-DESIGN.md）：状态聚合 + 用户选择持久化 ----


class GuideBranchIn(BaseModel):
    mode: str                        # local | external


class GuideSkipIn(BaseModel):
    step: str                        # assets（videos/final 不可跳过）
    skip: bool = True
    reason: str = "user_skipped"


@app.get("/api/guide/{pid}/state")
def guide_state(pid: str):
    """引导状态一次聚合：七步八态 + recommendedNext + blockers + activeJobs。
    直调业务模块（pipeline.guide），不经 HTTP 自调（评审 §二）。"""
    pid = _check_pid(pid)
    root = PROJECTS_DIR / pid
    if not root.is_dir():
        raise wb_errors.WorkbenchError("FILE", f"项目不存在：{pid}")
    from pipeline import guide as wb_guide
    state = wb_guide.build_state(pid, root)
    try:    # 媒体服务探活附加（视频/出图步骤前端提示用；未启动是常态）
        state["media"] = media_services_health()
    except Exception as e:                               # noqa: BLE001
        state["media"] = {"error": str(e)[:120]}
    return state


@app.post("/api/guide/{pid}/branch")
def guide_branch(pid: str, body: GuideBranchIn):
    """记录内容生成方式选择（A=local / B=external）——锁定后换道走重开引导。"""
    pid = _check_pid(pid)
    if body.mode not in ("local", "external"):
        raise wb_errors.WorkbenchError("CONFIG", f"未知生成方式：{body.mode}（local/external）")
    root = PROJECTS_DIR / pid
    from pipeline import guide as wb_guide
    return {"ok": True, **wb_guide.save_guide_meta(root, branch=body.mode)}


@app.post("/api/guide/{pid}/skip")
def guide_skip(pid: str, body: GuideSkipIn):
    """记录/取消跳过（skipped ≠ 未完成——评审 §一.5）。videos/final 不可跳。"""
    pid = _check_pid(pid)
    if body.step not in ("assets", "keyframes"):
        raise wb_errors.WorkbenchError("CONFIG", f"该步骤不可跳过：{body.step}")
    root = PROJECTS_DIR / pid
    from pipeline import guide as wb_guide
    meta = wb_guide.load_guide_meta(root)
    skipped = dict(meta.get("skipped") or {})
    if body.skip:
        skipped[body.step] = {"reason": body.reason, "ts": _time.strftime("%Y-%m-%d %H:%M:%S")}
    else:
        skipped.pop(body.step, None)
    return {"ok": True, **wb_guide.save_guide_meta(root, skipped=skipped)}


@app.post("/api/guide/{pid}/reset")
def guide_reset(pid: str):
    """重开引导模式：清 branch/skip 记录，产物与出生设定一律不动。"""
    pid = _check_pid(pid)
    root = PROJECTS_DIR / pid
    from pipeline import guide as wb_guide
    return {"ok": True, **wb_guide.reset_guide_meta(root)}


class GuideBookIn(BaseModel):
    text: str


@app.get("/api/guide/{pid}/book")
def guide_book_get(pid: str):
    """引导第 1 步：读取小说原文（编辑对话框回填用）。"""
    pid = _check_pid(pid)
    root = PROJECTS_DIR / pid
    f = root / "book.txt"
    if not f.is_file():
        raise wb_errors.WorkbenchError("FILE", "还没有小说原文（book.txt 不存在）")
    return {"text": f.read_text(encoding="utf-8")}


@app.post("/api/guide/{pid}/book")
def guide_book_save(pid: str, body: GuideBookIn):
    """引导第 1 步：修改小说原文（覆写 book.txt）。
    不级联清除已有产物——下游大纲/剧本是否重做由用户在引导里重跑决定。"""
    pid = _check_pid(pid)
    if not (body.text or "").strip():
        raise wb_errors.WorkbenchError("CONFIG", "小说原文不能是空的")
    root = PROJECTS_DIR / pid
    if not root.is_dir():
        raise wb_errors.WorkbenchError("FILE", f"项目不存在：{pid}")
    (root / "book.txt").write_text(body.text, encoding="utf-8")
    return {"ok": True, "chars": len(body.text.strip())}


@app.post("/api/guide/{pid}/generate-assets")
def guide_generate_assets(pid: str):
    """引导动作：批量补齐缺失的角色/场景设定图（串行 job，已有图自动跳过）。"""
    pid = _check_pid(pid)
    root = PROJECTS_DIR / pid
    from pipeline import imgqueue
    batch = [{"kind": k, "id": x["id"]}
             for k in ("character", "scene")
             for x in imgqueue.collect(root, k, include_done=False)]
    if not batch:
        return {"ok": True, "message": "没有缺失的设定图"}
    return jobs_create(JobIn(kind="imgqueue", project=pid,
                             params={"batch_items": batch, "skip_done": True}))


@app.post("/api/guide/{pid}/generate-videos")
def guide_generate_videos(pid: str):
    """引导动作：串行链式生成全部缺视频段（已完成段不重做）。"""
    pid = _check_pid(pid)
    root = PROJECTS_DIR / pid
    from pipeline import h3plan
    shots = h3plan.build_plan(root).get("shots") or []
    if not shots:
        raise wb_errors.WorkbenchError("FILE", "还没有分镜段（先完成剧本素材）")
    todo = [s["shotId"] for s in shots if not s.get("videoExists")]
    if not todo:
        return {"ok": True, "message": "全部视频段已生成"}
    job = wb_jobs.submit("pipeline", pid, lambda: _job_h3chain(pid, H3ChainRunIn(shot_ids=todo)),
                         stage="h3chain", label=f"引导生成 {len(todo)} 段")
    return {"job_id": job["jobId"], "taskId": job["taskId"], "kind": job["kind"],
            "project": job["project"], "status": job["status"]}


# ---- Rev.3.2-P1-A：角色图片资产系统（模板 / views[] / 主图切换） ----# ---- Rev.3.2-P1-A：角色图片资产系统（模板 / views[] / 主图切换） ----

class CharViewGenerateIn(BaseModel):
    template: str = "primary"          # primary | turnaround | face | expression
    subject: str = ""                  # 英文角色主体描述（缺省 = "{name}, character from {project}"）
    proportion: str = "none"           # none/realistic/anime-standard/anime-8head/anime-teen/chibi
    count: int = 1
    seed: int | None = None


@app.get("/api/library/{pid}/character/{aid}/views")
def char_views_list(pid: str, aid: str):
    """该角色辅助视图列表（views[] + 当前主图 file）。"""
    root = PROJECTS_DIR / pid
    cast_p = root / "cast.json"
    if not cast_p.is_file():
        raise wb_errors.WorkbenchError("FILE", "cast.json 不存在（先跑角色提交）")
    from pipeline import charassets
    return {"views": charassets.load_views(cast_p, aid),
            "primary": (_read_json(cast_p).get("characters") and next(
                (c.get("image", {}).get("file") for c in _read_json(cast_p)["characters"]
                 if c.get("name") == aid), None)) or None}


@app.post("/api/library/{pid}/character/{aid}/views/generate")
def char_view_generate(pid: str, aid: str, body: CharViewGenerateIn):
    """按模板生成辅助视图（job 化）：模板编译 prompt → MOSS 出图 → views[] append。
    image.file 主参考不动——设为主图走独立端点。"""
    pid = _check_pid(pid)
    root = PROJECTS_DIR / pid
    cast_p = root / "cast.json"
    if not cast_p.is_file():
        raise wb_errors.WorkbenchError("FILE", "cast.json 不存在（先跑角色提交）")
    from pipeline import charassets
    subject = body.subject.strip() or f"{aid}, character from project {pid}"
    prompt, ratio = charassets.compile_template(
        body.template, subject=subject, proportion=body.proportion)
    params = {"kind": "character", "id": aid, "positive": prompt,
              "ratio": ratio, "seed": body.seed, "count": body.count,
              "_view_meta": {"template": body.template, "subject": subject,
                             "proportion": body.proportion, "kind_tag": body.template}}
    job = wb_jobs.submit("pipeline", pid,
                         lambda: _job_char_view(pid, aid, params),
                         stage="charview",
                         label=f"角色{charassets.TEMPLATES[body.template]['label']} {aid}")
    return {"job_id": job["jobId"], "taskId": job["taskId"], "kind": job["kind"],
            "project": job["project"], "stage": job["stage"], "status": job["status"]}


def _job_char_view(pid: str, aid: str, params: dict) -> dict:
    from pipeline import charassets, imgqueue
    root = novel.project_dir(pid)
    meta = params.pop("_view_meta", {})
    # P1-A 主参考保护：辅助视图生成不覆盖 image.file（imgqueue 回填会覆盖 file）——
    # 生成前记录原主图，回填后恢复；新产物只进 views[]，设为主图走独立端点。
    cast_p = root / "cast.json"
    primary_before = None
    for c in _read_json(cast_p).get("characters", []):
        if c.get("name") == aid:
            primary_before = (c.get("image") or {}).get("file")
            break
    r = imgqueue.run(root, params["kind"], base=None, only_id=aid,
                     prompt_override=params.get("positive"),
                     negative_override=None, ratio=params.get("ratio"),
                     seed=params.get("seed"), count=params.get("count") or 1,
                     extra_refs=params.get("extra_refs"))
    if primary_before:
        card = charassets.set_primary_from_view(cast_p, aid, primary_before) if False else None
        # 恢复主图：imgqueue backfill_one 覆盖了 file → 还原
        cast = _read_json(cast_p)
        for c in cast.get("characters", []):
            if c.get("name") == aid:
                if (c.get("image") or {}).get("file") != primary_before:
                    c.setdefault("image", {})["file"] = primary_before
                    cast_p.write_text(json.dumps(cast, ensure_ascii=False, indent=1), encoding="utf-8")
                break
    if not r.get("ok"):
        raise wb_errors.WorkbenchError("INTERNAL", f"辅助视图生成失败：{r.get('results', [{}])[0].get('error', '')[:200]}")
    # count>=1 全部产物 append 进 views[]（含 history 版本）
    cast_p = root / "cast.json"
    added = []
    for res in r.get("results", []):
        for h in res.get("history") or [{"file": res.get("file"), "seed": res.get("seed")}]:
            if h.get("file"):
                added.append({**h, "template": meta.get("kind_tag"),
                              "kind": meta.get("kind_tag")})
    if added:
        charassets.append_view(cast_p, aid, {"file": added[-1]["file"],
                                             "items": added, "template": meta.get("kind_tag"),
                                             "proportion": meta.get("proportion")})
    return {"ok": True, "aid": aid, "template": meta.get("kind_tag"),
            "views_added": len(added), "file": added[-1]["file"] if added else None}


@app.post("/api/library/{pid}/character/{aid}/views/set-primary")
def char_view_set_primary(pid: str, aid: str, body: dict):
    """用户主动「设为主图」：views 辅助视图 → image.file（H3 主参考唯一变更入口）。"""
    pid = _check_pid(pid)
    root = PROJECTS_DIR / pid
    cast_p = root / "cast.json"
    view_file = (body or {}).get("file") or ""
    if not view_file:
        raise wb_errors.WorkbenchError("CONFIG", "缺少 file（要设为主图的辅助视图路径）")
    from pipeline import charassets
    card = charassets.set_primary_from_view(cast_p, aid, view_file)
    return {"ok": True, "aid": aid, "primary": card.get("image", {}).get("file"),
            "views": card.get("views") or []}


@app.post("/api/storyboard/{pid}/h3video-chain")
def storyboard_h3video_chain(pid: str, body: H3ChainRunIn):
    """多镜连续生成（job 化）：自动链式传递（上段产物=下段生成条件，衔接自然）；
    每段时长=各自分镜 seconds（不累计）；concat=True 收尾 ffmpeg 拼接样本。
    镜头序列必须与分镜集内顺序一致（链式锚点语义）；首段无成片时用首帧图锚定。"""
    pid = _check_pid(pid)
    root = novel.project_dir(pid)
    from pipeline import h3plan
    ids = [s["shotId"] for s in h3plan.build_plan(root).get("shots", [])]
    missing = [sid for sid in body.shot_ids if sid not in ids]
    if missing:
        raise wb_errors.WorkbenchError("FILE", f"镜头不存在（storyboard 分镜段里没有）：{missing}")
    ordered = [sid for sid in ids if sid in set(body.shot_ids)]   # 强制按分镜顺序
    body2 = body.model_copy(update={"shot_ids": ordered})
    job = wb_jobs.submit("pipeline", pid, lambda: _job_h3chain(pid, body2),
                         stage="h3chain", label=f"连续生成 {len(ordered)} 段")
    return {"job_id": job["jobId"], "taskId": job["taskId"], "kind": job["kind"],
            "project": job["project"], "stage": job["stage"], "status": job["status"]}


# ==================== 统一模型胶水层 API（改造方案 §10） ====================
# Generation Session API（§10.1）+ Model Hub API（§10.2）。
# 现有业务端点保留为兼容 wrapper（§10.3）——内部逐步改走 Gateway。

# ---------------- Model Hub API（§10.2） ----------------

@app.get("/api/model-hub/providers")
def hub_providers():
    """Provider/Profile 统一视图（迁移期 = llm.yaml + generators.yaml + H3 内建档）。"""
    from glue import hub
    return {"profiles": hub.list_profiles(),
            "bindings_default": hub.default_bindings_doc()}


@app.get("/api/model-hub/adapters")
def hub_adapters():
    from glue.adapters import ADAPTER_FACTORIES
    out = [{"adapter_id": k, "class": v.__name__} for k, v in ADAPTER_FACTORIES.items()]
    out.append({"adapter_id": "media", "class": "H3MediaServices（内建：image/video 双服务唯一执行路线）"})
    return {"adapters": out}


@app.get("/api/model-hub/models/{profile_id}/capabilities")
def hub_capabilities(profile_id: str):
    """有效能力 = Adapter 静态声明 ∩ Profile 约束 ∩ Runtime Probe（§6.4）。"""
    from glue import hub
    prof = hub.get_profile(profile_id)
    if prof is None:
        raise HTTPException(404, f"模型档案不存在：{profile_id}")
    return {"profile_id": profile_id, "adapter_id": prof["adapter_id"],
            "capabilities": hub.effective_capabilities(prof["adapter_id"], profile_id)}


@app.post("/api/model-hub/models/{profile_id}/health-check")
def hub_health(profile_id: str):
    from glue import hub
    prof = hub.get_profile(profile_id)
    if prof is None:
        raise HTTPException(404, f"模型档案不存在：{profile_id}")
    import asyncio
    if prof["adapter_id"] == "media":
        # media 档案健康 = 对应 h3 服务 /health（图/视频按 profile_id 分流）
        import urllib.request
        from media.config import load_media_config
        cfg = load_media_config()
        url = cfg.base_url("image" if prof["profile_id"].endswith(":image") else "video")
        try:
            # 本机服务探活绕代理（分发机若设 HTTP_PROXY 且 NO_PROXY 未含 127.0.0.1 会误判）
            _opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
            with _opener.open(url + "/health", timeout=2) as resp:
                return {"ok": resp.status == 200, "detail": json.loads(resp.read().decode("utf-8"))}
        except Exception as e:  # noqa: BLE001
            return {"ok": False, "error": f"{type(e).__name__}: {e}"}
    from glue.adapters import create_adapter
    raw = hub.resolve_profile(profile_id, prof["adapter_id"])
    ad = create_adapter(prof["adapter_id"], raw if isinstance(raw, dict) and prof["adapter_id"] == "llm" else None)
    return asyncio.run(ad.health_check())


@app.post("/api/model-hub/models/{profile_id}/capability-probe")
def hub_probe(profile_id: str):
    """运行时能力探测（GPU/Torch 体检 + 最近测活），结果带 probed_at。"""
    from glue import hub
    prof = hub.get_profile(profile_id)
    if prof is None:
        raise HTTPException(404, f"模型档案不存在：{profile_id}")
    return {"profile_id": profile_id, "probe": hub.runtime_probe(prof["adapter_id"])}


@app.get("/api/model-hub/bindings")
def hub_bindings(project: str | None = None):
    from glue import hub
    out = {"default": hub.default_bindings_doc()["roles"],
           "roles_catalog": sorted(hub.ROLE_DEFAULT_ADAPTER)}
    if project:
        out["project"] = (hub.project_bindings(PROJECTS_DIR / _check_pid(project))).get("roles", {})
    return out


class HubBindingIn(BaseModel):
    task_role: str
    profile_id: str | None = None      # None=清除项目级覆盖回落系统默认


@app.put("/api/model-hub/bindings")
def hub_bindings_put(body: HubBindingIn, project: str):
    """项目级 Role Binding 写入（用户主动选择模型；不支持的组合在绑定即校验拒绝）。"""
    from glue import hub
    root = PROJECTS_DIR / _check_pid(project)
    try:
        doc = hub.set_project_binding(root, body.task_role, body.profile_id)
    except ValueError as e:
        raise HTTPException(400, str(e))
    return {"ok": True, "roles": doc.get("roles", {})}


# ---------- 审片批注（Rev.3.0 Sprint 2 审片工作台） ----------

class ReviewNoteIn(BaseModel):
    shotId: str
    text: str
    ep: int | None = None
    timecode: float | None = None
    kind: str = "general"              # general|剧情|表演|摄影|画面|连续性|声音|节奏
    cutIdx: int | None = None          # 播放时刻落点切（切级生成 2026-11-29：转返工直指单切）
    severity: str = "normal"           # blocker|major|minor|normal（P2：严重程度）


class ReviewNotePutIn(BaseModel):
    status: str | None = None          # open | resolved | wontfix
    text: str | None = None


@app.get("/api/review/{pid}/notes")
def review_notes_list(pid: str, shotId: str | None = None, status: str | None = None):
    pid = _check_pid(pid)
    root = PROJECTS_DIR / pid
    if not root.is_dir():
        raise HTTPException(404, f"项目不存在：{pid}")
    from pipeline import review_notes
    return {"notes": review_notes.list_notes(root, shot_id=shotId, status=status)}


@app.post("/api/review/{pid}/notes")
def review_notes_add(pid: str, body: ReviewNoteIn):
    pid = _check_pid(pid)
    root = PROJECTS_DIR / pid
    if not root.is_dir():
        raise HTTPException(404, f"项目不存在：{pid}")
    from pipeline import review_notes
    try:
        return review_notes.add_note(root, shot_id=body.shotId, text=body.text,
                                     ep=body.ep, timecode=body.timecode, kind=body.kind,
                                     cut_idx=body.cutIdx, severity=body.severity)
    except ValueError as e:
        raise HTTPException(400, str(e))


@app.put("/api/review/{pid}/notes/{note_id}")
def review_notes_update(pid: str, note_id: str, body: ReviewNotePutIn):
    pid = _check_pid(pid)
    root = PROJECTS_DIR / pid
    from pipeline import review_notes
    try:
        return review_notes.update_note(root, note_id, status=body.status, text=body.text)
    except KeyError:
        raise HTTPException(404, f"批注不存在：{note_id}")
    except ValueError as e:
        raise HTTPException(400, str(e))


@app.delete("/api/review/{pid}/notes/{note_id}")
def review_notes_delete(pid: str, note_id: str):
    pid = _check_pid(pid)
    root = PROJECTS_DIR / pid
    from pipeline import review_notes
    return {"ok": review_notes.delete_note(root, note_id)}


@app.get("/api/arrange/{pid}/context")
def arrange_context_api(pid: str, ep: int | None = None):
    """分镜导演台一次性页面上下文（Rev.3.0 重设计）：出生设定/五段进度/集列表/场次树。"""
    pid = _check_pid(pid)
    root = PROJECTS_DIR / pid
    if not root.is_dir():
        raise HTTPException(404, f"项目不存在：{pid}")
    from glue import audit
    return audit.arrange_context(root, ep=ep)


@app.get("/api/pipeline-status/{pid}")
def shuohao_status(pid: str):
    pid = _check_pid(pid)
    return _stage_status(_proj_paths(pid))


# ---------------- 缺口比对补齐端点（§8.1/§3.4/§7.2/G2/§0.1-4） ----------------

@app.get("/api/projects/summary")
def projects_summary():
    """项目总览真实聚合（§8.1）：每项目阶段进度/资产待生成/待审/失败/最近产物——一次请求全带。"""
    from glue import audit
    rows = []
    for d in sorted(PROJECTS_DIR.iterdir()):
        if not d.is_dir() or d.name.startswith("_"):
            continue
        try:
            s = audit.project_summary(d)
            s["name"] = d.name
            rows.append(s)
        except Exception as e:  # noqa: BLE001 —— 单项目聚合失败不拖垮列表
            rows.append({"name": d.name, "error": f"{type(e).__name__}: {e}"})
    return {"projects": rows}


@app.get("/api/library/{pid}/asset/{kind}/{aid}/dependents")
def asset_dependents(pid: str, kind: str, aid: str):
    """下游引用清单（G2 数据源）：资产 → 引用它的分镜段（只读，标黄/重跑提示由前端做）。"""
    pid = _check_pid(pid)
    root = PROJECTS_DIR / pid
    if not root.is_dir():
        raise HTTPException(404, f"项目不存在：{pid}")
    if kind not in ("character", "scene", "prop", "frame"):
        raise wb_errors.WorkbenchError("CONFIG", f"未知资产类型 {kind}")
    from glue import audit
    return {"kind": kind, "id": aid, "dependents": audit.dependents(root, kind, aid)}


class TemplateIn(BaseModel):
    name: str
    body: str
    task_type: str = ""
    task_role: str = ""
    note: str = ""
    scope: str = "project"             # project | global


@app.get("/api/generation/templates")
def templates_list(project: str | None = None, task_type: str | None = None):
    """Prompt 模板列表（§0.1-4 另存为模板；global 跨项目 / project 跟随项目）。"""
    from glue import templates
    root = PROJECTS_DIR / _check_pid(project) if project else None
    rows = templates.list_templates(root, scope="project", task_type=task_type) if project else []
    rows += templates.list_templates(None, scope="global", task_type=task_type)
    return {"templates": rows}


@app.post("/api/generation/templates")
def templates_save(body: TemplateIn, project: str | None = None):
    from glue import templates
    try:
        root = PROJECTS_DIR / _check_pid(project) if project else None
        row = templates.save_template(root, body.scope, name=body.name, body=body.body,
                                      task_type=body.task_type, task_role=body.task_role,
                                      note=body.note)
    except ValueError as e:
        raise HTTPException(400, str(e))
    return row


@app.delete("/api/generation/templates/{template_id}")
def templates_delete(template_id: str, project: str | None = None, scope: str = "project"):
    from glue import templates
    root = PROJECTS_DIR / _check_pid(project) if project else None
    return {"ok": templates.delete_template(root, scope, template_id)}


class ImgQueueRunIn(BaseModel):
    project: str
    kind: str = "character"         # character | scene | prop | grid
    id: str | None = None           # 单卡语义：只跑这一条（编排库点击卡片生成/重生成）
    positive: str | None = None     # 正向提示词覆盖（详情面板编辑后随本次下发）
    ratio: str | None = None        # 2:3 / 16:9 / 9:16（缺省跟 kind 走）
    seed: int | None = None
    count: int | None = None        # 多张语义：每条目出 N 张（种子互不相同）+ history 版本链；None=单张
    megapixels: float | None = None  # 分辨率面积 MP（0.1–16；None=项目出生设定 image_mp）
    batch_items: list | None = None  # 批量包批（#3 方案 B）：[{kind,id,count,overrides}] 单 job 串行跑完整清单
    skip_done: bool | None = None    # 批量防呆（2026-11-28）：True=跳过已有图条目（未补齐视图/断点续跑）；缺省 False=勾上即重生成
    refs: list | None = None         # 显式 @ 引用（GW 提示词 @ 资产，2026-11-28）：[{kind,name,file}]——优先于自动派生


class ProjectEpIn(BaseModel):
    project: str
    ep: int | None = None           # None = 全量


@app.post("/api/imgqueue/run")
def imgqueue_run(body: ImgQueueRunIn):
    """编排库「生成图片」：真调 imgqueue（job 化，POST 即返回 job_id 轮询）。
    body.id 指定单张（点卡片出图）；缺省 = 补齐该 kind 全部缺图。
    body.count>1 = 每条目出 N 张（资料库「生成 ×3」），全部版本进契约 history 链。"""
    params = {"kind": body.kind}
    if body.id:
        params["id"] = body.id
    if body.positive:
        params["positive"] = body.positive
    if body.ratio:
        params["ratio"] = body.ratio
    if body.seed is not None:
        params["seed"] = body.seed
    if body.count is not None:
        params["count"] = body.count
    if body.megapixels is not None:
        params["megapixels"] = body.megapixels
    if body.batch_items:                       # 批量包批：kind='batch' 只是占位，真清单在 batch_items
        params["batch_items"] = body.batch_items
    if body.skip_done is not None:
        params["skip_done"] = body.skip_done
    if body.refs:
        params["extra_refs"] = body.refs          # GW @ 引用：显式参考优先于 seg_ref_plan 自动派生
    return jobs_create(JobIn(kind="imgqueue", project=body.project, params=params))


@app.get("/api/skillpack/{pid}")
def export_skillpack(pid: str):
    """导出 skillpack（小说+流水线能力资料包）：SKILL.md + book.txt + 出生设定 +
    5 个 shuohao skill 原版快照 + run_pipeline.py。上传给云端 agent 代跑五阶段，
    拿回 result.zip 走 POST /api/skillpack/{pid}/import 补齐流水线。"""
    pid = _check_pid(pid)
    root = PROJECTS_DIR / pid
    if not root.is_dir():
        raise HTTPException(404, f"项目不存在：{pid}")
    from pipeline import skillpack
    zpath = skillpack.export_zip(pid)
    from urllib.parse import quote
    from fastapi.responses import FileResponse
    name = zpath.name
    ascii_name = name.encode("ascii", "ignore").decode() or "skillpack.zip"
    return FileResponse(zpath, media_type="application/zip",
                        headers={"Content-Disposition":
                                 f"attachment; filename=\"{ascii_name}\"; "
                                 f"filename*=UTF-8''{quote(name)}"})


@app.post("/api/skillpack/{pid}/import")
async def import_skillpack(pid: str, pack_file: UploadFile = File(...),
                           coherent: bool = False):
    """导入 skillpack 结果包（out/*.json）：依赖序逐阶段——本地已有契约跳过（永不覆盖）；
    缺失阶段先结构预检再本地质量门复验，过门落盘；失败输出结构化错误清单
    （stage/code/violations/hint）供云端 AI 修复后重交。
    coherent=true：整套替换——包内是一套自洽生成，本地同名契约先快照留档 history/ 再覆盖
    （前端在 CONSISTENCY_MISMATCH 分歧确认后带此参重试）。"""
    pid = _check_pid(pid)
    root = PROJECTS_DIR / pid
    if not root.is_dir():
        raise HTTPException(404, f"项目不存在：{pid}")
    import tempfile, os as _os
    tmp = Path(tempfile.gettempdir()) / f"skillpack-{pid}-{int(_time.time())}.zip"
    tmp.write_bytes(await pack_file.read())
    try:
        from pipeline import skillpack
        res = skillpack.import_result_zip(pid, tmp, coherent=coherent)
        # 导入成功 = 用户实际走了「交给其他 AI」道（2026-11-30 用户实测：导入后
        # 引导卡在第 2 步——external 卡只改了前端高亮，branch 从未落盘，
        # choose_method 永远 pending）。行为即选择：自动记录 external 分道。
        if res.get("applied"):
            from pipeline import guide as wb_guide
            if not wb_guide.load_guide_meta(root).get("branch"):
                wb_guide.save_guide_meta(root, branch="external")
        return res
    except wb_errors.WorkbenchError as e:
        raise HTTPException(e.status, {"code": e.code, "hint": e.hint, "detail": e.detail}) from e
    except Exception as e:  # noqa: BLE001
        raise wb_errors.classify(e) from e
    finally:
        tmp.unlink(missing_ok=True)


@app.post("/api/compose/run")
def compose_run(body: ProjectEpIn):
    """出片按钮：真调 compose.compose（job 化）。"""
    return jobs_create(JobIn(kind="compose", project=body.project, params={"ep": body.ep or 1}))


@app.get("/api/pipeline/{pid}")
def pipeline_status(pid: str):
    pid = _check_pid(pid)
    stages = [{"n": n, "slug": slug, "title": title,
               "done": novel.load_artifact(pid, n) is not None}
              for n, (slug, title) in novel.STAGES.items()]
    return {"project": pid, "stages": stages}


@app.post("/api/stage/{pid}/{n}/run")
def stage_run(pid: str, n: int, body: StageRunIn):
    """老六阶段管线（同步端点）。阶段 6（分镜）逐镜增量落盘，进度走 job 协议打点。"""
    pid = _check_pid(pid)
    provider = settings.get_active()
    if not provider:
        raise wb_errors.WorkbenchError("CONFIG", "未配置 LLM 档案：请先到设置页添加并激活")
    try:
        return novel.run_stage(pid, n, provider, input_text=body.input_text)
    except Exception as e:  # noqa: BLE001
        raise wb_errors.classify(e) from e


@app.get("/api/stage/{pid}/{n}/artifacts")
def stage_artifacts(pid: str, n: int):
    pid = _check_pid(pid)
    art = novel.load_artifact(pid, n)
    if art is None:
        raise HTTPException(404, f"阶段 {n} 尚无产物")
    return {"stage": n, "result": art}


@app.post("/api/queue/collect/{pid}/{stage}")
def queue_collect(pid: str, stage: int):
    pid = _check_pid(pid)
    try:
        return {"items": []}  # 旧队列端点待 imgqueue 接管
    except ValueError as e:
        raise HTTPException(400, settings.sanitize_error(str(e))) from e


@app.post("/api/queue/run/{pid}")
def queue_run(pid: str, body: QueueRunIn):
    """一段一段生成（逐条 GenSpec 适配层出图）+ 自动回填 JSON。

    同步端点：FastAPI 自动丢线程池跑，不阻塞事件循环（引擎 init 内含 asyncio.run）。
    """
    pid = _check_pid(pid)
    try:
        raise HTTPException(501, "生图队列重构中（imgqueue 真实契约版）")
    except ValueError as e:
        raise HTTPException(400, settings.sanitize_error(str(e))) from e
    except Exception as e:  # noqa: BLE001
        raise HTTPException(502, settings.sanitize_error(str(e))) from e


# ---- 前端静态托管（2026-11-28）：后端直接服务 site/dist，单进程 9100 ----
# 根因：前端此前依赖 vite 开发服务器（9200，跑在黑色控制台窗口里）——关窗/崩溃即 9200 死：
# 页面黑屏、热更新断线、前端修复永远到不了浏览器。现在同源托管构建产物：无 node、无第二窗口、
# 刷新即最新构建（index.html no-store；带哈希的 assets 走 /assets 静态挂载可长缓存）。
_DIST = Path(__file__).resolve().parent.parent / "site" / "dist"
if _DIST.is_dir():
    from fastapi.staticfiles import StaticFiles
    from fastapi.responses import FileResponse as _FileResponse
    app.mount("/assets", StaticFiles(directory=str(_DIST / "assets")), name="assets")

    @app.get("/{full_path:path}", include_in_schema=False)
    def _spa(full_path: str):
        if full_path.startswith(("api/", "docs", "openapi.json")):
            raise HTTPException(404, "Not Found")
        cand = (_DIST / full_path).resolve() if full_path else None
        if cand is not None and cand.is_file() and cand.is_relative_to(_DIST.resolve()):
            return _FileResponse(cand, headers={"Cache-Control": "no-cache"})
        return _FileResponse(_DIST / "index.html", headers={"Cache-Control": "no-store"})


@app.on_event("startup")
def _restore_jobs():
    wb_jobs.load_snapshot()     # 重启后最近任务可查（jobs.json 快照 → 内存）
    # 外置 CF 自动回收看门狗（2026-11-30 用户定案）：auto 拉起的 CF 在
    # 「CF 队列空 + 工作台任务清空」持续 60s 后直接杀进程树（用户手动拉起不受影响）。
    try:
        import sys as _sys
        _svcs = str(Path(__file__).resolve().parent.parent / "services")
        if _svcs not in _sys.path:
            _sys.path.insert(0, _svcs)
        from h3_shared.comfy_autolaunch import start_autostop_watchdog

        def _busy() -> int:
            jobs = wb_jobs.list_jobs(limit=50)
            return sum(1 for j in jobs
                       if (j.get("status") or "").lower() in ("running", "pending"))

        _r = start_autostop_watchdog(_busy)
        logging.getLogger("workbench.api").info(
            "ComfyUI 自动回收看门狗已启动（空闲阈值 %ss%s）",
            _r.get("idle_s"), "，已运行" if _r.get("already") else "")
    except Exception as e:                                  # noqa: BLE001 —— 看门狗失败不阻断启动
        logging.getLogger("workbench.api").warning("ComfyUI 自动回收看门狗启动失败：%s", e)


# ---------- 舞蹈路线（简单改造 2026-12-02）：上传图/音乐/歌词 → 统一 Runner ----------
@app.post("/api/dance/run")
async def dance_run(
        pid: str = Form(...),
        route: str = Form("dance"),
        seconds: float = Form(12.5),
        prompt: str = Form(""),
        lyric_text: str = Form(""),
        base_url: str = Form(""),
        images: list[UploadFile] = File(None),
        music: UploadFile = File(None),
        lyrics: UploadFile = File(None),
        image_workflow: UploadFile = File(None),
        video_workflow: UploadFile = File(None),
        video_file: UploadFile = File(None),
        project_file: UploadFile = File(None)):
    """生成舞蹈/短剧任务并后台执行统一 Runner；返回任务 id 供轮询。不做分镜。

    project_file：Skillpack（外部 AI）产出的完整 project.json——提供即原样执行，
    其余表单项忽略（分层：程序只执行，创作归 Skillpack/AI）。"""
    from pipeline import dance as dance_mod
    try:
        imgs = [(f.filename, await f.read()) for f in (images or []) if f and f.filename]
        mus = (music.filename, await music.read()) if music and music.filename else None
        lyr = (lyrics.filename, await lyrics.read()) if lyrics and lyrics.filename else None
        iwf = (image_workflow.filename, await image_workflow.read()) \
            if image_workflow and image_workflow.filename else None
        vwf = (video_workflow.filename, await video_workflow.read()) \
            if video_workflow and video_workflow.filename else None
        vfile = (video_file.filename, await video_file.read()) \
            if video_file and video_file.filename else None
        pjf = (project_file.filename, await project_file.read()) \
            if project_file and project_file.filename else None
        return dance_mod.create_task(
            pid, images=imgs, music=mus, lyrics_file=lyr, lyrics_text=lyric_text,
            route=route, seconds=float(seconds), base_prompt=prompt,
            image_workflow=iwf, video_workflow=vwf, video_file=vfile,
            base_url=base_url.strip() or "http://127.0.0.1:8188",
            project_file=pjf)
    except ValueError as e:
        raise HTTPException(400, str(e))
    except Exception as e:  # noqa: BLE001
        raise HTTPException(500, f"舞蹈流水线启动失败：{type(e).__name__}: {e}")


@app.get("/api/dance/status/{pid}/{task}")
def dance_status(pid: str, task: str):
    from pipeline import dance as dance_mod
    try:
        return dance_mod.task_status(pid, task)
    except ValueError as e:
        raise HTTPException(404, str(e))


if __name__ == "__main__":
    import os
    import uvicorn
    from config.server_settings import host as _host
    # host 决策链：WB_HOST 环境变量 > 设置页「服务模式」lan_mode > 127.0.0.1
    uvicorn.run(app, host=_host(), port=9100, log_level="info")
