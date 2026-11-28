<template>
  <section class="page capture-page">
    <header class="page-head">
      <div>
        <h2>采集时刻迁移验证</h2>
        <p class="page-desc">
          迁徙验证同时校验时区与旧点精度：带时区时刻进入精确片段计长，只有日期的旧点作为日级佐证保留。
        </p>
      </div>
      <div class="page-actions">
        <button class="btn" data-testid="refresh" type="button" @click="load">重新验证</button>
      </div>
    </header>

    <form class="analysis-form" @submit.prevent="load">
      <label>
        <span>追踪个体 / 设备</span>
        <input v-model="trackIndividual" data-testid="track-input" placeholder="如 LOCA-0001" />
      </label>
      <label>
        <span>附加设备编号</span>
        <input v-model="deviceCode" data-testid="device-input" placeholder="可留空" />
      </label>
      <label>
        <span>读法</span>
        <select v-model="readMode" data-testid="read-mode">
          <option value="compat">compat · 采集时刻兼容读法</option>
          <option value="legacy">legacy · 旧读法（回滚查看）</option>
        </select>
      </label>
      <button class="btn primary" data-testid="verify" type="submit">验证迁徙</button>
    </form>

    <p v-if="errorMessage" class="error-text" data-testid="error">{{ errorMessage }}</p>

    <template v-if="result">
      <div class="stat-row">
        <article class="stat-card">
          <span class="stat-label">可用采集事件</span>
          <strong class="stat-value">{{ result.usable_events }}</strong>
        </article>
        <article class="stat-card">
          <span class="stat-label">精确时刻点</span>
          <strong class="stat-value">{{ result.precise_event_count }}</strong>
        </article>
        <article class="stat-card">
          <span class="stat-label">仅有日期佐证</span>
          <strong class="stat-value">{{ result.date_only_event_count }}</strong>
        </article>
        <article class="stat-card">
          <span class="stat-label">精确片段里程 (km)</span>
          <strong class="stat-value">{{ result.precise_distance_km }}</strong>
        </article>
      </div>

      <div class="quality-row">
        <span :class="['pill', result.timezone_checks.all_precise_have_timezone ? 'ok' : 'warn']">
          精确点全部带时区：{{ result.timezone_checks.all_precise_have_timezone ? '是' : '否' }}
        </span>
        <span :class="['pill', result.timezone_checks.date_only_assumed_midnight ? 'warn' : 'ok']">
          旧点未被补成零点：{{ result.timezone_checks.date_only_assumed_midnight ? '否' : '是' }}
        </span>
        <span class="pill">当前读法：{{ result.read_mode }}</span>
      </div>

      <section class="panel">
        <h3>可以使用哪批</h3>
        <table class="data-table">
          <thead><tr><th>批次</th><th>事件数</th><th>可用于</th><th>可用读法</th></tr></thead>
          <tbody>
            <tr v-for="batch in result.usable_batches" :key="batch.batch" :data-testid="`batch-${batch.batch}`">
              <td>{{ batchName(batch.batch) }}</td>
              <td>{{ batch.event_count }}</td>
              <td>{{ batch.usable_for.map(usageName).join('、') }}</td>
              <td>{{ batch.usable_in_read_modes.join('、') }}</td>
            </tr>
            <tr v-if="!result.usable_batches.length"><td colspan="4" class="empty-state">暂无可验证批次</td></tr>
          </tbody>
        </table>
      </section>

      <section class="panel">
        <h3>精确片段（只有证据可确定先后才计长）</h3>
        <table class="data-table">
          <thead><tr><th>设备</th><th>点数</th><th>起</th><th>止</th><th>耗时 (h)</th><th>里程 (km)</th></tr></thead>
          <tbody>
            <tr v-for="segment in result.precise_segments" :key="segment.event_keys.join('-')" data-testid="segment">
              <td>{{ segment.device_code }}</td>
              <td>{{ segment.point_count }}</td>
              <td>{{ segment.start_instant_utc }}</td>
              <td>{{ segment.end_instant_utc }}</td>
              <td>{{ segment.elapsed_hours }}</td>
              <td>{{ segment.distance_km }}</td>
            </tr>
            <tr v-if="!result.precise_segments.length">
              <td colspan="6" class="empty-state">没有两个以上带时区时刻的可排序点，精确片段为空</td>
            </tr>
          </tbody>
        </table>
      </section>

      <section class="panel">
        <h3>仅有日期的旧点（如何接办）</h3>
        <table class="data-table">
          <thead><tr><th>设备</th><th>原始文本</th><th>时分</th><th>零点补齐</th><th>接办建议</th></tr></thead>
          <tbody>
            <tr v-for="item in result.date_only_corroboration" :key="item.event_key" data-testid="date-only">
              <td>{{ item.device_code }}</td>
              <td>{{ item.raw_text }}</td>
              <td>未知</td>
              <td>否</td>
              <td class="follow-up">{{ item.follow_up }}</td>
            </tr>
            <tr v-if="!result.date_only_corroboration.length">
              <td colspan="5" class="empty-state">没有只有日期的旧点</td>
            </tr>
          </tbody>
        </table>
      </section>

      <section class="panel">
        <h3>迁移期间补传 / 重复上报</h3>
        <table class="data-table">
          <thead><tr><th>采集瞬间</th><th>上报次数</th><th>出现过的时区</th><th>登记结果</th></tr></thead>
          <tbody>
            <tr v-for="item in result.late_uploads" :key="item.event_key" data-testid="late-upload">
              <td>{{ item.instant_utc }}</td>
              <td>{{ item.report_count }}</td>
              <td>{{ item.reported_offsets.join('、') || '—' }}</td>
              <td>{{ item.handled_as_single_event ? '归并为一个实际采集事件' : '—' }}</td>
            </tr>
            <tr v-if="!result.late_uploads.length"><td colspan="4" class="empty-state">没有补传或重试记录</td></tr>
          </tbody>
        </table>
      </section>

      <section class="panel">
        <h3>新旧采集依据关联</h3>
        <table class="data-table">
          <thead><tr><th>旧点日期</th><th>关联状态</th><th>关联的精确凭据</th><th>说明</th></tr></thead>
          <tbody>
            <tr v-for="(link, index) in result.linked_evidence" :key="index">
              <td>{{ link.legacy_date }}</td>
              <td>{{ link.status === 'corroborated_by_precise_same_day' ? '同日有精确点佐证' : '仅日级佐证' }}</td>
              <td>{{ link.precise_credential_ids.join('、') || '—' }}</td>
              <td>{{ link.note }}</td>
            </tr>
            <tr v-if="!result.linked_evidence.length"><td colspan="4" class="empty-state">没有需要关联的旧点</td></tr>
          </tbody>
        </table>
      </section>

      <section class="panel">
        <h3>已签认的旧验证记录（按旧日期文本回查）</h3>
        <table class="data-table">
          <thead><tr><th>ID</th><th>追踪个体</th><th>记录时段</th><th>状态</th><th>日期文本保留</th></tr></thead>
          <tbody>
            <tr v-for="record in result.legacy_verification_records" :key="record.id" data-testid="legacy-record">
              <td>{{ record.id }}</td>
              <td>{{ record.追踪个体 }}</td>
              <td>{{ record.记录时段 }}</td>
              <td>{{ record.status }}</td>
              <td>{{ record.date_text_preserved }}</td>
            </tr>
            <tr v-if="!result.legacy_verification_records.length">
              <td colspan="5" class="empty-state">没有匹配的旧验证记录</td>
            </tr>
          </tbody>
        </table>
      </section>

      <section class="panel">
        <h3>两种读法对照</h3>
        <table class="data-table">
          <thead><tr><th>读法</th><th>可用点</th><th>精确点</th><th>日期点</th><th>精确里程</th><th>保留的新定位</th></tr></thead>
          <tbody>
            <tr v-for="view in readModeViews" :key="view.read_mode" :data-testid="`view-${view.read_mode}`">
              <td>{{ view.read_mode }}</td>
              <td>{{ view.usable_event_count }}</td>
              <td>{{ view.precise_event_count }}</td>
              <td>{{ view.date_only_event_count }}</td>
              <td>{{ view.precise_distance_km }}</td>
              <td>{{ view.retained_new_event_keys.length }}</td>
            </tr>
          </tbody>
        </table>
      </section>

      <section class="panel">
        <h3>同一设备并行版本</h3>
        <table class="data-table">
          <thead><tr><th>设备</th><th>生产版本</th><th>精确点</th><th>日期点</th><th>并行</th></tr></thead>
          <tbody>
            <tr v-for="device in result.devices" :key="device.device_code">
              <td>{{ device.device_code }}</td>
              <td>{{ device.producer_versions.join('、') || '—' }}</td>
              <td>{{ device.precise_points }}</td>
              <td>{{ device.date_only_points }}</td>
              <td>{{ device.parallel_versions ? '是' : '否' }}</td>
            </tr>
          </tbody>
        </table>
      </section>
    </template>
  </section>
