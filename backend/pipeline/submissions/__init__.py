# -*- coding: utf-8 -*-
"""提交注册表 + 通用执行器（用户定稿架构公式的唯一管线引擎）。

- registry.json：声明式提交注册表（五件套契约见文件头 description）
- runner.py：通用执行器（run_submission / build_tree / read_record / load_registry）
"""
from pipeline.submissions import runner  # noqa: F401
