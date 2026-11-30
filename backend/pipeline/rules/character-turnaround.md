# 角色标准三视图生成规范 Rev.1.0

## 1. 当前方案为什么不够标准

当前 `image.sheet` 把三种产物压在一张 16:9 画布里：

- 左侧 34%：半身肖像；
- 右上：正面 / 侧面 / 背面三个全身图；
- 右下：4–5 个细节特写。

这个设计有两个问题：

1. 真正的三视图只占画布右侧的上半区，三个全身人物被迫挤在剩余宽度里，细节和三视图争夺面积。
2. 提示词没有将三张图拆成独立生成任务，模型会自行理解“front view / side profile / back view”，可能画成三个近似正面、三个 3/4 视角、比例不同的人，或在某一视图中改变衣服和手持物。

此外，现有样例里存在直接冲突：

- 沈知微：要求 `arms at the sides`，同时 `holding a suitcase in one hand`。
- 陆行远：要求 `arms at the sides`，同时 `right hand in the coat pocket`。
- 老周：要求 `arms at the sides`，同时 `holding a long bamboo punting pole`。
- 胡二爷：要求 `arms at the sides`，同时 `carrying a shoulder pole with two wooden crates`。

这是同一段提示词里的相互矛盾指令，不能靠“再强调三视图”解决。

样例还出现角色色板冲突：老周的尾句重复“muted ink-blue and cold grey palette”；胡二爷既写“warm palette of russet, mustard and brass”，又追加“muted ink-blue and cold grey palette”。角色色彩设计与项目整体风格应拆开，不能互相覆盖。

## 2. 新产物：不要再把所有内容挤在一张图里

一个角色建议拆成四类资产：

```text
images/
  <slug>-portrait.png       # 单张面部肖像，锁脸
  <slug>-fullbody.png       # 单张全身正面/轻微自然透视，给视频参考
  <slug>-front.png          # 标准三视图的正面独立图
  <slug>-left-profile.png   # 标准三视图的左侧正交侧面独立图
  <slug>-back.png           # 标准三视图的背面独立图
  <slug>-turnaround.png     # 程序将上述三张图排成标准三视图
  <slug>-details.png        # 可选的服饰/发饰/标志物细节板
```

**三视图不是 portrait + 侧面 + 背面拼在一起的展示板。** 它必须是同一个角色的三张全身、同尺度、同一套服装、同一中性姿态的正交视图。

### 为什么要三张分别生成再合成

单次让图像模型在一张图里排三个视图，模型同时要处理人物身份、服装细节、视角、画布分区、文字标签、比例关系，最容易牺牲的恰好是三视图一致性。

新流程将任务分开：

1. 先生成正面全身图，作为角色的正面身份与服装基准。
2. 基于同一正面基准生成左侧严格侧面图，参考图只负责身份与服装。
3. 基于同一正面基准生成背面图，重点保持发型后部、服装后片、腰带、鞋履一致。
4. 由脚本把三个结果放进固定三栏画布，标题和分隔线由程序绘制，不让图像模型生成文字或自行排版。

这样“标准三视图”的格子布局由程序决定，模型只负责一张图一个视角。

如果当前图像服务不支持参考图编辑 / image-to-image，就不能宣称能锁定同一角色；需要先给图片服务补齐身份参考输入能力，或把三个视图拆成逐个确认的生成任务。

## 3. 三视图统一规格

### 3.1 画布与视角

- 输出板：16:9 横向画布，纯白底，三等分列。
- 每个原始视图：统一 2:3 竖向画布，纯白底，完整全身。
- 顺序固定：`FRONT` → `LEFT PROFILE` → `BACK`。
- 三个视图为**正交技术视图**，不使用电影镜头透视、广角、景深虚化或斜视构图。
- 三个视图同一人物、同一年龄、同一身高比例、同一套服装和同一套穿戴配件。
- 头顶与鞋底都必须完整可见；三张图落在同一水平地面基线上。
- 三张图人物高度一致，不允许因为侧面较窄就放大侧面人物。
- 画面不生成标题、编号、标注、边框、签名；标签与分隔线由合成脚本完成。

### 3.2 中性姿势

采用标准、可读的自然 A-pose：

- 双脚与肩同宽，脚掌自然向前；
- 膝盖自然伸直，不屈膝、不迈步、不扭胯；
- 躯干直立，肩线自然；
- 双臂略离开躯干，便于看清腰线、袖型和服装侧缝；
- 手掌自然放松，手指完整可见；
- 三个视图保持同一姿势，不做战斗姿态、走路姿态、摆拍姿态或动作演出。

