<template>
  <div class="settings-page">
    <!-- 引导模式回访横幅：从制作引导第 2 步跳进来连接 AI 助手，配完一键回去 -->
    <el-alert v-if="backToGuide" type="primary" :closable="false" show-icon class="guide-back-banner">
      <template #title>
        正在「制作引导」——连接或启用一个 AI 助手后，点这里回去继续：
        <el-button size="small" type="primary" style="margin-left:8px" @click="goBackGuide">返回制作引导</el-button>
      </template>
    </el-alert>

    <!-- ============ 区块 1：LLM 服务商档案（全 API 接入） ============ -->
    <el-card shadow="never" class="sec-card">
      <template #header>
        <div class="sec-head">
          <span class="wb-heading">① LLM 服务商档案（API 接入）</span>
          <el-tag v-if="activeName" type="success" size="small">当前：{{ activeName }}</el-tag>
          <span class="foot-gap"></span>
          <el-button type="primary" @click="openAdd">新增档案</el-button>
        </div>
      </template>

      <el-alert v-if="legacyProviders.length" type="warning" :closable="false" show-icon class="legacy-alert">
        <template #title>检测到 {{ legacyProviders.length }} 个旧的「本地直调」档案</template>
        <div>进程内 llama_cpp 调用已移除。请点「编辑」把地址改成 llama-server / Ollama / LM Studio 的 API（如 http://127.0.0.1:8080/v1），模型名填服务侧模型 ID。未迁移前调用明确报 CONFIG，不会静默降级或跨模型 failover。</div>
      </el-alert>

      <el-table :data="providers" v-loading="loading">
        <el-table-column label="名称" min-width="160">
          <template #default="{ row }">
            <span>{{ row.name }}</span>
            <el-tooltip v-if="row.multimodal" content="支持图片 + 文字输入，可被资料库「视觉反推」选用" placement="top">
              <el-tag type="success" size="small" effect="plain" style="margin-left:6px">多模态</el-tag>
            </el-tooltip>
            <el-tooltip v-if="row.validation_hint" :content="row.validation_hint" placement="top">
              <el-tag type="warning" size="small" style="margin-left:6px">配置待修</el-tag>
            </el-tooltip>
          </template>
        </el-table-column>
        <el-table-column label="接入方式" width="120">
          <template #default="{ row }">
            <el-tag :type="row.deprecated ? 'danger' : row.format === 'anthropic' ? 'warning' : 'primary'" size="small">
              {{ formatLabel(row) }}
            </el-tag>
          </template>
        </el-table-column>
        <el-table-column prop="base_url" label="API 地址" min-width="220" show-overflow-tooltip />
        <el-table-column label="模型名" min-width="150">
          <template #default="{ row }">
            <el-select v-if="rowModels[row.id]?.length" v-model="row.model" size="small" filterable
              allow-create default-first-option @change="mid => onRowModelPick(row, mid)" style="width:100%">
              <el-option v-for="m in rowModels[row.id]" :key="m.id" :value="m.id"
                :label="m.id + (m.context_length ? ` · ${fmtCtx(m.context_length)}` : '')" />
            </el-select>
            <el-tag v-else-if="!row.model" type="danger" size="small">未填写（保存时必填）</el-tag>
            <span v-else>{{ row.model }}</span>
          </template>
        </el-table-column>
        <el-table-column label="密钥" width="110">
          <template #default="{ row }">
            <!-- P1-08（审查报告）：默认只显示配置状态，不展示任何掩码字符 -->
            <el-tag v-if="row.keyMask" type="success" effect="plain" size="small">已配置</el-tag>
            <el-tag v-else type="info" effect="plain" size="small">未配置</el-tag>
          </template>
        </el-table-column>
        <el-table-column label="连通" width="170">
          <template #default="{ row }">
            <template v-if="row.lastTest">
              <!-- P1-01（审查报告）：主表只留简明状态 + 延迟；错误全文悬浮/展开区可见，不再撑高行 -->
              <el-tooltip v-if="!row.lastTest.ok && row.lastTest.detail" placement="top" effect="dark">
                <template #content>
                  <span style="display:inline-block;max-width:420px;white-space:pre-wrap">{{ row.lastTest.detail }}</span>
                </template>
                <el-tag type="danger" size="small">失败</el-tag>
              </el-tooltip>
              <el-tag v-else :type="row.lastTest.ok ? 'success' : 'danger'" size="small">
                {{ row.lastTest.ok ? '通' : '失败' }}
              </el-tag>
              <span style="margin-left:6px;font-size:12px;color:#909399">{{ row.lastTest.latency_ms }}ms</span>
            </template>
            <el-button v-else size="small" :loading="testing === row.id" @click="test(row)">测试</el-button>
            <el-button v-if="row.lastTest" size="small" :loading="testing === row.id" @click="test(row)">重测</el-button>
          </template>
        </el-table-column>
        <el-table-column label="操作" width="230" fixed="right">
          <template #default="{ row }">
            <el-button size="small" @click="openEdit(row)">编辑</el-button>
            <el-button size="small" :type="row.id === activeId ? 'success' : 'default'"
              :disabled="row.id === activeId || row.valid === false"
              @click="activate(row)">{{ row.id === activeId ? '使用中' : '启用' }}</el-button>
            <el-button size="small" type="danger" plain @click="del(row)">删除</el-button>
          </template>
        </el-table-column>
      </el-table>

      <el-dialog v-model="dlg" :title="editingId ? '编辑 LLM 档案' : '新增 LLM 档案'" width="560px">
        <el-form ref="formRef" :model="form" :rules="formRules" label-width="100px">
          <el-form-item label="预设">
            <el-select v-model="form.preset" style="width:100%" @change="applyPreset">
              <el-option v-for="(p, k) in presets" :key="k" :value="k" :label="p.name" />
            </el-select>
          </el-form-item>
          <el-form-item label="名称" prop="name">
            <el-input v-model="form.name" placeholder="如 GLM Coding Plan" />
          </el-form-item>
          <el-form-item label="接入方式" prop="format">
            <el-select v-model="form.format" style="width:100%">
              <el-option value="openai_compatible" label="OpenAI 兼容 API（含本地服务）" />
              <el-option value="anthropic" label="Anthropic Messages API" />
            </el-select>
          </el-form-item>
          <el-form-item label="API 地址" prop="base_url">
            <el-input v-model="form.base_url" :disabled="presets[form.preset]?.endpoint === 'fixed'"
              placeholder="https://... 或 http://127.0.0.1:8080/v1" />
          </el-form-item>
          <el-form-item label="模型名称" prop="model">
            <el-select v-model="form.model" filterable allow-create default-first-option
              placeholder="输入关键字筛选，或直接手输服务侧模型 ID" style="width:100%"
              :loading="draftLoading" @change="onModelPick">
              <el-option v-for="m in draftModels" :key="m.id" :value="m.id"
                :label="m.id + (m.context_length ? `（${fmtCtx(m.context_length)}）` : '')" />
            </el-select>
            <span v-if="draftError" class="field-hint">{{ draftError }}——可直接手输模型 ID</span>
          </el-form-item>
          <el-form-item label="多模态">
            <el-switch v-model="form.multimodal" active-text="支持图片 + 文字输入（识图）" />
            <div class="field-block-hint">仅勾选真正能读图的模型；资料库「视觉反推」只会选用勾选过的档案，避免把图片发给纯文本模型。</div>
          </el-form-item>
          <el-form-item v-if="presets[form.preset]?.needs_key" label="API Key">
            <el-input v-model="form.api_key" type="password" show-password
              :placeholder="editingId ? '留空 = 保留原密钥' : '仅保存在本机 llm.yaml'" />
          </el-form-item>
          <el-form-item label="温度"><el-input-number v-model="form.temperature" :min="0" :max="1" :step="0.1" />
            <span class="field-hint">JSON 输出建议 ≤0.4</span></el-form-item>
          <el-form-item label="最大输出">
            <el-input-number v-model="form.max_tokens" :min="128" :step="512" :controls="false" style="width:150px" />
            <el-select :model-value="maxTokPreset(form.max_tokens)" size="small" style="width:120px;margin-left:8px"
                       placeholder="常用档" @change="v => form.max_tokens = v">
              <el-option v-for="o in MAX_TOK_PRESETS" :key="o.v" :label="o.t" :value="o.v" />
            </el-select>
            <span class="field-hint">思维模型推理与正文共享此预算，建议 ≥16k；4k 会被思考吃光</span>
          </el-form-item>
          <el-form-item label="上下文">
            <el-input-number v-model="form.context" :min="1024" :step="1024" :controls="false" style="width:150px" />
            <el-select :model-value="ctxPreset(form.context)" size="small" style="width:120px;margin-left:8px"
                       placeholder="常用档" @change="v => form.context = v">
              <el-option v-for="o in CTX_PRESETS" :key="o.v" :label="o.t" :value="o.v" />
            </el-select>
            <span class="field-hint">按服务方模型规格填（用于保存前预算校验）</span>
          </el-form-item>
          <el-alert v-if="presets[form.preset]?.hint" type="info" :closable="false" show-icon
            :title="presets[form.preset].hint" class="form-hint" />
        </el-form>
        <template #footer>
          <el-button :loading="validating" @click="checkDraft">校验并测试</el-button>
          <span class="foot-gap"></span>
          <el-button @click="dlg = false">取消</el-button>
          <el-button type="primary" :loading="saving" @click="saveNew">保存</el-button>
        </template>
      </el-dialog>
    </el-card>

    <!-- ============ 生成引擎模式（2026-11-30：内嵌双服务 / ComfyUI API 直连） ============ -->
    <el-card shadow="never" class="sec-card" style="margin-top:14px" v-loading="!engineCfg">
      <template #header>
        <span>生成引擎</span>
        <span class="dim" style="margin-left:8px;font-size:12px">默认内嵌双服务零配置；也可把编译好的工作流交给自己的 ComfyUI 跑</span>
      </template>
      <el-radio-group v-model="engineCfg.mode">
        <el-radio value="managed">内嵌双服务（默认 · 本地自动拉起）</el-radio>
        <el-radio value="comfyapi">ComfyUI API 模式（用我自己的 ComfyUI 执行）</el-radio>
      </el-radio-group>
      <div v-if="engineCfg.mode === 'comfyapi'" style="margin-top:12px">
        <el-input v-model="engineCfg.base_url" placeholder="http://127.0.0.1:8188" style="max-width:360px">
          <template #prepend>ComfyUI 地址</template>
        </el-input>
        <div style="margin-top:10px;display:flex;gap:8px;align-items:center">
          <el-button size="small" type="primary" plain @click="engineCheck">自检（节点/模型核对）</el-button>
          <el-button size="small" plain @click="dlWorkflow('image')">导出生图工作流</el-button>
          <el-button size="small" plain @click="dlWorkflow('video')">导出视频工作流</el-button>
        </div>
        <div v-if="checkResult" style="margin-top:10px;font-size:12px">
          <el-alert v-if="checkResult.ok" type="success" :closable="false">
            <template #title>自检通过——ComfyUI {{ checkResult.comfy_version }} 已具备两类工作流的全部节点</template>
          </el-alert>
          <el-alert v-else type="warning" :closable="false">
            <template #title>自检发现问题</template>
            <div v-if="checkResult.image && !checkResult.image.ok" style="margin:4px 0">
              生图缺节点：{{ (checkResult.image.missing_classes || []).join(', ') || '—' }}
              <span v-if="(checkResult.image.model_notes || []).length">；{{ checkResult.image.model_notes.join('；') }}</span>
            </div>
            <div v-if="checkResult.video && !checkResult.video.ok" style="margin:4px 0">
              视频缺节点：{{ (checkResult.video.missing_classes || []).join(', ') || '—' }}
              <span v-if="(checkResult.video.model_notes || []).length">；{{ checkResult.video.model_notes.join('；') }}</span>
            </div>
            <div class="dim" style="margin-top:4px">生图节点 ComfyUI 0.46+ 内置即有；视频的 VHS_VideoCombine 需装 VideoHelperSuite 插件；模型放目标 ComfyUI 的 models 对应目录</div>
          </el-alert>
        </div>
        <div class="dim" style="margin-top:10px;font-size:12px">
          工作流文件也可手动导入：下载后拖进 ComfyUI 即可查看/微调/手动运行；API 模式下项目会把每次生成自动提交到该 ComfyUI 并取回结果（重启出图/视频服务后生效）。
        </div>
        <el-alert type="info" :closable="false" style="margin-top:10px">
          <template #title>ComfyUI API 模式下，模型放在目标 ComfyUI 的 models 目录里管理——本页的「模型设置」不参与生成，无需配置</template>
        </el-alert>
      </div>
    </el-card>


    <!-- ============ 区块 2：模型设置（项目内 models/ + 工作流模型/LoRA） ============ -->
    <el-card shadow="never" class="sec-card" v-loading="!modelCfg" v-if="!engineCfg || engineCfg.mode === 'managed'">
      <template #header>
        <div class="sec-head">
          <span class="wb-heading">③ 模型设置（出图 / 视频 · 仅内嵌模式需要）</span>
          <el-tag v-if="modelCfg?.check?.ok" type="success" size="small">模型齐全</el-tag>
          <el-tag v-else-if="modelCfg" type="warning" size="small">缺 {{ modelCfg.check.missing.length }} 个模型</el-tag>
          <span class="foot-gap"></span>
          <el-button size="small" plain :loading="modelBusy" @click="initModelDirs">创建模型目录</el-button>
          <el-button size="small" type="primary" :loading="modelSaving" @click="saveModels">保存设置</el-button>
        </div>
      </template>

      <div class="dim model-note">
        模型放在项目自己的 <code>models/</code> 目录里，目录结构和 ComfyUI 一样（跟着安装包走，拷走就能用）。
        改完模型后点「保存设置」，再重启下面的两个服务才会生效。
      </div>

      <!-- 根目录与迁移 -->
      <div class="model-row">
        <span class="model-k">模型根目录</span>
        <el-input v-model="modelForm.model_assets_root" size="small" style="max-width:420px"
                  placeholder="models（相对项目目录）" />
        <el-button size="small" plain @click="chooseDir('model_assets_root')">选择</el-button>
      </div>
      <div class="model-row">
        <span class="model-k">参考图目录</span>
        <el-input v-model="modelForm.input_root" size="small" style="max-width:420px"
                  placeholder="input（相对项目目录）" />
        <el-button size="small" plain @click="chooseDir('input_root')">选择</el-button>
      </div>
      <div class="model-row">
        <span class="model-k">额外模型目录</span>
        <div style="flex:1">
          <div v-for="(x, i) in modelForm.extra_roots" :key="i" style="display:flex;gap:6px;margin-bottom:6px">
            <el-input v-model="modelForm.extra_roots[i]" size="small" placeholder="绝对路径（如旧 ComfyUI 的 models 目录）——与主仓合并检索" />
            <el-button size="small" plain type="danger" @click="modelForm.extra_roots.splice(i, 1)">移除</el-button>
          </div>
          <el-button size="small" text type="primary" @click="modelForm.extra_roots.push('')">+ 添加额外模型目录</el-button>
        </div>
      </div>
      <div class="dim" style="font-size:12px;margin:4px 0 0 96px">
        模型全集 = 主仓 + 额外目录合并显示（同名文件主仓优先）——等价 ComfyUI 的 extra_model_paths 多仓
      </div>
      <el-alert v-if="modelCfg && !modelCfg.check.ok" type="warning" :closable="false" show-icon class="model-missing">
        <template #title>以下模型文件在模型根目录里没找到，生成时会失败：</template>
        <div v-for="m in modelCfg.check.missing" :key="m" class="dim-note">{{ m }}</div>
      </el-alert>

      <!-- 出图模型 -->
      <div class="model-group">
        <div class="model-group-t">出图模型</div>
        <div class="model-row">
          <span class="model-k">工作流</span>
          <span class="dim-note">{{ modelForm.image.plan }}（当前生效）</span>
          <el-button size="small" text type="primary" @click="resetPlan('image')">恢复默认</el-button>
        </div>
        <div v-for="f in imageFields" :key="f.key" class="model-row">
          <span class="model-k">{{ f.label }}</span>
          <el-select v-model="modelForm.image[f.key]" size="small" filterable allow-create
                     default-first-option style="width:420px" placeholder="选择或输入模型文件名">
            <el-option v-for="file in allModelFiles" :key="file.key" :label="file.label" :value="file.name" />
          </el-select>
        </div>
        <div class="model-row">
          <span class="model-k">LoRA 强度</span>
          <el-input-number v-model="modelForm.image.lora_strength" :min="0" :max="2" :step="0.05" :precision="2" size="small" />
        </div>
      </div>

      <!-- 视频模型 -->
      <div class="model-group">
        <div class="model-group-t">视频模型</div>
        <div class="model-row">
          <span class="model-k">工作流</span>
          <span class="dim-note">{{ modelForm.video.plan }}（当前生效）</span>
          <el-button size="small" text type="primary" @click="resetPlan('video')">恢复默认</el-button>
        </div>
        <div v-for="f in videoFields" :key="f.key" class="model-row">
          <span class="model-k">{{ f.label }}</span>
          <el-select v-model="modelForm.video[f.key]" size="small" filterable allow-create
                     default-first-option style="width:420px" placeholder="选择或输入模型文件名">
            <el-option v-for="file in allModelFiles" :key="file.key" :label="file.label" :value="file.name" />
          </el-select>
        </div>
        <div v-for="(lora, i) in modelForm.video.loras" :key="'l'+i" class="model-row">
          <span class="model-k">LoRA {{ i + 1 }}</span>
          <el-select v-model="lora.name" size="small" filterable allow-create default-first-option
                     style="width:420px" placeholder="选择或输入 LoRA 文件名">
            <el-option v-for="file in loraFiles" :key="file.key" :label="file.label" :value="file.name" />
          </el-select>
          <el-input-number v-model="lora.strength" :min="0" :max="2" :step="0.05" :precision="2" size="small" />
        </div>
      </div>

      <div class="model-svc">
        <span class="dim-note">配置改动需重启服务生效：</span>
        <el-button size="small" plain @click="restartMedia('image')">重启出图服务</el-button>
        <el-button size="small" plain @click="restartMedia('video')">重启视频服务</el-button>
      </div>
    </el-card>

    <!-- ============ Windows 标准通知（2026-11-29：双通道——页面在线走前端，关闭走后端 WinRT） ============ -->
    <el-card shadow="never" class="sec-card" style="margin-top:14px">
      <template #header>
        <span>Windows 通知</span>
        <span class="dim" style="margin-left:8px;font-size:12px">标准通知中心 Toast · 浏览器与桌面 exe 都支持 · 页面关闭时由后端补发</span>
      </template>
      <div class="notify-row">
        <el-switch v-model="notifyCfg.enabled" @change="saveNotify" />
        <span>启用任务通知</span>
      </div>
      <div class="notify-row">
        <el-switch v-model="notifyCfg.on_job_done" :disabled="!notifyCfg.enabled" @change="saveNotify" />
        <span>长任务完成（&gt;1 分钟；秒级调用不提醒）</span>
      </div>
      <div class="notify-row">
        <el-switch v-model="notifyCfg.on_job_error" :disabled="!notifyCfg.enabled" @change="saveNotify" />
        <span>失败 / 停止（必发）</span>
      </div>
      <div class="notify-row" v-if="notifyPerm">
        <el-button size="small" plain type="primary" @click="askNotifyPerm">允许本页面显示系统通知</el-button>
        <span class="dim" style="font-size:12px">浏览器需授权一次；桌面 exe 原生支持无需授权</span>
      </div>
      <div class="dim" style="margin-top:10px;font-size:12px">
        点击通知跳转调度中心对应项目 · 同一条事件只弹一次（页面在线走前端、关闭走后端，自动去重）
      </div>
    </el-card>

    <!-- ============ 服务模式（2026-11-30：勾选后浏览器/局域网可访问 9100） ============ -->
    <el-card shadow="never" class="sec-card" style="margin-top:14px" v-loading="!serverMode">
      <template #header>
        <span>服务模式</span>
        <span class="dim" style="margin-left:8px;font-size:12px">浏览器直接访问 http://127.0.0.1:9100 · 勾选后局域网设备也能打开</span>
      </template>
      <div class="notify-row">
        <el-switch v-model="serverMode.lan_mode" @change="saveServerMode" />
        <span>本地服务模式（局域网 / 其他设备可访问）</span>
      </div>
      <div class="dim" style="margin-top:10px;font-size:12px" v-if="serverMode.lan_mode && (serverMode.lan_addresses || []).length">
        局域网访问地址（重启后端后生效）：
        <el-tag v-for="a in serverMode.lan_addresses" :key="a" size="small" style="margin-left:6px">{{ a }}</el-tag>
      </div>
      <div class="dim" style="margin-top:10px;font-size:12px" v-else-if="serverMode.lan_mode">
        已开启——重启后端后，本机浏览器与局域网设备都能访问 http://&lt;本机IP&gt;:9100
      </div>
      <div class="dim" style="margin-top:10px;font-size:12px" v-else>
        仅本机 127.0.0.1 可访问 · 修改后需重启后端生效
      </div>
      <div class="dim" style="margin-top:6px;font-size:12px" v-if="serverMode.env_override">
        ⚠ 检测到环境变量 WB_HOST={{ serverMode.host }}——环境变量优先于本开关
      </div>
    </el-card>
  </div>
