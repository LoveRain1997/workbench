# -*- coding: utf-8 -*-
"""媒体服务进程监管（实施文档 §13 / §21.2，Workbench 侧）。

- 启动：spawn 独立 python 跑服务的 ``app/main.py``，日志写进 work/logs/；
- 就绪判定：``/health/live`` 通过（实施文档 §19.3：ready 才是模型就绪，live 只表示活着）；
- 端口占用语义（§21.6）：端口上的服务**是本产品**（/v1/runtime/status 报告同名服务）
  → 复用；是陌生进程 → 启动失败并明确报错，**不静默复用**；
- 停止：Windows 上 ``taskkill /pid /t /f`` 杀**进程树**（Controller + Engine 子进程一起带走，
  §21.5）——只杀 Controller 会留下 torch 进程占显存。
"""

from __future__ import annotations

import os
import subprocess
import sys
import time
from pathlib import Path


from media.media_client import MediaClient, build_media_client

WORKBENCH_ROOT = Path(__file__).resolve().parents[2]
SERVICE_REPO = {"image": "h3-image-service", "video": "h3-video-service"}
DEFAULT_PORT = {"image": 8121, "video": 8122}


class MediaServiceSupervisor:
    """一个服务（image / video）的启停与健康探测。"""

    def __init__(self, kind: str, *, base_url: str | None = None, port: int | None = None,
                 service_root: Path | None = None, python: str | None = None,
                 data_dir: Path | None = None, startup_timeout_s: float = 60.0,
                 mode: str | None = None, models_root: str | None = None,
                 input_root: str | None = None, plan: str | None = None,
                 megapixels: float | None = None):
        self.kind = kind
        self.port = port or DEFAULT_PORT[kind]
        self.base_url = base_url or f"http://127.0.0.1:{self.port}"
        self.service_root = Path(service_root
                                 or WORKBENCH_ROOT / "services" / SERVICE_REPO[kind])
        self.python = python or sys.executable
        self.data_dir = Path(data_dir or WORKBENCH_ROOT / "backend" / "work"
                             / "media" / f"h3-{kind}")
        self.startup_timeout_s = startup_timeout_s
        self.mode = mode                      # vendor（真实模型）/ fixture（零 GPU）
        self.models_root = models_root        # MEDIA_MODELS_ROOT
        self.input_root = input_root          # 参考图/音频/视频源根目录
        self.plan = plan                      # image：目标模型家族 plan（engine/ 下）
        self.megapixels = megapixels          # image：H3 档案 ratio→尺寸目标面积（MP）
        self.proc: subprocess.Popen | None = None
        self._log_file = None
        self.client: MediaClient = build_media_client(kind, self.base_url)

    # ---- 启动 / 复用 ----
    def start(self) -> dict:
        """启动服务进程并等 /health/live。已在跑的本产品服务 → 直接复用。"""
        if self.is_alive():
            return {"started": False, "reused": True, "base_url": self.base_url}
        main_py = self.service_root / "app" / "main.py"
        if not main_py.is_file():
            raise RuntimeError(f"找不到服务入口：{main_py}")
        self.data_dir.mkdir(parents=True, exist_ok=True)
        log_dir = self.data_dir / "logs"
        log_dir.mkdir(parents=True, exist_ok=True)
        self._log_file = open(log_dir / "service.log", "ab")     # noqa: SIM115 —— 进程生命周期内持有
        engine_main = self.service_root / "engine" / "main.py"
        entry = engine_main if engine_main.is_file() else main_py   # P2/P3 实装入主
        argv = [self.python, str(entry), "--port", str(self.port)]
        if self.mode:
            argv += ["--mode", self.mode]
        argv += ["--service", self.kind, "--vendor-root", str(self.service_root)]
        if self.models_root:
            argv += ["--models-root", self.models_root]
        if self.input_root:
            argv += ["--input-root", self.input_root]
        if self.plan:
            argv += ["--plan", self.plan]
        env = {**os.environ, "PYTHONUTF8": "1",
               "PYTHONUNBUFFERED": "1",      # 2026-11-29：stdout 实时落盘——装载/采样进度立即可见
               "MEDIA_SERVICE_PORT": str(self.port),
               "MEDIA_DATA_DIR": str(self.data_dir)}
        # 执行后端切换（2026-11-30「CF API 交互模式」）：设置选 comfyapi 时，
        # 服务照常编译，但 /execute 改投用户自己的 ComfyUI（原生 API）。
        try:
            from config.engine_mode import service_env as _exec_env
            env.update(_exec_env())
        except Exception:                                  # noqa: BLE001
            pass
        # 导入自定义工作流目录（2026-11-30「工作流导入入口」）：comfyapi 模式且
        # 用户已导入时，引擎执行优先投这张图（只填输入占位符）。无条件注入路径，
        # 引擎侧自行判断存在性（managed 模式不读）。
        try:
            from config.custom_workflow import dir as _cw_dir
            env["WB_CUSTOM_WORKFLOW_DIR"] = str(_cw_dir())
        except Exception:                                  # noqa: BLE001
            pass
        # ComfyUI 自动拉起配置（2026-11-30）：引擎提交前探活失败 → 命令行拉起 CF
        try:
            from config.comfy_launcher import env as _cl_env
            env.update(_cl_env())
        except Exception:                                  # noqa: BLE001
            pass
        if self.megapixels:
            env["MEDIA_IMAGE_MEGAPIXELS"] = str(self.megapixels)
        # 多目录模型仓（2026-11-30）：附加根经 env 传给引擎（folder_paths 附加注册）
        try:
            from media.config import load_media_config as _lmc
            _extras = [str(r) for r in (_lmc().extra_roots or [])]
            if _extras:
                env["MEDIA_MODELS_EXTRA_ROOTS"] = os.pathsep.join(_extras)
        except Exception:                                  # noqa: BLE001
            pass
        env["MEDIA_IDLE_UNLOAD_S"] = str(getattr(_cfg_for_env(), "idle_unload_s", 300))
        # 双向恢复（2026-11-28）：不再用 Job Object kill-on-close（优雅重启会误杀
        # 已装载模型的服务）。改为心跳看门狗（kernel._orphan_watchdog_loop）：
        # 优雅重启 → handoff 宽限标记，服务存活、新后端收养（模型不重载）；
        # 后端真死 → 心跳丢失，服务自杀释放显存（孤儿物理根除）。
        env["WB_ORPHAN_WATCHDOG"] = "1"
        from robust.logsetup import LOG_DIR
        env["WB_BACKEND_HB"] = str(LOG_DIR / "backend.heartbeat")
        self.proc = subprocess.Popen(
            argv, cwd=str(self.service_root), env=env,
            stdout=self._log_file, stderr=subprocess.STDOUT,
            # 不弹黑窗（§21.9：不让用户看到多个黑窗口）
            creationflags=subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0)
        # 孤儿防护已由心跳看门狗接管（见上 env 注释）；pid 文件供诊断/排查。
        (self.data_dir / "service.pid").write_text(str(self.proc.pid), encoding="utf-8")
        self._wait_live()
        return {"started": True, "reused": False, "base_url": self.base_url,
                "pid": self.proc.pid}

    def _wait_live(self) -> None:
        deadline = time.time() + self.startup_timeout_s
        while time.time() < deadline:
            if self.proc and self.proc.poll() is not None:
                raise RuntimeError(
                    f"{self.kind} 服务进程提前退出（exit={self.proc.returncode}），"
                    f"日志：{self.data_dir / 'logs' / 'service.log'}")
            if self.client.health_live():
                owner = self._owner_kind()
                if owner is not None and owner != self.kind:
                    raise RuntimeError(
                        f"端口 {self.port} 被别的服务占用（{owner}）——不静默复用（§21.6）")
                return
            time.sleep(0.2)
        raise RuntimeError(f"{self.kind} 服务 {self.startup_timeout_s:.0f}s 内未就绪"
                           f"（{self.base_url}），日志：{self.data_dir / 'logs' / 'service.log'}")

    def _owner_kind(self) -> str | None:
        """端口上如果是本产品的服务，返回它的 kind；陌生进程返回 None。"""
        try:
            status = self.client.runtime_status()
            return str(status.get("service")) if status.get("service") in SERVICE_REPO else None
        except Exception:                                  # noqa: BLE001
            return None

    # ---- 探测 / 停止 ----
    def is_alive(self) -> bool:
        if self.proc is not None and self.proc.poll() is not None:
            return False
        owner = self._owner_kind()
        return owner == self.kind

    def status(self) -> dict:
        if not self.is_alive():
            return {"kind": self.kind, "running": False, "base_url": self.base_url}
        return {"kind": self.kind, "running": True, "base_url": self.base_url,
                **(self.client.runtime_status() or {})}

    def stop(self, *, timeout: float = 10.0) -> None:
        proc, self.proc = self.proc, None
        if self._log_file is not None:
            self._log_file.close()
            self._log_file = None
        if proc is not None and proc.poll() is None:
            if sys.platform == "win32":
                # /t 杀进程树：Engine 是 Controller 的子进程，必须一起带走（§21.5）
                subprocess.run(["taskkill", "/pid", str(proc.pid), "/t", "/f"],
                               capture_output=True, timeout=timeout, check=False,
                               creationflags=0x08000000 if sys.platform == "win32" else 0)
            else:
                proc.terminate()
                try:
                    proc.wait(timeout=timeout)
                except subprocess.TimeoutExpired:
                    proc.kill()
        elif proc is None and self.client.health_live():
            # 跨代次兜底（2026-11-30 实测：后端重启后 restart 只拿到空句柄 →
            # stop 空转 → start 撞见旧实例直接复用，设置永远不生效）：
            # 服务由上一代后端拉起且还活着 → 按端口找 pid 杀进程树。
            kill_by_port(self.kind, timeout=timeout)
        # 等端口真的释放，避免下一次启动撞上 TIME_WAIT 里的旧实例
        deadline = time.time() + timeout
        while time.time() < deadline:
            if not self.client.health_live():
                return
            time.sleep(0.1)


