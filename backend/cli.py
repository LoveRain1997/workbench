# -*- coding: utf-8 -*-
"""ComfyExe Workbench CLI —— AI 命令行入口。

设计目标：让 AI agent（或任何命令行调用方）不打开浏览器就能驱动工作台全流程：
建项目 → 跑流水线 → 导出/导入三种包 → 查状态。

约定：
- 所有调用走运行中的后端 HTTP（唯一执行通道：job 锁 / 质量门 / 断点续跑全部生效），不绕过。
- 默认输出人话摘要；加 --json 输出原始 JSON（机器可读）。
- 退出码：0 成功，1 失败，2 后端不可达。
- 后端启动：双击 run_backend.bat，或 `python backend/api.py`（端口 9100）。

用法：python backend/cli.py <命令> [参数]   （或 python -m cli ...，在 backend/ 下）
帮助：python backend/cli.py help
"""
from __future__ import annotations

import json
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

BASE = "http://127.0.0.1:9100"
PROG = "python backend/cli.py"

STAGES = ["outline", "cast", "art", "script", "storyboard"]  # 五阶段（站位已砍）
STAGE_KEYS_API = {"outline": "outline", "cast": "characters", "art": "art",
                  "script": "script", "storyboard": "storyboard"}  # dk：提交 id ≠ 状态键


# ---------------------------------------------------------------- http helpers
def _req(method: str, path: str, body=None, raw: bool = False, timeout: int = 120):
    url = BASE + path
    data = None
    headers = {}
    if body is not None:
        data = json.dumps(body).encode("utf-8")
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            payload = r.read()
            if raw:
                return payload, dict(r.headers)
            return json.loads(payload.decode("utf-8")), None
    except urllib.error.HTTPError as e:
        try:
            detail = json.loads(e.read().decode("utf-8", "replace"))
        except Exception:  # noqa: BLE001
            detail = {"detail": str(e)}
        d = detail.get("detail") if isinstance(detail.get("detail"), dict) else detail
        code = d.get("code", "HTTP") if isinstance(d, dict) else "HTTP"
        hint = d.get("hint", "") if isinstance(d, dict) else str(d)[:300]
        msg = d.get("detail", "") if isinstance(d, dict) else ""
        raise CliError(code, f"{hint}{('：' + msg) if msg else ''}") from e
    except urllib.error.URLError as e:
        raise CliError("BACKEND_DOWN",
                       f"后端不可达（{BASE}）。启动：双击 run_backend.bat，或命令行 `python backend/api.py`") from e


class CliError(Exception):
    def __init__(self, code: str, hint: str):
        super().__init__(f"[{code}] {hint}")
        self.code = code
        self.hint = hint


def _get(path: str, **kw):
    return _req("GET", path, **kw)


def _post(path: str, body=None, **kw):
    return _req("POST", path, body=body, **kw)


def _download(path: str, out: Path | None) -> Path:
    payload, headers = _req("GET", path, raw=True, timeout=600)
    name = "bundle.zip"
    cd = headers.get("Content-Disposition") or headers.get("content-disposition") or ""
    if "filename*=" in cd:
        from urllib.parse import unquote
        name = unquote(cd.split("filename*=")[-1].split("'")[-1])
    elif 'filename="' in cd:
        name = cd.split('filename="')[1].split('"')[0]
    target = out or Path.cwd() / name
    target.write_bytes(payload)
    return target


def _out(data, json_mode: bool):
    if json_mode:
        print(json.dumps(data, ensure_ascii=False, indent=1))
    return data


# ---------------------------------------------------------------- commands
def cmd_status(args):
    data, _ = _get("/api/projects/summary") if False else (None, None)
    projects = _get("/api/projects")[0]
    health = None
    try:
        health = _get("/api/media-services/health")[0]
    except CliError:
        pass
    out = {"backend": BASE, "projects": projects, "media": health}
    _out(out, args.json)
    if not args.json:
        names = projects if isinstance(projects, list) else (projects.get("projects") or projects.get("items") or [])
        print(f"后端 {BASE} 在线 · 项目 {len(names)} 个")
        for p in names[:20]:
            if isinstance(p, dict):
                print(f"  {p.get('pid') or p.get('name')}: {p.get('stage') or p.get('summary') or ''}")
            else:
                print(f"  {p}")