**手持道具一律从三视图中移除。** 武器、法器、箱子、手杖、提包等独立进入道具设定图或细节图；三视图的目的是看清人体比例和服装结构，不是展示当前剧情动作。

角色固定佩戴的耳饰、发饰、腰饰、徽记、护甲、鞋履等必须保留，并在三个视图中保持一致。手持物不属于穿戴结构，不得出现在任一视图中。

### 3.3 三个视图的准确含义

- **FRONT**：身体正对镜头，左右肩、左右脚、左右服装结构自然对称呈现；脸正面，不偏头。
- **LEFT PROFILE**：人物身体严格朝画面左侧，显示真实左侧面轮廓；只呈现单侧眼鼻口轮廓，不得成为 3/4 视角。
- **BACK**：人物背对镜头，头部也正向前，不回头；清楚展示后发型、后衣片、后腰结构、披风/裙摆后部和鞋后跟。

禁止用 `three-quarter view` 替代侧面图。禁止把“侧视”理解为镜头从人物斜前方拍摄。

## 4. 每个视图的共用身份描述

每次生成时必须带同一份 `IDENTITY_AND_COSTUME_LOCK`：

```text
IDENTITY_AND_COSTUME_LOCK:
Use the supplied approved character reference as the sole identity and costume authority. Preserve the same recognizable human face structure, age, body build, hair silhouette, hair color, eye color, signature ornaments, canonical costume silhouette, garment layers, emblem placement, patterns, footwear and character-specific palette. Keep every garment construction detail consistent across all views. This is the same individual, not three similar-looking variants. The reference image controls identity and design only; the project-wide visual style lock controls the rendering medium.
```

对于原神官方角色参考图，追加：

```text
Translate the established character design into the project's unified live-action cinematic realism. Preserve recognizable character design cues, but do not copy the source image's anime line art, cel shading, illustrated facial proportions or 2D rendering technique.
```

## 5. 可直接调用的三条英文提示词模板

### 5.1 FRONT

```text
A full-body FRONT ORTHOGRAPHIC CHARACTER TURNAROUND VIEW of the exact same individual in the approved character reference. The character stands upright in a neutral relaxed A-pose, facing directly toward the camera. Both shoulders, both arms, both hands, both legs and both feet are fully visible. Feet are planted naturally at shoulder width on one level ground line. Arms are slightly separated from the torso so the waist, sleeves and garment silhouette remain readable. Head faces straight forward with a neutral resting expression.

Show the complete canonical costume exactly as specified: [COSTUME_DESCRIPTION]. Preserve [HAIR_AND_ACCESSORIES], [SIGNATURE_MARKS], [CHARACTER_PALETTE]. No handheld object, no weapon in the hands, no action pose.

Strict orthographic technical reference, camera axis perpendicular to the character's front plane, eye-level neutral technical capture, zero perspective convergence, no wide-angle distortion, no foreshortening, no cinematic tilt, no depth-of-field blur. Full figure from the top of the head to the soles of both shoes, with clear white margin around the silhouette. Plain pure white background. One person only. No text, no labels, no watermark.

[IDENTITY_AND_COSTUME_LOCK]
[PROJECT_WIDE_VISUAL_STYLE_LOCK]
```

### 5.2 LEFT PROFILE

```text
A full-body LEFT-SIDE PROFILE ORTHOGRAPHIC CHARACTER TURNAROUND VIEW of the exact same individual shown in the approved FRONT reference. The character stands in precisely the same neutral A-pose and the same foot placement. The entire body is rotated to a true left profile: the character faces toward the left edge of the image, with the nose, lips, chin, chest, hips, knees and toes aligned in a genuine side silhouette. Show one eye only. This is a strict 90-degree side profile, never a three-quarter view.

Preserve the exact same height, body proportions, head size, hair design, costume, garment layers, belt position, sleeve length, hem length, footwear and worn accessories from the FRONT reference. Show the true depth and side construction of the costume. No handheld object, no weapon in the hands, no action pose.

Strict orthographic technical reference, camera axis perpendicular to the character's left side plane, no perspective convergence, no wide-angle distortion, no foreshortening, no camera roll, no cinematic lens effects. Full figure from the top of the head to the soles of both shoes, with the same framing scale and ground-line height as the FRONT reference. Plain pure white background. One person only. No text, no labels, no watermark.

[IDENTITY_AND_COSTUME_LOCK]
[PROJECT_WIDE_VISUAL_STYLE_LOCK]
```