# ---- Windows Job Object：媒体服务子进程生命周期绑定后端（不允许孤儿任务） ----
_JOB_HANDLE = None


def _assign_to_job_object(proc) -> None:
    """把服务子进程挂进后端进程的 Job Object（JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE）。

    后端进程存活期间 Job 句柄不关——子进程正常跑；后端退出/被杀时句柄随进程
    消亡，Job 按 KILL_ON_JOB_CLOSE 终止全部成员：服务进程连带死亡、显存立即释放，
    残留推理（孤儿任务）被物理终止而非放任跑完。"""
    if sys.platform != "win32":
        return
    global _JOB_HANDLE
    import ctypes
    k32 = ctypes.windll.kernel32
    if _JOB_HANDLE is None:
        class _BasicLimit(ctypes.Structure):
            _fields_ = [
                ("PerProcessUserTimeLimit", ctypes.c_ulonglong),
                ("PerJobUserTimeLimit", ctypes.c_ulonglong),
                ("LimitFlags", ctypes.c_uint32),
                ("MinimumWorkingSetSize", ctypes.c_size_t),
                ("MaximumWorkingSetSize", ctypes.c_size_t),
                ("ActiveProcessLimit", ctypes.c_uint32),
                ("Affinity", ctypes.c_size_t),
                ("PriorityClass", ctypes.c_uint32),
                ("Reserved", ctypes.c_uint32)]
        _JOB_HANDLE = k32.CreateJobObjectW(None, None)
        info = _BasicLimit()
        info.LimitFlags = 0x00002000          # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        k32.SetInformationJobObject(_JOB_HANDLE, 9,   # JobObjectBasicLimitInformation
                                    ctypes.byref(info), ctypes.sizeof(info))
    k32.AssignProcessToJobObject(_JOB_HANDLE, int(proc._handle))


