# H3 Image Service

MiniMax H3 图片推理的独立服务（实施文档：《Workbench-H3双服务剥离实现文档.md》Rev.3.0）。
**保留实现、剥离框架**：模型执行代码（vendor/comfy，B+ 依赖闭包）原样复制、保留 `comfy.*`
import 路径；Workflow / Node / PromptServer / UI 不复制；本仓库自研的只有服务层。

## 形态（实施文档 §6.2）

```
FastAPI Controller（本服务，不 import torch / vendor）
   └─ Engine 子进程（P2：独立 Python + vendor/comfy + torch）
        ↓ Artifact
projects/<pid>/images/<kind>/ + 资产回填（Workbench 侧）
```

- **P1（当前）**：Controller + 任务状态机 + **fixture 模式**（固定 PNG、不碰 GPU、
  产物如实标 `fixture: true`）。
- **P2**：vendor 落地（闭包 275 文件，见主仓 `tools/vendor_closure/`）+ Engine 子进程。
- 切换由 Workbench 的 `config/media-services.yaml` `execution.image_backend` 声明：
  `fixture` | `h3_image_service`。

## 跑

```bash
# 独立启动（fixture 模式，默认端口 8121）
python app/main.py --port 8121
# 测试
python -m pytest tests -q
```

配置：`config/default.yaml`（环境变量覆盖 `MEDIA_SERVICE_PORT` / `MEDIA_DATA_DIR` /
`MEDIA_VRAM_PROFILE` / `MEDIA_EXECUTION_MODE` / `MEDIA_MODELS_ROOT`）。

## 契约（§7.1）

`GET /health/live` · `GET /health/ready` · `GET /v1/runtime/status` · `GET /v1/models`
· `POST /v1/tasks` · `GET /v1/tasks/{id}` · `GET /v1/tasks/{id}/artifact` ·
`POST /v1/tasks/{id}/cancel`

任务状态机：`queued → running → completed | failed | cancelled | interrupted`。
幂等只认显式 `idempotency_key`；档位协商（8g / 12g / 16g_plus）按实施文档 §19.7.3——
请求高于 Engine 档位 → 422，**不静默降档**。

## 硬约束（H3 图片，§19.1）

`steps=6`（PDD 校准）/ `cfg=1`（蒸馏无 CFG）/ 无 negative prompt / prompt 原样 4096 token 截断。

## 许可

vendor 部分源自 ComfyUI（**GPL-3.0**）——分发义务见主仓 `tools/vendor_closure/README.md`
的 P0 结论；GPL 决策（是否闭源）未定前不得对外分发。

## 共享内核 h3_shared（2026-11-28 定稿：单一代码源，取代手工同步）

engine 骨架（错误码表 / EngineState / execute 模板 / HTTP 四端点）收敛到
``../h3_shared/``（workbench/services/h3_shared，单一份代码，两服务 import 同一源）：

- ``h3_shared/errors.py`` —— MEDIA_* 码表 + MediaError（engine/errors.py 是兼容垫片）
- ``h3_shared/kernel.py`` —— EngineKernel（execute 模板 + vendor import 诚实门 +
  degraded 健康语义）+ build_handler（/health /v1/import-check /v1/runtime/status /v1/execute）

本服务仓只保留**服务特化**：engine/main.py 的 EngineState 子类
（_provider / _parse_request / _finalize / _extra_import_modules）+ main() argparse、
engine/inference.py、engine/wf_runtime.py、engine/graph_plan*.json（含顶层
``model_files`` 声明——模型文件名的唯一权威源）。

改共享骨架 = 只改 ``services/h3_shared/``，两服务同时生效，无需镜像同步。
