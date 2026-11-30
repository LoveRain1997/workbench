# -*- coding: utf-8 -*-
"""开发期残留进程清理：杀 python -c 内联引擎测试残留（GPU 持有者），
保留后端(9100)/预览(9200)/非内联 python（活动 agent 任务）。"""
import subprocess

def gpu_pids():
    out = subprocess.run(["nvidia-smi", "--query-compute-apps=pid", "--format=csv,noheader"],
                         capture_output=True, text=True, timeout=15).stdout
    return {int(x) for x in out.split() if x.isdigit()}

def inline_pythons():
    out = subprocess.run(["powershell", "-NoProfile", "-Command",
        "Get-CimInstance Win32_Process -Filter \"Name='python.exe'\" | "
        "Where-Object { $_.CommandLine -match ' -c ' } | Select-Object -ExpandProperty ProcessId"],
        capture_output=True, text=True, timeout=30).stdout
    return {int(x) for x in out.split() if x.isdigit()}

stale = gpu_pids() & inline_pythons()
for pid in sorted(stale):
    subprocess.run(["taskkill", "/F", "/PID", str(pid)], capture_output=True)
    print("killed", pid)
print(f"清理完成：杀 {len(stale)} 个；GPU 持有者 {len(gpu_pids())} 个")