</template>

<script setup>
/* 设置页：LLM 档案（全 API 接入）。模型档案总表/角色绑定已移除（#11：media 绑定为死配置；LLM 用活跃档案）。
 * P4：生图/视频执行唯一路线 = h3 双服务（media-services.yaml）；
 * 旧 ComfyUI 引擎区块与进程内直调档案已随旧执行路线删除。
 * Model Hub API（§10.2）：providers 统一视图（llm.yaml + media 双服务内建档案）、
 * capabilities（声明∩约束∩探测）、health-check、bindings 三级优先。 */
import { ref, reactive, computed, onMounted, watch, nextTick } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ElMessage, ElMessageBox } from 'element-plus'
import { RefreshLeft } from '@element-plus/icons-vue'
import { api, req, notifyError } from '../api'
import { projectStore as store } from '../store/project'

/* ---- 引导模式回访：?back=guide 时显示返回横幅；启用档案成功自动回引导 ---- */
const route = useRoute()
const router = useRouter()
const backToGuide = computed(() => route.query.back === 'guide')
function goBackGuide() {
  router.push(`/guide/${encodeURIComponent(store.pid || '')}`)
}

/* ================= 区块 1：LLM 档案（全 API 接入，支持完整编辑） ================= */
const providers = ref([])
const presets = ref({})
const activeId = ref('')
const loading = ref(false)
const testing = ref('')
const validating = ref(false)
const saving = ref(false)
const rowModels = reactive({})
const draftModels = ref([])        // 弹窗内拉回的模型清单 [{id, context_length}]
const draftLoading = ref(false)
const draftError = ref('')         // 拉取失败的一行说明（成功不占文案）
const dlg = ref(false)
const formRef = ref(null)
const editingId = ref('')
const form = reactive({
  preset: 'glm_zhipu', name: '', format: 'openai_compatible', base_url: '', model: '',
  api_key: '', temperature: 0.2, max_tokens: 16384, context: 8192, multimodal: false,
})

