# -*- coding: utf-8 -*-
"""外部数据目录环境变量契约（WB_DATA_DIR/WB_PROJECTS_DIR/WB_PATHS_YAML——启动器 bat 注入）。

用子进程导入，避免模块级常量在 pytest 进程里被 reload 污染其它用例。
"""

import os
import subprocess
import sys
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]


def test_env_dir_overrides(tmp_path):
    data = tmp_path / "data"
    projects = tmp_path / "user-projects"
    paths_yaml = tmp_path / "paths.yaml"
    env = os.environ.copy()
    env.update({"WB_DATA_DIR": str(data), "WB_PROJECTS_DIR": str(projects),
                "WB_PATHS_YAML": str(paths_yaml), "PYTHONUTF8": "1"})
    code = (
        "from config import settings, paths\n"
        "from robust import jobs, logsetup\n"
        "from pipeline import novel, exim\n"
        "import api\n"
        "print('PROJECTS', api.PROJECTS_DIR, novel.PROJECTS_DIR, exim.PROJECTS_DIR)\n"
        "print('DATA', settings.CONFIG_PATH, settings.LOG_DIR)\n"
        "print('LOGS', jobs.JOBS_FILE, logsetup.LOG_DIR)\n"
        "print('PATHS', paths.CONFIG_PATH)\n"
    )
    r = subprocess.run([sys.executable, "-c", code], cwd=str(BACKEND), env=env,
                       capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stderr
    out = r.stdout
    assert f"PROJECTS {projects} {projects} {projects}" in out
    assert f"DATA {data / 'config' / 'llm.yaml'} {data / 'logs'}" in out
    assert f"LOGS {data / 'logs' / 'jobs.json'} {data / 'logs'}" in out
    assert f"PATHS {paths_yaml}" in out