</template>

<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'

import { verifyMigration } from '@/api/capture-time'
import type { VerifyResult } from '@/api/capture-time'

const trackIndividual = ref('LOCA-0001')
const deviceCode = ref('')
const readMode = ref('compat')
const result = ref<VerifyResult | null>(null)
const errorMessage = ref('')

const readModeViews = computed(() => {
  const views = result.value?.read_mode_views ?? {}
  return ['compat', 'legacy']
    .map((mode) => views[mode])
    .filter((view): view is NonNullable<typeof view> => Boolean(view))
})

function batchName(batch: string) {
  return {
    precise_instant_batch: '带时区精确批次',
    legacy_date_batch: '旧日期佐证批次',
  }[batch] ?? batch
}

function usageName(usage: string) {
  return {
    ordered_segment: '有序定位片段',
    precise_distance: '精确片段计长',
    date_corroboration: '日级佐证',
    evidence_link: '采集依据关联',
  }[usage] ?? usage
}

async function load() {
  errorMessage.value = ''
  const target = trackIndividual.value.trim()
  if (!target) {
    errorMessage.value = '请先填写追踪个体或设备编号'
    return
  }
  try {
    result.value = await verifyMigration(target, readMode.value, deviceCode.value.trim())
  } catch (error) {
    result.value = null
    errorMessage.value = error instanceof Error ? error.message : '迁徙验证读取失败'
  }
}

onMounted(load)
</script>

<style scoped>
.panel { background: #fff; border: 1px solid var(--border); border-radius: 8px; padding: 12px 14px; margin-bottom: 12px; }
.panel h3 { margin: 0 0 8px; font-size: 14px; }
.quality-row { display: flex; gap: 8px; flex-wrap: wrap; margin-bottom: 12px; }
.pill { border-radius: 999px; padding: 3px 10px; font-size: 12px; background: #eef2f7; color: #334155; }
.pill.ok { background: #e7f6ec; color: #166534; }
.pill.warn { background: #fdf0e6; color: #9a3412; }
.follow-up { color: var(--muted); font-size: 12px; }
</style>
