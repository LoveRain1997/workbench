# 来源与整合范围

整理日期：2026-10-27。

- MOSS 公开格式依据：[OpenMOSS 用户指南](https://github.com/OpenMOSS/MOSS-Image/blob/main/USERGUIDE_ZH.md)。该页主要描述 Base 模型；不将其采样建议强制应用于用户的 SFT/LoRA 工作流。Layout 被官方标为实验性功能。
- `scripts/compile_prompt.py` 与其测试来自用户提供的本地 `moss-image-prompt-enhancer`，保留其严格草稿校验与转换逻辑；分享版没有修改其代码。
- 原 `moss-prompt-orchestrator` 的流程职责在此合并为一个入口，删除跨技能调用和机器路径。
- `moss-image-prompt-skill` 的说明注明 Moeblack / CC-BY-NC-ND-4.0。本包不包含其原文、示例图片、专用模板或改编节选。复杂任务参考是为本包独立编写的一般设计检查，不声称复现该作者的实验规则或证据等级。
- 不含原项目工作流、模型、用户生成图片或任何账户配置。

可移植指令已整理；脚本校验不等同于真实出图效果验证。此导出不安装或修改任何现有技能。
