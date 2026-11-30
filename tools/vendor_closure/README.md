# H3 双服务剥离 · P0 扫描结论（2026-11-27）

扫描器：`tools/vendor_closure_scan.py`（AST 静态 import 闭包 + 动态依赖检查 + hash 清单）。
复跑：

```bash
cd D:\ComfyExe\workbench
backend\.venv\Scripts\python.exe tools\vendor_closure_scan.py ^
  --snapshot "E:/comfycache/ComfyUI/ComfyUI" ^
  --service image ^
  --entrypoints "comfy/ldm/minimax/model.py,comfy/ldm/minimax/vae.py,comfy/ldm/minimax/controlnet.py" ^
  --out tools/vendor_closure
```

## 结论：vendor 源改用完整安装，不用 MOSS engine_snapshot

| 候选源 | 版本 | 闭包 | 断链 import | 判定 |
|---|---|---|---|---|
| `D:\ComfyExe\MOSS全能王_优化文生图\engine_snapshot`（实施文档 §5.4 原定源） | 0.43.2 | 259 文件 | **10 个真断链**：`comfy/text_encoders/` 整树缺失（`comfy/sd.py` 无条件 import 它）、`comfy/weight_adapter/*` 缺失、无 `comfy/__init__.py` | ❌ **单独不可运行** |
| `E:\comfycache\ComfyUI\ComfyUI`（本机完整安装） | **0.46.3** | **275 文件 / 112,739 行** | **0** | ✅ **vendor 源** |

- 实施文档 §17 的估算「327 文件 / ~17,000 行」中**行数严重低估**（真实 11 万+，因为
  `comfy/sd.py` → `supported_models.py` 把全模型家族都拉进闭包）。体积仍在可控范围，
  瘦身留到 P2 之后再做（先保证可运行，再用同 seed 对比输出裁剪）。
- **框架层零越界**（`execution.py` / `comfy_extras/` / `nodes` / `folder_paths.py` 均不在闭包内）。
- 4 个**命名空间包**（`comfy` / `comfy.ldm.modules` / `comfy.text_encoders` /
  `comfy.ldm.hunyuan3dv2_1`）没有 `__init__.py`，import 合法、无文件可复制——不是断链。
- 动态依赖发现 6 处，均良性（`comfy/ldm/util.py` 的 `get_obj_from_str` 惯用法 ×4、
  `comfy/ldm/trellis2/vae.py` 的 `globals()` 分派 ×2），P2 运行验证时盯一下即可。

## 版本差异警告（P2 的硬门槛）

两棵树的 `comfy/ldm/minimax/` **不同**：

| 文件 | snapshot 0.43.2 | 完整安装 0.46.3 |
|---|---|---|
| `model.py` | — | **约 287 行差异**（0.46.3 新增 `MiniMaxH3ImageModel` 纯图像路径） |
| `vae.py` | — | **约 291 行差异** |
| `audio_vae.py` / `controlnet.py` | 一致 | 一致 |

⇒ P2 vendor 0.46.3 之后，**第一件事是用同 seed 对比 MOSS 基线输出**（文档 §20.5 纪律）；
若行为不一致，回退方案是钉上游 v0.43.2 tag 并把 snapshot 的 `minimax/` 目录用 patches 方式嫁接。

## 上游锚定

- 完整安装**不是 git 仓库**，取不到 commit。锚定 = **版本 v0.46.3 + 逐文件 sha256**
  （`image-vendor-manifest.json` / `video-vendor-manifest.json` 的 `file_hash_manifest`，
  共 275 条）。P2 复制后用同一 manifest 校验，防止 vendor 被误改。
- 建议在 P2 开始时于上游仓库核对 v0.46.3 tag 对应的 commit 并回填 `source_revision`。

## 外部依赖（闭包的顶层 import，P2 独立环境要装的）

torch, torchvision, numpy, scipy, einops, safetensors, psutil, yaml, PIL, cv2,
transformers, tokenizers, sentencepiece, trimesh, tqdm, typing_extensions +
可选/加速类（缺失时可被 try-import 兜住，P2 运行验证确认）：
comfy_aimdo, comfy_kitchen（文档 §19.2 提到的 Block Sparse Attention 依赖）、
sageattention, flash_attn, triton, xformers, cublas_ops, torch_directml, torch_mlu, torch_npu。

## 阻塞与待决策

1. **GPL-3.0 合规路径（是否闭源分发）**——P2 vendor 复制的前置，需项目所有者拍板。
2. P4 切换需要确认后端停机窗口（实施文档禁止事项 12，后端 PID 25004 运行中）。