def kill_by_port(kind: str, *, timeout: float = 10.0) -> dict:
    """按端口找服务进程并 taskkill 进程树（UI「终止引擎」/ 确认孤儿立即停止）。

    与 spawn 句柄无关（收养/跨后端代次均可用）：netstat 找 LISTENING pid →
    taskkill /t /f 连 Engine 子进程一起带走，显存立即归还。下次生成重拉。"""
    port = DEFAULT_PORT[kind]
    flags = 0x08000000 if sys.platform == "win32" else 0      # CREATE_NO_WINDOW
    out = subprocess.run(["netstat", "-ano"], capture_output=True, text=True,
                         encoding="utf-8", errors="ignore",
                         creationflags=flags, check=False).stdout
    pid = None
    for line in out.splitlines():
        parts = line.split()
        if len(parts) >= 5 and parts[3] == "LISTENING" and parts[1].endswith(f":{port}"):
            pid = int(parts[4])
            break
    if pid is None:
        return {"ok": False, "msg": f"端口 {port} 无监听进程"}
    subprocess.run(["taskkill", "/pid", str(pid), "/t", "/f"],
                   capture_output=True, timeout=timeout, check=False, creationflags=flags)
    return {"ok": True, "pid": pid, "msg": f"{kind} 服务进程树已终止（pid {pid}），显存已释放"}


def _cfg_for_env():
    """惰性取配置（仅 env 透传用；失败返回空对象避免阻塞服务启动）。"""
    try:
        from media.config import load_media_config
        return load_media_config()
    except Exception:                           # noqa: BLE001
        return object()


def ensure_service(kind: str) -> MediaClient:
    """按配置确保 image/video 服务在跑（没起就拉起），返回就绪的客户端。

    imgqueue / h3video worker 生成前调用——服务挂了会自动重启，模型由
    服务进程自管（keep_loaded）。服务起不来的异常原样上抛（不静默回退）。"""
    from media.config import load_media_config
    cfg = load_media_config()
    sup = MediaServiceSupervisor(
        kind, base_url=cfg.base_url(kind), mode=cfg.mode(kind),
        python=(cfg.image_python if kind == "image" else cfg.video_python) or None,
        models_root=cfg.model_assets_root or None,
        input_root=cfg.input_root or None,
        plan=cfg.image_plan if kind == "image" else None,
        megapixels=cfg.image_megapixels if kind == "image" else None,
        startup_timeout_s=180.0)   # vendor 首启 = torch import + 闭包自检 + 模型探测（180s 足够）
    sup.start()
    return sup.client
