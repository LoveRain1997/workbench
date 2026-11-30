# -*- coding: utf-8 -*-
"""engine.errors 兼容垫片：实体已收敛到 h3_shared/errors.py（单一代码源）。

保留本模块路径是为了 ``from engine.errors import MediaError`` 的既有 import
（inference.py / wf_runtime.py 等）不需要改动。
"""

from h3_shared.errors import *          # noqa: F401,F403
from h3_shared.errors import HINTS, HTTP_STATUS, MediaError  # noqa: F401
