# -*- coding: utf-8 -*-
"""商业级稳健层（MVP-1）。

- logsetup：统一 rotating 日志（logs/wb.log 5MB×5）+ task_id 串联 + 敏感信息脱敏
- errors：错误分类码（NETWORK/GATE_FAIL/MODEL_MISSING/…）+ 人话 hint → HTTP detail={code,hint,detail}
- jobs：job 表 + 统一进度协议 {stage, step, done, total, detail}（管线打点 / 前端轮询）

分层硬规则：本包只被 backend 侧 import；对外协议只有 JSON（job 行 / 错误 payload）。
"""
