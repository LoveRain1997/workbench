# H3 Video Service

MiniMax H3 视频（FL2VA / Ref2VA + **原生音轨**）推理的独立服务（实施文档 Rev.3.0）。
结构与纪律见姊妹仓库 `h3-image-service` 的 README——两仓库**各自保留一份相同 revision
的 vendor snapshot**，不建第三个共享仓库（实施文档 §2.4）。

## 视频特有口径

- **音频**（§19.7.2.1，全局约束）：声音一律由 H3 原生音轨直出（24 FPS 视频 + 32kHz
  立体声），audio VAE 必须 **fp32**；不做 TTS、不做后期配音；显存不足降分辨率/时长/步数，
  **不降音频组件**。产物校验含 ffprobe 音轨检查（P2 起生效；fixture 如实标注未校验）。
- **shot / chain 契约**（§7.2）：`shot {shotId, charRefs, sceneRefs, styleRefs, gridFile}`
  按"场景→宫格→人物→风格"；`chain {mode, prevVideo, guideFrames, noiseStrength}`
  为链式续接（尾帧加噪 0.5 + 同步音频）。
- **显存断崖**（§19.7.1/§19.7.6）：8g 档硬拉 1344×768 是内存墙不是算力问题——
  协商直接 422，不静默降档。帧数必须 `17n + 5`（P2 Engine 落地时强制）。

## 跑

```bash
python app/main.py --port 8122
python -m pytest tests -q
```

## 许可

vendor 部分源自 ComfyUI（**GPL-3.0**）——同图片服务，决策未定前不得对外分发。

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