### 5.3 BACK

```text
A full-body BACK ORTHOGRAPHIC CHARACTER TURNAROUND VIEW of the exact same individual shown in the approved FRONT reference. The character stands in precisely the same neutral A-pose and the same foot placement, with the entire body facing directly away from the camera. The back of the head faces the camera; the character does not look over either shoulder and does not turn the face.

Preserve the exact same height, body proportions, hairstyle and hair accessories, costume layers, rear collar construction, back seams, belt, back ornaments, cape or skirt structure, footwear and all fixed worn accessories. Clearly show the rear construction of every garment. No handheld object, no weapon in the hands, no action pose.

Strict orthographic technical reference, camera axis perpendicular to the character's back plane, zero perspective convergence, no wide-angle distortion, no foreshortening, no cinematic tilt, no depth-of-field blur. Full figure from the top of the head to the soles of both shoes, with the same framing scale and ground-line height as the FRONT and LEFT PROFILE references. Plain pure white background. One person only. No text, no labels, no watermark.

[IDENTITY_AND_COSTUME_LOCK]
[PROJECT_WIDE_VISUAL_STYLE_LOCK]
```

## 6. 面部肖像与视频参考图

角色肖像不是三视图的一部分，单独生成：

- `portrait.png`：单人头肩肖像，正面或轻微 3/4，面部清晰；用作脸部身份参考。
- `fullbody.png`：单人完整全身正面/自然 3/4，姿势自然；用作视频的全身/服装参考。
- `turnaround.png`：正交三视图拼板，仅供导演、服装、美术检查；**不要作为视频模型的人物参考图**。
- `details.png`：细节板，仅作特定道具/装饰参考，不作为人物全貌参考。

这条是跨阶段硬规则：`novel-storyboard` 当前 `frame.md` 将 `<character>-sheet.png` 作为单张角色设定图挂到每个分镜；但 `seedance-prompt.md` 明确要求不要把多视图拼板当作视频人物参考，建议使用头像 + 全身单视角。两份规则冲突，必须以“视频参考只用单视角 portrait/fullbody”为准。

## 7. 角色卡数据结构迁移建议

旧结构：

```json
{
  "image": {
    "prompt": "...",
    "promptLocal": "...",
    "negativePrompt": "...",
    "tags": [],
    "sheet": "..."
  },
  "sheetImage": "images/character-sheet.png"
}
```

新结构建议：

```json
{
  "image": {
    "prompt": "单张面部肖像的主体语义描述，不包含项目风格文本",
    "promptLocal": "面部肖像提示词本地语言译文",
    "negativePrompt": "角色特有的结构缺陷约束，不包含项目级风格禁词",
    "tags": ["character", "canonical palette", "costume material"],
    "turnaroundPrompts": {
      "front": "...",
      "leftProfile": "...",
      "back": "..."
    },
    "detailPrompt": "可选的细节板语义提示词"
  },
  "imageAssets": {
    "portrait": "images/character-portrait.png",
    "fullBody": "images/character-fullbody.png",
    "front": "images/character-front.png",
    "leftProfile": "images/character-left-profile.png",
    "back": "images/character-back.png",
    "turnaround": "images/character-turnaround.png",
    "details": "images/character-details.png"
  }
}
```

`image.sheet` 可在一个过渡版本里保留用于旧报告兼容，但不得再被新分镜投产包当成角色参考图。迁移完成后才删除旧字段。

## 8. 三视图验收表

每个角色必须人工/视觉模型检查：

- [ ] 只有同一个角色，没有双胞胎或多余人物。
- [ ] 顺序严格为正面、左侧正侧面、背面。
- [ ] 侧面确实只呈现一只眼的侧轮廓，不是 3/4。
- [ ] 背面人物不回头，能看到后发型和后服装结构。
- [ ] 三张图全身完整，头顶和鞋底不裁切。
- [ ] 三张图人物高度和地面基线一致。
- [ ] 三张图脸型、身高、体型、发色、服装和配饰完全一致。
- [ ] 没有手持武器/行李/剧情道具；固定穿戴饰品保留。
- [ ] 纯白背景，没有场景、文字、标签、水印、画框。
- [ ] 风格是同一项目的真人影视写实风格，不出现动漫、赛璐璐、卡通或游戏立绘渲染。

结构化脚本只能检查提示词字段、文件和图像尺寸，不能独自证明侧面角度正确或脸部一致；这些必须经过图像视觉验收。