/* token 常用档（下拉快捷填入，手输不受限） */
const MAX_TOK_PRESETS = [
  { t: '4k', v: 4096 }, { t: '8k', v: 8192 }, { t: '16k', v: 16384 },
  { t: '32k', v: 32768 }, { t: '64k', v: 65536 }, { t: '128k', v: 131072 },
]
const CTX_PRESETS = [
  { t: '8k', v: 8192 }, { t: '16k', v: 16384 }, { t: '32k', v: 32768 },
  { t: '64k', v: 65536 }, { t: '128k', v: 131072 }, { t: '200k', v: 204800 },
  { t: '256k', v: 262144 }, { t: '400k', v: 409600 }, { t: '1M', v: 1048576 },
  { t: '2M', v: 2097152 },
]
/* 当前值恰好等于某档时下拉显示该档（否则显示 placeholder，不误导） */
const maxTokPreset = v => (MAX_TOK_PRESETS.find(o => o.v === v) || {}).v
const ctxPreset = v => (CTX_PRESETS.find(o => o.v === v) || {}).v
const formRules = {
  name: [{ required: true, message: '请填写档案名称', trigger: 'blur' }],
  format: [{ required: true, message: '请选择接入方式', trigger: 'change' }],
  base_url: [
    { required: true, message: '请填写 API 地址', trigger: 'blur' },
    { pattern: /^https?:\/\//, message: '地址需以 http:// 或 https:// 开头', trigger: 'blur' },
  ],
  model: [{ required: true, message: '请从下拉选择或手输模型 ID', trigger: 'change' }],
}

const activeName = computed(() => providers.value.find(p => p.id === activeId.value)?.name)
const legacyProviders = computed(() =>
  providers.value.filter(p => p.deprecated || p.format === 'llama_cpp'))
const formatLabel = (row) => row.deprecated ? '本地直调·已退役'
  : row.format === 'anthropic' ? 'Anthropic' : 'OpenAI 兼容'

async function load() {
  loading.value = true
  try {
    const [pv, ps] = await Promise.all([api.providers(), api.presets()])
    providers.value = pv.providers
    activeId.value = pv.active_id
    presets.value = ps.presets
    providers.value.forEach(fetchModels)
  } finally { loading.value = false }
}

async function test(row) {
  testing.value = row.id
  try {
    const r = await api.testProvider(row.id)
    Object.assign(row, { lastTest: r })
    r.ok ? ElMessage.success(`连通 ${r.latency_ms}ms`) : ElMessage.error(r.detail || '失败')
  } catch (e) { notifyError(e, '连接测试失败') } finally { testing.value = '' }
}

async function fetchModels(row) {
  try {
    rowModels[row.id] = (await api.models(row.id)).models.filter(m => m && m.id)
  } catch { /* 拉不到就保持手填 */ }
}

/* 行内选中模型：服务方报告了 context_length 就直接写进该档案的上下文再保存 */
function onRowModelPick(row, mid) {
  const m = (rowModels[row.id] || []).find(x => x.id === mid)
  if (m && m.context_length) row.context = m.context_length
  save(row)
}

async function save(row) {
  try {
    await api.saveProvider({
      id: row.id, preset: row.preset || 'custom_openai', name: row.name, format: row.format,
      base_url: row.base_url, model: row.model, api_key: row.api_key || '',
      temperature: row.temperature, max_tokens: row.max_tokens, context: row.context,
      multimodal: !!row.multimodal,
    })
    ElMessage.success('已保存')
    await load()
  } catch (e) { notifyError(e, '保存档案失败') }
}

async function activate(row) {
  const data = await api.activateProvider(row.id)
  activeId.value = data.active_id
  ElMessage.success(`已启用 ${row.name}`)
  // 引导模式回访（2026-11-30）：启用成功即视为「AI 助手已连接」，自动回引导页继续
  if (backToGuide.value) {
    setTimeout(goBackGuide, 600)
  }
}

async function del(row) {
  await ElMessageBox.confirm(`删除档案「${row.name}」？`, '确认', { type: 'warning' })
  const data = await api.deleteProvider(row.id)
  activeId.value = data.active_id
  ElMessage.success('已删除')
  await load()
}

function _resetForm() {
  Object.assign(form, {
    preset: 'glm_zhipu', name: '', format: 'openai_compatible', base_url: '',
    model: '', api_key: '', temperature: 0.2, max_tokens: 16384, context: 8192,
    multimodal: false,
  })
  delete form.id   // 编辑过的 id 不能残留到「新增」——否则 PUT 会覆盖旧档案而不是新建
  editingId.value = ''
  formRef.value?.clearValidate?.()
}

function openAdd() {
  _resetForm()
  draftModels.value = []
  draftError.value = ''
  applyPreset()
  dlg.value = true
}

function openEdit(row) {
  Object.assign(form, {
    id: row.id, preset: row.preset || 'custom_openai', name: row.name,
    format: row.deprecated ? 'openai_compatible' : (row.format || 'openai_compatible'),
    base_url: row.base_url, model: row.model, api_key: '',     // 掩码视图不回传真 key
    temperature: row.temperature ?? 0.2, max_tokens: row.max_tokens ?? 4096,
    context: row.context ?? 8192, multimodal: !!row.multimodal,
  })
  editingId.value = row.id
  draftModels.value = []
  draftError.value = ''
  formRef.value?.clearValidate?.()
  dlg.value = true   // 模型列表由弹窗打开后的自动拉取统一带出（编辑模式后端用原 key 兜底）
}

function applyPreset() {
  const p = presets.value[form.preset]
  if (!p) return
  form.name = p.name
  form.format = p.format || 'openai_compatible'
  form.base_url = p.base_url || ''
  form.model = p.model || ''                  // 空则必填；非空也需用户确认后保存
  if (p.context) form.context = p.context     // 在线预设默认 1M（正本小说全本塞入）
}

async function _validateDraft() {
  try {
    await formRef.value?.validate()
    return true
  } catch { return false }
}

/* 弹窗内自动拉模型列表：地址/Key 填好即拉（防抖 600ms，防竞态），无需先点校验。
   编辑模式 key 为掩码空值时后端用原 key 兜底；拉不到静默降级为手输。 */
let _draftSeq = 0
let _draftTimer = null
watch(() => [dlg.value, form.preset, form.format, form.base_url, form.api_key], ([open]) => {
  if (!open) return
  clearTimeout(_draftTimer)
  _draftTimer = setTimeout(fetchDraftModels, 600)
})

async function fetchDraftModels() {
  if (!dlg.value || !form.base_url) return
  const needsKey = presets.value?.[form.preset]?.needs_key
  if (needsKey && !form.api_key && !editingId.value) return   // 新增模式 Key 未填先不拉
  const seq = ++_draftSeq
  draftLoading.value = true
  try {
    const payload = { ...form }
    if (editingId.value) payload.id = editingId.value
    const r = await api.draftModels(payload)
    if (seq !== _draftSeq) return                             // 过期响应丢弃
    draftModels.value = (r.models || []).filter(m => m && m.id)
    draftError.value = r.error || ''
  } catch { if (seq === _draftSeq) draftError.value = '' }
  finally { if (seq === _draftSeq) draftLoading.value = false }
}

async function checkDraft() {
  // 连通性校验不卡模型字段——模型可以之后再从下拉选（保存时才强校验）
  try { await formRef.value?.validateField(['name', 'format', 'base_url']) } catch { return }
  validating.value = true
  try {
    const payload = { ...form }
    if (editingId.value) payload.id = editingId.value
    const r = await api.validateProvider(payload, true)
    if (r.ok) {
      if ((r.models || []).length) draftModels.value = r.models.filter(m => m && m.id)
      ElMessage.success('校验通过')
    } else {
      ElMessage.error(`${r.code || '校验失败'}：${r.hint}`)
    }
  } catch (e) { notifyError(e, '校验失败') } finally { validating.value = false }
}

/* 弹窗内选中模型：服务方报告了 context_length 就静默填入「上下文」 */
function onModelPick(mid) {
  const m = draftModels.value.find(x => x.id === mid)
  if (m && m.context_length) form.context = m.context_length
}

/* 上下文长度展示：1024 的倍数缩写（131072 → 128k，1048576 → 1M） */
function fmtCtx(v) {
  if (!v) return ''
  if (v >= 1048576) return `${Math.round(v / 1048576 * 10) / 10}M`
  return `${Math.round(v / 1024)}k`
}

async function saveNew() {
  if (!await _validateDraft()) return
  saving.value = true
  try {
    const payload = { ...form }
    if (editingId.value) payload.id = editingId.value
    await api.saveProvider(payload)
    dlg.value = false
    ElMessage.success(editingId.value ? '档案已更新' : '已保存')
    await load()
    const saved = editingId.value
      ? providers.value.find(p => p.id === editingId.value)
      : providers.value.find(p => p.name === form.name)
    if (saved) await fetchModels(saved)
    // 引导模式回访（2026-11-30）：保存成功且是引导跳来的 → 自动启用并返回引导页
    if (backToGuide.value && saved && saved.id !== activeId.value) {
      try {
        const data = await api.activateProvider(saved.id)
        activeId.value = data.active_id
        ElMessage.success(`已启用 ${saved.name}`)
      } catch { /* 启用失败不阻断返回 */ }
    }
    if (backToGuide.value) {
      setTimeout(goBackGuide, 600)
    }
  } catch (e) { notifyError(e, '保存档案失败') } finally { saving.value = false }
}

/* ---- 模型设置（2026-11-30）：项目内 models/ + 工作流模型 / LoRA ---- */
const modelCfg = ref(null)
const modelForm = reactive({
  model_assets_root: 'models', input_root: 'input', extra_roots: [],
  image: { plan: 'graph_plan.json', diffusion: '', text_encoder: '', vae: '', lora: '', lora_strength: 1 },
  video: { plan: 'graph_plan.json', diffusion: '', text_encoder: '', vae: '', audio_vae: '',
           loras: [{ name: '', strength: 0.3 }, { name: '', strength: 0.75 }, { name: '', strength: 0.55 }] },
})
const modelBusy = ref(false)
const modelSaving = ref(false)
const linkSource = ref('')
const imageFields = [
  { key: 'diffusion', label: '扩散模型' }, { key: 'text_encoder', label: '文本编码器' },
  { key: 'vae', label: '图像 VAE' }, { key: 'lora', label: '画风 LoRA' },
]
const videoFields = [
  { key: 'diffusion', label: '扩散模型' }, { key: 'text_encoder', label: '文本编码器' },
  { key: 'vae', label: '视频 VAE' }, { key: 'audio_vae', label: '音频 VAE' },
]
const allModelFiles = computed(() => Object.entries(modelCfg.value?.files || {})
  .flatMap(([folder, names]) => (names || []).map(name => ({ key: `${folder}/${name}`, label: `${folder}/${name}`, name }))))
const loraFiles = computed(() => {
  const l = modelCfg.value?.files?.loras || []
  return l.map(name => ({ key: 'loras/' + name, label: 'loras/' + name, name }))
})
async function loadModels() {
  try {
    const r = await api.modelSettings()
    modelCfg.value = r
    // 后端只回传当前生效的一套（当前工作流），不再需要 per_plan 联动
    Object.assign(modelForm, {
      model_assets_root: r.model_assets_root, input_root: r.input_root,
      extra_roots: [...(r.extra_roots || [])],
      image: { ...r.image },
      video: { ...r.video, loras: (r.video.loras || []).map(x => ({ ...x })) },
    })
  } catch (e) { notifyError(e, '模型设置加载失败') }
}
async function saveModels() {
  modelSaving.value = true
  try {
    await api.saveModelSettings(JSON.parse(JSON.stringify(modelForm)))
    ElMessage.success('模型设置已保存——重启出图 / 视频服务后生效')
    await loadModels()
  } catch (e) { notifyError(e, '模型设置保存失败') }
  finally { modelSaving.value = false }
}
async function initModelDirs() {
  modelBusy.value = true
  try {
    const r = await api.initModelDirs({ root: modelForm.model_assets_root })
    ElMessage.success(r.created?.length ? `已创建 ${r.created.length} 个模型目录` : '模型目录已齐全')
    await loadModels()
  } catch (e) { notifyError(e, '创建模型目录失败') }
  finally { modelBusy.value = false }
}
async function linkModels() {
  modelBusy.value = true
  try {
    const r = await api.linkModelSource(linkSource.value)
    ElMessage.success(`已链接 ${r.linked?.length || 0} 个目录到项目模型根`)
    await loadModels()
  } catch (e) { notifyError(e, '链接外部模型仓失败') }
  finally { modelBusy.value = false }
}
async function restartMedia(kind) {
  try {
    await api.mediaServiceRestart(kind)
    ElMessage.success(`${kind === 'image' ? '出图' : '视频'}服务已重启`)
  } catch (e) { notifyError(e, '服务重启失败') }
}
/* 原生文件夹选择（桌面壳注入；浏览器里降级为提示手填） */
async function chooseDir(field) {
  const desktop = window.__WORKBENCH_DESKTOP__
  if (!desktop || !desktop.chooseDir) {
    ElMessage.info('浏览器里请直接输入路径；用桌面程序打开可点此选择文件夹')
    return
  }
  try {
    const dir = await desktop.chooseDir()
    if (dir) {
      // 项目内的绝对路径转成相对，跟着包走；项目外的保留绝对路径
      const root = modelCfg.value?.root_abs || ''
      modelForm[field] = (root && dir.toLowerCase().startsWith(root.toLowerCase().replace(/[\\/]+$/, '') + '\\'))
        ? ('models' + dir.slice(root.length).replace(/\\/g, '/')) : dir
    }
  } catch (e) { notifyError(e, '选择文件夹失败') }
}
/* 恢复当前工作流出厂默认模型配置 */
async function resetPlan(kind) {
  const plan = modelForm[kind].plan
  try {
    await api.resetModelPlan(kind, plan)
    ElMessage.success('已恢复该工作流的默认模型配置（重启服务后生效）')
    await loadModels()
  } catch (e) { notifyError(e, '恢复默认失败') }
}

/* ---- Windows 通知设置（2026-11-29）：双通道开关 + 浏览器授权 ---- */
const notifyCfg = reactive({ enabled: true, on_job_done: true, on_job_error: true, on_engine_event: false })
const notifyPerm = ref(typeof Notification !== 'undefined' && Notification.permission === 'default')

async function loadNotify() {
  try {
    Object.assign(notifyCfg, await api.notifySettings())
  } catch { /* 后端未起：保持默认 */ }
}

async function saveNotify() {
  try {
    Object.assign(notifyCfg, await api.saveNotifySettings({
      enabled: notifyCfg.enabled, on_job_done: notifyCfg.on_job_done,
      on_job_error: notifyCfg.on_job_error, on_engine_event: notifyCfg.on_engine_event,
    }))
    ElMessage.success('通知设置已保存')
  } catch (e) { notifyError(e, '保存通知设置失败') }
}

async function askNotifyPerm() {
  if (typeof Notification === 'undefined') { ElMessage.warning('当前环境不支持系统通知'); return }
  const r = await Notification.requestPermission()
  if (r === 'granted') {
    notifyPerm.value = false
    new Notification('✓ 通知已启用 · WorkBuddy 工作台', { body: '任务完成/失败会在这里提醒（点击可跳调度中心）' })
  } else {
    ElMessage.warning('通知权限被拒绝——可在浏览器地址栏权限设置里重新开启')
  }
}

onMounted(async () => {
  await Promise.all([load(), loadNotify(), loadModels(), loadServerMode(), loadEngineMode()])
})

/* ---- 服务模式（2026-11-30）：勾选后局域网/浏览器可访问 9100，重启后端生效 ---- */
const serverMode = reactive({ lan_mode: false, lan_addresses: [], host: '', env_override: false })

async function loadServerMode() {
  try { Object.assign(serverMode, await api.serverMode()) } catch { /* 后端未起：保持默认 */ }
}

async function saveServerMode() {
  try {
    Object.assign(serverMode, await api.saveServerMode({ lan_mode: serverMode.lan_mode }))
    ElMessage.success('服务模式已保存——重启后端后生效')
  } catch (e) { notifyError(e, '保存服务模式失败') }
}

/* ---- 生成引擎模式（2026-11-30）：内嵌双服务 / ComfyUI API 直连 ---- */
const engineCfg = ref(null)
const checkResult = ref(null)

async function loadEngineMode() {
  try { engineCfg.value = await api.engineMode() } catch { engineCfg.value = { mode: 'managed', base_url: '' } }
}

async function engineCheck() {
  checkResult.value = null
  try {
    checkResult.value = await api.engineSelfCheck({ base_url: engineCfg.value.base_url })
  } catch (e) { notifyError(e, '自检失败（检查地址是否可达）') }
}

async function dlWorkflow(kind) {
  try {
    const exp = await api.engineWorkflow(kind)
    const blob = new Blob([JSON.stringify(exp.nodes, null, 2)], { type: 'application/json' })
    const a = document.createElement('a')
    a.href = URL.createObjectURL(blob)
    a.download = `workbench-${kind}-workflow.api.json`
    a.click()
    URL.revokeObjectURL(a.href)
    ElMessage.success(`${kind === 'image' ? '生图' : '视频'}工作流已下载——拖进 ComfyUI 即可加载运行`)
  } catch (e) { notifyError(e, '导出工作流失败') }
}
</script>

<style scoped>
.settings-page { max-width: 1400px; display: flex; flex-direction: column; gap: 16px; }
.guide-back-banner :deep(.el-alert__title) { display: flex; align-items: center; }
.notify-row { display: flex; align-items: center; gap: 10px; margin-bottom: 10px; font-size: 13px; }
/* 模型设置区块 */
.model-note { line-height: 1.7; margin-bottom: 12px; }
.model-note code { color: var(--el-color-primary); }
.model-row { display: flex; align-items: center; gap: 10px; flex-wrap: wrap; margin-bottom: 9px; }
.model-k { flex: 0 0 88px; font-size: 12.5px; color: var(--el-text-color-secondary); }
.model-state { font-size: 12px; }
.model-state.ok { color: var(--el-color-success); }
.model-state.miss { color: var(--el-color-danger); }
.model-migrate { display: flex; align-items: center; gap: 10px; flex-wrap: wrap; margin: 8px 0 12px;
                 padding: 10px 12px; border-radius: 8px; background: var(--el-fill-color-light); }
.model-missing { margin-bottom: 14px; }
.model-missing :deep(.el-alert__description) { font-size: 12px; line-height: 1.6; }
.model-group { border-top: 1px dashed var(--el-border-color-lighter); padding-top: 12px; margin-top: 12px; }
.model-group-t { font-size: 13px; font-weight: 600; margin-bottom: 10px; }
.model-svc { display: flex; align-items: center; gap: 10px; flex-wrap: wrap;
             border-top: 1px dashed var(--el-border-color-lighter); padding-top: 12px; margin-top: 12px; }
.sec-head { display: flex; align-items: center; gap: 10px; flex-wrap: wrap; }
.foot-gap { flex: 1; }
.legacy-alert { margin-bottom: 12px; }
.legacy-alert :deep(.el-alert__description) { font-size: 12px; line-height: 1.6; }
.field-hint { margin-left: 8px; font-size: 12px; color: var(--el-text-color-placeholder); line-height: 1.5; }
.field-block-hint { width: 100%; margin-top: 4px; font-size: 12px; line-height: 1.5; color: var(--el-text-color-placeholder); }
.form-hint { margin-top: 2px; }
.form-hint :deep(.el-alert__title) { font-size: 12px; line-height: 1.6; font-weight: 400; }
.dim-note { font-size: 11.5px; color: var(--el-text-color-placeholder); font-weight: 400; }
.hub-note { margin-bottom: 10px; }
.hub-note :deep(.el-alert__title) { font-size: 12px; line-height: 1.6; font-weight: 400; }
.cap-wrap { padding: 6px 12px 10px 46px; }
.cap-chips { display: flex; gap: 6px; flex-wrap: wrap; margin-bottom: 8px; }
.cap-runtime { display: flex; gap: 10px; flex-wrap: wrap; font-size: 12px; color: var(--el-text-color-regular); margin-bottom: 6px; }
.cap-k { font-size: 11px; letter-spacing: 1px; color: var(--el-text-color-placeholder); font-family: var(--wb-font-heading); }
.cap-notes { display: flex; flex-direction: column; gap: 3px; }
.cap-note { font-size: 11.5px; color: #FBBF24; line-height: 1.6; }
.bind-pick { width: 220px; }
.bind-row { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }
.mono { font-family: var(--wb-font-heading); }
</style>
