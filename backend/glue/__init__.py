# -*- coding: utf-8 -*-
"""统一模型胶水层（改造方案 §6）：业务管线只描述「要完成什么任务」。

层次（§14.C）：导演交互层 → 业务生产层（submissions/imgqueue/h3video）→ **AI 模型胶水层（本包）**。
- contracts：TaskRequest/TaskResult/Capability 标准契约
- adapters：LLM / MOSS / H3 三个 Adapter（底层执行方式不统一，执行语义原样保留）
- compilers：业务语义 → 模型输入（llm / moss_image / h3_prompt / vision）
- gateway：校验→编译→执行→归一→不可变快照；Chain Job 编排
- hub：Provider/Profile/Capability/RoleBinding（迁移期权威 = llm.yaml + generators.yaml）
- sessions：Generation Session / Artifact / activate（候选→正式版本唯一入口）
- resources：GPU ResourceManager 门面（mutex/unload/watchdog/CUDA 检查复用 engine.direct）
"""
