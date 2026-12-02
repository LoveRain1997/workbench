# -*- coding: utf-8 -*-
"""ComfyUI 自动拉起（2026-11-30 用户定案：comfyapi 模式不需要用户先手动开 CF）。

原理：ComfyUI 本身就是 server 模式（``python main.py --listen … --port …``，官方
整合包的 run_nvidia_gpu.bat 也只是包了这层并透传 %*）。工作台在 comfyapi 模式下
提交前探活 /system_stats；不可达且设置里配了 CF 安装目录 → 自动定位入口命令行
拉起（无窗口、日志落盘），等端口就绪后照常提交工作流。

生命周期：独立进程（**不**挂 Job Object——用户自己的服务，后端死不陪葬，同
supervisor 双向恢复哲学的简化版）；pid 文件 + 手动停止端点。

只依赖标准库：backend 与引擎进程（services/）都可 import。
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time
import urllib.parse
import urllib.request
from pathlib import Path

_BATS = ("run_nvidia_gpu.bat", "run_nvidia.bat", "run.bat", "run_cpu.bat")
_MAIN_CANDS = ("main.py", "ComfyUI/main.py")


def state_dir() -> Path:
    """pid/日志目录：supervisor 注入 WB_COMFY_STATE_DIR；缺省 ~/.workbuddy/comfy-launcher。"""
    d = Path(os.environ.get("WB_COMFY_STATE_DIR")
             or (Path.home() / ".workbuddy" / "comfy-launcher"))
    d.mkdir(parents=True, exist_ok=True)
    return d


def _http_ok(base_url: str, timeout: float = 4.0) -> bool:
    try:
        with urllib.request.urlopen(base_url.rstrip("/") + "/system_stats",
                                    timeout=timeout) as r:
            return r.status == 200
    except Exception:                                      # noqa: BLE001
        return False


def detect_entry(install_dir: Path) -> dict:
    """安装目录 → 启动方式探测。返回 {mode, cmd_hint, notes}；mode ∈ bat/python/none。"""
    notes: list[str] = []
    bat = next((install_dir / b for b in _BATS if (install_dir / b).is_file()), None)
    if bat is not None:
        return {"mode": "bat", "bat": bat.name, "cmd_hint": f"cmd /c {bat.name}", "notes": notes}
    main_py = next((install_dir / m for m in _MAIN_CANDS if (install_dir / m).is_file()), None)
    if main_py is None:
        return {"mode": "none", "cmd_hint": "", "notes":
                [f"目录里没有 {_BATS[0]} 也没有 main.py——确认这是 ComfyUI 安装根目录"
                 "（含 main.py 或官方整合包 bat）"]}
    cands = [p for p in (install_dir / "python_embeded" / "python.exe",
                         install_dir / "ComfyUI" / "python_embeded" / "python.exe",
                         install_dir / "standalone-env" / "python.exe",
                         install_dir / "ComfyUI" / "standalone-env" / "python.exe",
                         install_dir / "venv" / "Scripts" / "python.exe") if p.is_file()]
    py = next((p for p in cands if _py_has_torch(p)), None)
    if py is None:
        # 回落链（都要有 torch 才能跑 CF server）：工作台 runtime python（媒体服务
        # 同款，必有 torch+cuda）→ 当前进程 python（backend venv / 引擎 runtime）。
        rt = Path(__file__).resolve().parents[1] / "runtime" / "python" / "python.exe"
        if rt.is_file() and _py_has_torch(rt):
            py = rt
            notes.append("安装目录里的 python 没检测到 torch——用工作台 runtime python"
                         "（与媒体服务同款，torch+cuda 可用）")
        else:
            py = Path(sys.executable)
            notes.append("安装目录里的 python 没检测到 torch——回落用当前运行时 python")
    return {"mode": "python", "cmd_hint": f"{py.name} {main_py} --listen … --port …",
            "notes": notes, "python": str(py), "main": str(main_py)}


def _py_has_torch(py: Path) -> bool:
    """文件系统级探测该 python 是否装了 torch（embedded 与 venv 两种布局）。"""
    base = py.parent                      # embedded: python_embeded/
    for cand in (base / "Lib" / "site-packages" / "torch",
                 base.parent / "Lib" / "site-packages" / "torch"):
        if cand.is_dir():
            return True
    return False


def _port_of(base_url: str) -> int:
    m = urllib.parse.urlparse(base_url)
    return int(m.port or (443 if m.scheme == "https" else 80))


def _pid_alive(pid: int) -> bool:
    try:
        # 中文 Windows tasklist 输出是 GBK——用字节捕获+GBK 解码（text=True 默认
        # utf-8 会 UnicodeDecodeError 丢掉全部输出，把活进程误判成死）。
        out = subprocess.run(["tasklist", "/FI", f"PID eq {pid}"], capture_output=True,
                             timeout=10).stdout.decode("gbk", errors="replace") or ""
        return str(pid) in out
    except Exception:                                      # noqa: BLE001
        return False


def _meta_path() -> Path:
    return state_dir() / "comfyui.meta.json"


def _write_meta(pid: int, auto: bool, base_url: str) -> None:
    """记录拉起元数据：auto=是否自动拉起（True=引擎探活自动拉起，可被看门狗回收；
    False=用户在设置页手动拉起，视为保持驻留意图）。"""
    try:
        _meta_path().write_text(json.dumps({
            "pid": pid, "auto": bool(auto), "base_url": base_url,
            "ts": time.strftime("%Y-%m-%d %H:%M:%S"),
        }, ensure_ascii=False), encoding="utf-8")
    except Exception:                                      # noqa: BLE001
        pass


def _read_meta() -> dict | None:
    try:
        return json.loads(_meta_path().read_text(encoding="utf-8"))
    except Exception:                                      # noqa: BLE001
        return None


def _clear_meta() -> None:
    try:
        _meta_path().unlink(missing_ok=True)
    except Exception:                                      # noqa: BLE001
        pass


def cf_queue_idle(base_url: str, timeout: float = 4.0) -> bool:
    """CF 自身队列是否空闲（官方 /queue：queue_running/queue_pending 均空 = 没在跑）。"""
    try:
        with urllib.request.urlopen(base_url.rstrip("/") + "/queue",
                                    timeout=timeout) as r:
            q = json.loads(r.read().decode("utf-8", "replace"))
        return not (q.get("queue_running") or q.get("queue_pending"))
    except Exception:                                      # noqa: BLE001
        return False


def ensure_running(base_url: str, install_dir: Path, *, extra_args: str = "",
                   wait_s: float = 300.0, auto: bool = True) -> dict:
    """探活 → 不可达且给了安装目录 → 拉起并等就绪。返回 {running, reused, pid}。

    auto（2026-11-30 用户定案）：自动拉起（引擎探活路径）记录 auto=True——
    任务队列清空后由后端看门狗直接杀掉；用户在设置页手动拉起 auto=False 保持驻留。
    抛 ComfySubmitError（复用提交层的错误码约定）：入口找不到 / 启动早退 / 等待超时。"""
    from h3_shared.comfy_submit import ComfySubmitError
    if _http_ok(base_url):
        return {"running": True, "reused": True}           # 已在跑——不动 meta（保留原 auto 语义）
    install_dir = Path(install_dir).resolve()
    if not install_dir.is_dir():
        raise ComfySubmitError("MEDIA_VALIDATION",
                               f"ComfyUI 安装目录不存在：{install_dir}——到设置页填有效路径")
    det = detect_entry(install_dir)
    if det["mode"] == "none":
        raise ComfySubmitError("MEDIA_VALIDATION", det["notes"][0])
    port = _port_of(base_url)
    extra = extra_args.split() if extra_args.strip() else []
    if det["mode"] == "bat":
        argv = ["cmd", "/c", str(install_dir / det["bat"])]
        if port != 8188:
            argv += ["--port", str(port)]
        argv += extra
        cwd = install_dir
    else:
        argv = [det["python"], det["main"], "--listen", "127.0.0.1", "--port", str(port)]
        argv += extra
        cwd = install_dir
    sd = state_dir()
    log_f = open(sd / "comfyui.log", "ab")                 # noqa: SIM115 —— 进程生命周期内持有
    env = {**os.environ, "PYTHONUTF8": "1", "PYTHONUNBUFFERED": "1"}
    try:
        proc = subprocess.Popen(
            argv, cwd=str(cwd), env=env, stdout=log_f, stderr=subprocess.STDOUT,
            creationflags=subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0)
    except Exception as e:                                 # noqa: BLE001
        raise ComfySubmitError("MEDIA_SERVICE_DOWN", f"ComfyUI 拉起失败：{e}") from e
    (sd / "comfyui.pid").write_text(str(proc.pid), encoding="utf-8")
    _write_meta(proc.pid, auto, base_url)
    deadline = time.time() + wait_s
    while time.time() < deadline:
        if proc.poll() is not None:
            tail = b""
            try:
                log_f.flush()
                tail = (sd / "comfyui.log").read_bytes()[-600:]
            except Exception:                              # noqa: BLE001
                pass
            raise ComfySubmitError(
                "MEDIA_SERVICE_DOWN",
                f"ComfyUI 进程启动即退出（exit={proc.returncode}）。日志尾部："
                + tail.decode("utf-8", "replace"))
        if _http_ok(base_url, timeout=3.0):
            return {"running": True, "reused": False, "pid": proc.pid}
        time.sleep(2.0)
    raise ComfySubmitError(
        "MEDIA_SERVICE_DOWN",
        f"ComfyUI 已拉起（pid {proc.pid}）但 {wait_s:g}s 内端口 {port} 未就绪——"
        "首次启动装自定义节点可能较慢；稍后在设置页看状态或重试")
    # log_f 由子进程共享持有到轮询结束；这里主动关（进程已 detached，句柄不影响它写）


def status(base_url: str) -> dict:
    """可达性 + 记录的 pid/存活 + 自动回收语义（auto=自动拉起实例，空闲会被回收）。"""
    sd = state_dir()
    pid = None
    try:
        pid = int((sd / "comfyui.pid").read_text(encoding="utf-8").strip())
    except Exception:                                      # noqa: BLE001
        pid = None
    meta = _read_meta() or {}
    return {"reachable": _http_ok(base_url), "pid": pid,
            "pid_alive": bool(pid and _pid_alive(pid)),
            "auto": bool(meta.get("auto")),
            "autostop_idle_s": autostop_idle_s()}


def stop() -> dict:
    """taskkill 进程树（bat → cmd → python 链）。"""
    from h3_shared.comfy_submit import ComfySubmitError
    sd = state_dir()
    pid = None
    try:
        pid = int((sd / "comfyui.pid").read_text(encoding="utf-8").strip())
    except Exception:                                      # noqa: BLE001
        pass
    if not pid or not _pid_alive(pid):
        _clear_meta()
        return {"ok": True, "stopped": False, "note": "没有在跑的记录"}
    r = subprocess.run(["taskkill", "/pid", str(pid), "/t", "/f"],
                       capture_output=True, text=True, timeout=15)
    if r.returncode != 0:
        raise ComfySubmitError("MEDIA_SERVICE_DOWN", f"停止失败：{r.stderr or r.stdout}")
    _clear_meta()
    return {"ok": True, "stopped": True, "pid": pid}


# ---------------------------------------------------------------- 自动回收看门狗
# 2026-11-30 用户定案：「当你（自动）拉起来完成后，完成了任务，需要直接杀死——
# 注意队列任务完成再杀」。只回收 auto=True 的实例（用户手动拉起=保持驻留意图）。
# 杀的条件四条同时持续满足 IDLE 秒：auto 实例 + pid 活着 + CF 自身队列空 + 工作台任务清空。

_watchdog_started = False


def autostop_idle_s() -> int:
    """空闲回收阈值（秒）。WB_COMFY_AUTOSTOP_IDLE_S 覆盖；默认 60；<=0 = 关闭自动回收。"""
    try:
        return int(os.environ.get("WB_COMFY_AUTOSTOP_IDLE_S") or 60)
    except (TypeError, ValueError):
        return 60


def _watchdog_loop(busy_fn, idle_s: int, poll_s: float) -> None:
    import logging
    log = logging.getLogger("workbench.comfy-autostop")
    idle_since: float | None = None
    while True:
        time.sleep(poll_s)
        if idle_s <= 0:
            continue                                       # 关闭态：只睡不判
        meta = _read_meta()
        if not meta or not meta.get("auto"):
            idle_since = None
            continue
        pid = int(meta.get("pid") or 0)
        base_url = str(meta.get("base_url") or "")
        if not pid or not _pid_alive(pid):
            _clear_meta()                                  # 进程已不在——清记录
            idle_since = None
            continue
        try:
            busy = int(busy_fn() or 0)
        except Exception:                                  # noqa: BLE001
            busy = 1                                       # 查询失败按忙处理（宁可留着）
        calm = (busy == 0 and _http_ok(base_url, timeout=3.0)
                and cf_queue_idle(base_url, timeout=3.0))
        now = time.time()
        if not calm:
            idle_since = None
            continue
        if idle_since is None:
            idle_since = now
            continue
        if now - idle_since >= idle_s:
            try:
                stop()
                log.info("ComfyUI 自动回收：auto 拉起实例空闲 %ds（CF 队列空 + 工作台无任务）→ 已杀进程树", idle_s)
            except Exception as e:                         # noqa: BLE001
                log.warning("ComfyUI 自动回收失败（下轮重试）：%s", e)
            idle_since = None


def start_autostop_watchdog(busy_fn, poll_s: float = 15.0) -> dict:
    """启动自动回收看门狗（幂等；后端进程内单实例守护线程）。"""
    global _watchdog_started
    if _watchdog_started:
        return {"ok": True, "already": True}
    _watchdog_started = True
    idle_s = autostop_idle_s()
    threading = __import__("threading")
    t = threading.Thread(target=_watchdog_loop, args=(busy_fn, idle_s, poll_s),
                         name="comfy-autostop", daemon=True)
    t.start()
    return {"ok": True, "idle_s": idle_s}