def cmd_project_list(args):
    projects, _ = _get("/api/projects")
    _out(projects, args.json)
    if not args.json:
        names = projects if isinstance(projects, list) else (projects.get("projects") or projects.get("items") or [])
        print(f"项目 {len(names)} 个：")
        for p in names:
            print(" ", p.get("pid") or p.get("name") if isinstance(p, dict) else p)


def cmd_project_status(args):
    st, _ = _get(f"/api/pipeline-status/{_q(args.pid)}")
    _out(st, args.json)
    if not args.json:
        birth = st.get("birth") or {}
        print(f"项目 {args.pid} · 出生设定：{json.dumps(birth, ensure_ascii=False)}" if birth else f"项目 {args.pid}")
        detail = st.get("detail") or {}
        for key in STAGES:
            dk = STAGE_KEYS_API[key]
            det = detail.get(dk) or detail.get(key) or {}
            status = det.get("status") or ("done" if st.get(dk) or st.get(key) else "pending")
            err = det.get("last_error") or ""
            extra = f" units={det.get('units')} gate_fail={det.get('gate_fail')}" if det else ""
            print(f"  {key:<12} {status:<8}{extra}{(' last_error: ' + err[:120]) if err else ''}")


def cmd_project_create(args):
    """multipart 表单：项目名 + 小说文件（或 --text 直接传文本）。"""
    book_path = Path(args.book) if args.book else None
    if not book_path and not args.text:
        raise CliError("CONFIG", "需要 --book <小说.txt 路径> 或 --text <全文>")
    boundary = "----WBCLI9f3d"
    parts = []
    def field(name, value):
        parts.append(f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"\r\n\r\n{value}\r\n'.encode())
    field("name", args.name)
    field("aspect", args.aspect)
    field("tier", args.tier)
    field("prompt_lang", args.lang)
    if args.text:
        field("book_text", args.text)
    if book_path:
        content = book_path.read_bytes()
        parts.append(
            f'--{boundary}\r\nContent-Disposition: form-data; name="book_file"; filename="{book_path.name}"\r\n'
            f"Content-Type: text/plain\r\n\r\n".encode() + content + b"\r\n")
    parts.append(f"--{boundary}--\r\n".encode())
    body = b"".join(parts)
    req = urllib.request.Request(BASE + "/api/projects/full", data=body, method="POST",
                                 headers={"Content-Type": f"multipart/form-data; boundary={boundary}"})
    try:
        with urllib.request.urlopen(req, timeout=300) as r:
            data = json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        raise CliError("HTTP", f"创建失败 HTTP {e.code}: {e.read().decode('utf-8', 'replace')[:300]}") from e
    except urllib.error.URLError as e:
        raise CliError("BACKEND_DOWN", f"后端不可达（{BASE}）") from e
    _out(data, args.json)
    if not args.json:
        print(f"项目已创建：{args.name}（下一步：{PROG} run {args.name}）")


def cmd_run(args):
    """跑流水线：缺省自动从下一未完成阶段续跑全链；--stage 指定单阶段。轮询 job 到终态。"""
    params = {"stage": args.stage} if args.stage else {}
    body = {"kind": "pipeline", "project": args.pid, "params": params}
    job, _ = _post("/api/jobs", body)
    job_id = job.get("job_id")
    if not args.json:
        print(f"job {job_id} 已启动（stage={args.stage or '自动续跑'}），轮询中…")
    last_len = 0
    while True:
        time.sleep(args.interval)
        j, _ = _get(f"/api/jobs/{_q(job_id)}")
        if args.json:
            _out(j, True) if j.get("done") else None
        else:
            logs = j.get("log") or []
            for line in logs[last_len:]:
                print(" ", line)
            last_len = len(logs)
        if j.get("done"):
            status = j.get("status")
            if status == "done":
                if not args.json:
                    print(f"✅ 完成：{(j.get('result') or {}).get('stages') or '阶段产物已落盘'}")
                else:
                    _out(j, True)
                return 0
            err = j.get("error") or {}
            raise CliError(err.get("code", status.upper()),
                           (err.get("hint") or "") + (f"：{err.get('detail')}" if err.get("detail") else ""))
        if args.once:
            _out(j, args.json)
            return 0


def cmd_export(args):
    what = args.what
    q = f"?ep={args.ep}" if getattr(args, "ep", None) and what == "mmxpack" else ""
    path = {"skillpack": f"/api/skillpack/{_q(args.pid)}",
            "mmxpack": f"/api/mmxpack/{_q(args.pid)}{q}",
            "bundle": f"/api/export/{_q(args.pid)}"}[what]
    target = _download(path, Path(args.out) if args.out else None)
    if not args.json:
        hints = {
            "skillpack": "发给外部 AI：按包内 SKILL.md 跑五阶段 → 回传 result.zip → cli import skillpack",
            "mmxpack": "在 ComfyUI 导演台点「导入导演包」直接出片",
            "bundle": "外部生成物料后 cli import bundle 回填",
        }
        print(f"已下载：{target}（{target.stat().st_size / 1e6:.1f} MB）\n用法：{hints[what]}")
    _out({"file": str(target), "bytes": target.stat().st_size}, args.json)


def cmd_import(args):
    what, pid, src = args.what, args.pid, Path(args.file)
    if not src.is_file():
        raise CliError("FILE", f"文件不存在：{src}")
    if what == "skillpack":
        boundary = "----WBCLIimp"
        body = (f'--{boundary}\r\nContent-Disposition: form-data; name="pack_file"; filename="{src.name}"\r\n'
                f"Content-Type: application/zip\r\n\r\n").encode() + src.read_bytes() + f"\r\n--{boundary}--\r\n".encode()
        req = urllib.request.Request(BASE + f"/api/skillpack/{_q(pid)}/import", data=body, method="POST",
                                     headers={"Content-Type": f"multipart/form-data; boundary={boundary}"})
        with urllib.request.urlopen(req, timeout=600) as r:
            data = json.loads(r.read().decode("utf-8"))
    else:  # bundle：JSON 本体（zip 需先解出 bundle.json 或走前端）；这里支持 .json 直接提交
        if src.suffix.lower() == ".zip":
            raise CliError("CONFIG", "bundle 导入走 JSON 本体：解压 zip 取出 *.json 后传路径")
        data, _ = _post(f"/api/import/{_q(pid)}", json.loads(src.read_text(encoding="utf-8")), timeout=600)
    _out(data, args.json)
    if not args.json:
        applied = data.get("applied") or data.get("written") or []
        skipped = data.get("skipped") or []
        print(f"导入完成：applied/written={applied} skipped={len(skipped) if isinstance(skipped, list) else skipped}")


def cmd_assets(args):
    lib, _ = _get(f"/api/library/{_q(args.pid)}")
    _out(lib, args.json)
    if not args.json:
        for kind in ("character", "scene", "prop", "grid"):
            items = lib.get(kind) or lib.get(kind + "s") or []
            done = sum(1 for a in items if isinstance(a, dict) and (a.get("image") or {}).get("file"))
            print(f"  {kind:<10} {done}/{len(items)} 有图")


def cmd_jobs(args):
    if args.job_id:
        j, _ = _get(f"/api/jobs/{_q(args.job_id)}")
        _out(j, args.json)
        if not args.json:
            print(f"{j.get('job_id')} {j.get('status')} stage={j.get('stage') or ''} done={j.get('done')}")
            for line in (j.get("log") or [])[-10:]:
                print(" ", line)
        return
    jobs, _ = _get("/api/jobs")
    _out(jobs, args.json)
    if not args.json:
        for j in (jobs if isinstance(jobs, list) else jobs.get("jobs") or [])[:30]:
            print(f"  {j.get('job_id') or j.get('id')} {j.get('status'):<10} {j.get('kind')} {j.get('stage') or ''}")


def cmd_jobs_cancel(args):
    data, _ = _post(f"/api/jobs/{_q(args.job_id)}/cancel")
    _out(data, args.json)
    if not args.json:
        print(f"已请求取消：{args.job_id}（安全点退出，已完成部分保留）")


def cmd_help(args):
    print(__doc__.strip() if hasattr(__doc__, "strip") else __doc__)
    print("""
命令一览：
  status                          后端/媒体/项目总览
  project list                    项目列表
  project status <pid>            五阶段状态 + 出生设定
  project create --name N --book 小说.txt [--aspect 9:16|16:9] [--tier low|hd] [--lang en|zh] [--text 全文]
  run <pid> [--stage outline|cast|art|script|storyboard] [--interval 3] [--once]
                                  跑流水线（缺省自动续跑全链；AI 轮询到终态，逐行吐日志）
  export skillpack|mmxpack|bundle <pid> [-o 输出路径]
  import skillpack <pid> <result.zip> | import bundle <pid> <bundle.json>
  assets <pid>                    资产概览（人物/场景/道具/宫格 各多少有图）
  jobs [job_id] / jobs cancel <job_id>
  全局：--json 输出原始 JSON（机器可读）
""")
    return 0


def _q(s: str) -> str:
    from urllib.parse import quote
    return quote(str(s), safe="")


# ---------------------------------------------------------------- main
def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    args = type("A", (), {"json": "--json" in argv})()
    argv = [a for a in argv if a != "--json"]
    if not argv or argv[0] in ("help", "-h", "--help"):
        return cmd_help(args)
    cmd, rest = argv[0], argv[1:]
    try:
        if cmd == "status":
            return cmd_status(args)
        if cmd == "project":
            sub = rest[0] if rest else "list"
            if sub == "list":
                return cmd_project_list(args)
            if sub == "status":
                args.pid = rest[1]; return cmd_project_status(args)
            if sub == "create":
                args.name = _opt(rest, "--name", required=True)
                args.book = _opt(rest, "--book")
                args.text = _opt(rest, "--text")
                args.aspect = _opt(rest, "--aspect", default="9:16")
                args.tier = _opt(rest, "--tier", default="low")
                args.lang = _opt(rest, "--lang", default="en")
                return cmd_project_create(args)
        if cmd == "run":
            args.pid = rest[0]
            args.stage = _opt(rest, "--stage")
            args.interval = float(_opt(rest, "--interval", default="3"))
            args.once = "--once" in rest
            return cmd_run(args)
        if cmd == "export":
            args.what, args.pid = rest[0], rest[1]
            args.out = _opt(rest, "-o")
            args.ep = _opt(rest, "--ep")
            return cmd_export(args)
        if cmd == "import":
            args.what, args.pid, args.file = rest[0], rest[1], rest[2]
            return cmd_import(args)
        if cmd == "assets":
            args.pid = rest[0]; return cmd_assets(args)
        if cmd == "jobs":
            if rest and rest[0] == "cancel":
                args.job_id = rest[1]; return cmd_jobs_cancel(args)
            args.job_id = rest[0] if rest else None
            return cmd_jobs(args)
        return cmd_help(args)
    except CliError as e:
        print(f"ERROR {e}", file=sys.stderr)
        return 1
    except IndexError:
        print("参数不足，跑 `python backend/cli.py help` 看用法", file=sys.stderr)
        return 1
    return 0


def _opt(rest, flag, default=None, required=False):
    if flag in rest:
        return rest[rest.index(flag) + 1]
    if required:
        raise CliError("CONFIG", f"缺少参数 {flag}")
    return default


if __name__ == "__main__":
    sys.exit(main())
