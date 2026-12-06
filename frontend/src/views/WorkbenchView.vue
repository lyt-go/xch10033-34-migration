<template>
  <section class="page" :data-module="meta.key">
    <header class="page-head">
      <div>
        <h2>{{ meta.name }}</h2>
        <p class="page-desc">{{ meta.desc }}</p>
      </div>
      <div class="page-actions">
        <span
          v-if="versionInfo && migratedKey"
          class="version-badge"
          :data-testid="`version-badge-${meta.key}`"
          :data-generation="versionInfo.generations?.[meta.key] ?? 'unknown'"
          :data-phase="versionInfo.phase"
        >
          {{ versionInfo.generations?.[meta.key] === 'v2-row' ? '新版逐行结构' : '旧版 JSON 整段' }}
          · {{ phaseText(versionInfo.phase) }}
        </span>
        <RouterLink v-if="migratedKey" class="btn" data-testid="goto-migration-console" to="/migration">
          迁移切换台
        </RouterLink>
        <button class="btn primary" data-testid="open-create" type="button" @click="openCreate">
          登记{{ meta.entity }}
        </button>
        <button class="btn" data-testid="export" type="button" @click="exportRows">
          导出{{ meta.name }}清单
        </button>
      </div>
    </header>

    <div class="stat-row">
      <article v-for="item in stats" :key="item.label" class="stat-card">
        <span class="stat-label">{{ item.label }}</span>
        <strong class="stat-value">{{ item.value }}</strong>
      </article>
    </div>

    <p class="status-legend">
      <span v-for="item in statusSummary" :key="item.status" class="legend-item">
        {{ item.status }}：{{ item.count }}
      </span>
    </p>

    <form
      v-if="meta.key === 'risk_grade'"
      class="filter-bar original-bar"
      data-testid="original-number-bar"
      @submit.prevent="queryByOriginal"
    >
      <label class="filter-item original-input">
        <span>按原编号完成复核查询（风险记录原 ID 如 2，或地块编号如 PLOT-001）</span>
        <input v-model="originalNumber" data-testid="original-number" placeholder="输入 2 或 PLOT-001" />
      </label>
      <button class="btn primary" data-testid="original-query" type="submit">按原编号查询</button>
      <button class="btn ghost" data-testid="original-clear" type="button" @click="clearOriginal">显示全部</button>
    </form>

    <p
      v-if="actionFeedback"
      class="action-feedback"
      :class="actionFeedback.ok ? 'ok' : 'err'"
      data-testid="action-feedback"
    >
      <span>{{ actionFeedback.message }}</span>
      <code v-if="actionFeedback.receiptId" class="feedback-receipt" data-testid="feedback-receipt">
        回执 {{ actionFeedback.receiptId }}（{{ actionFeedback.replayed ? '重投回查' : '已受理' }}）
      </code>
      <button
        v-if="actionFeedback.receiptId && actionFeedback.rowId !== null"
        class="link redeliver-link"
        data-testid="redeliver-last"
        type="button"
        :disabled="actionBusy"
        @click="redeliverLast"
      >
        用同一回执重投
      </button>
    </p>

    <form class="filter-bar" @submit.prevent="reload">
      <label v-for="field in filterFields" :key="field" class="filter-item">
        <span>{{ field }}</span>
        <input v-model="filters[field]" :data-testid="`filter-${field}`" :placeholder="`按${field}检索`" />
      </label>
      <button class="btn" data-testid="query" type="submit">查询</button>
      <button class="btn ghost" data-testid="reset" type="button" @click="resetFilters">重置条件</button>
    </form>

    <div class="table-scroll"><table class="data-table">
      <thead>
        <tr>
          <th v-for="column in meta.fields" :key="column">{{ column }}</th>
          <th>当前状态</th>
          <th>可执行动作</th>
        </tr>
      </thead>
      <tbody>
        <tr v-for="row in rows" :key="String(row.id)" :data-testid="`row-${row.id}`" :data-status="String(row.status)">
          <td v-for="column in meta.fields" :key="column">{{ row[column] ?? '—' }}</td>
          <td>{{ row.status }}</td>
          <td class="row-actions">
            <button
              v-for="action in meta.actions"
              :key="action"
              class="link"
              type="button"
              :data-testid="`action-${row.id}-${action}`"
              @click="runAction(action, row)"
            >
              {{ action }}
            </button>
          </td>
        </tr>
        <tr v-if="!rows.length">
          <td :colspan="meta.fields.length + 2" class="empty-state">
            暂无{{ meta.name }}数据，可先登记{{ meta.entity }}
          </td>
        </tr>
      </tbody>
    </table></div>

    <div v-if="showCreate" class="modal-backdrop" data-testid="create-modal">
      <form class="modal" @submit.prevent="submitCreate">
        <h3>登记{{ meta.entity }}</h3>
        <label v-for="field in meta.fields" :key="field" class="create-field">
          <span>{{ field }}</span>
          <input v-model="createValues[field]" :data-testid="`create-${field}`" :required="meta.fields.slice(0, 3).includes(field)" />
        </label>
        <div class="page-actions">
          <button class="btn" type="button" @click="showCreate = false">取消</button>
          <button class="btn primary" data-testid="submit-create" type="submit" :disabled="creating">
            {{ creating ? '提交中…' : '确认登记' }}
          </button>
        </div>
      </form>
    </div>

    <footer class="page-foot">
      <span>共 {{ total }} 条{{ meta.name }}记录</span>
      <span v-if="errorMessage" class="error-text">{{ errorMessage }}</span>
    </footer>
  </section>
</template>

<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'

import { fetchJson } from '@/api/client'
import {
  createEntry,
  downloadEntries,
  listEntries,
  moduleMeta,
} from '@/api/backend-service'
import { getMigrationStatus, newReceiptId, runActionWithReceipt } from '@/api/migration'
import type { MigrationStatus } from '@/data/types'
import type { EntryRow } from '@/data/types'

const props = defineProps<{ moduleKey: string }>()
const meta = moduleMeta(props.moduleKey)
const migratedKey = computed(() => props.moduleKey === 'plot_register' || props.moduleKey === 'risk_grade')
const rows = ref<EntryRow[]>([])
const total = ref(0)
const errorMessage = ref('')
const filters = ref<Record<string, string>>({})
const filterFields = meta.fields.slice(0, 3)
const showCreate = ref(false)
const creating = ref(false)
const createValues = ref<Record<string, string>>({})
const originalNumber = ref('')
const directMode = ref(false)
const versionInfo = ref<MigrationStatus | null>(null)
const actionBusy = ref(false)
const actionFeedback = ref<{
  ok: boolean
  message: string
  receiptId: string
  rowId: number | null
  action: string
  replayed: boolean
} | null>(null)
const stats = computed(() => [
  { label: meta.metrics[0], value: total.value },
  { label: meta.metrics[1], value: rows.value.filter((row) => row.status === meta.statuses[1]).length },
  {
    label: meta.metrics[2],
    value: rows.value.filter((row) => row.status === (meta.statuses.includes('已确认') ? '已确认' : meta.statuses[meta.statuses.length - 1])).length,
  },
])
const statusSummary = computed(() =>
  meta.statuses.map((status) => ({
    status,
    count: rows.value.filter((row) => String(row.status) === status).length,
  })),
)

function resetFilters() {
  filters.value = {}
  originalNumber.value = ''
  directMode.value = false
  void reload()
}

function phaseText(phase: string): string {
  const map: Record<string, string> = {
    legacy: '旧版本',
    staging: '搬迁中',
    new: '新版本',
    rolled_back: '已回旧版',
  }
  return map[phase] ?? phase
}

async function loadVersionInfo() {
  if (!migratedKey.value) return
  try {
    versionInfo.value = await getMigrationStatus()
  } catch {
    // 迁移台不可用时不阻塞业务页，列表仍走当前后端。
    versionInfo.value = null
  }
}

/** 按原编号查询：纯数字视为风险/地块记录原 id；PLOT- 编号走关联字段过滤。 */
async function queryByOriginal() {
  const value = originalNumber.value.trim()
  errorMessage.value = ''
  actionFeedback.value = null
  if (!value) return
  if (/^\d+$/.test(value)) {
    try {
      const row = await fetchJson<EntryRow>(`/api/${meta.key}/${encodeURIComponent(value)}`)
      rows.value = [row]
      total.value = 1
      directMode.value = true
    } catch (error) {
      rows.value = []
      total.value = 0
      errorMessage.value = error instanceof Error ? error.message : '按原编号查询失败'
    }
    return
  }
  if (meta.key === 'risk_grade') {
    filters.value = { ...filters.value, 关联地块: value }
  } else if (meta.key === 'plot_register') {
    filters.value = { ...filters.value, 地块编号: value }
  }
  directMode.value = false
  await reload()
}

function clearOriginal() {
  originalNumber.value = ''
  directMode.value = false
  filters.value = {}
  void reload()
}

async function exportRows() {
  errorMessage.value = ''
  try {
    await downloadEntries(meta.key, filters.value)
  } catch (error) {
    errorMessage.value = error instanceof Error ? error.message : '导出失败'
  }
}

function openCreate() {
  createValues.value = Object.fromEntries(meta.fields.map((field) => [field, '']))
  errorMessage.value = ''
  showCreate.value = true
}

async function submitCreate() {
  creating.value = true
  errorMessage.value = ''
  try {
    const result = await createEntry(meta.key, createValues.value)
    if (!result.ok) throw new Error(result.message)
    showCreate.value = false
    await reload()
  } catch (error) {
    errorMessage.value = error instanceof Error ? error.message : '登记失败'
  } finally {
    creating.value = false
  }
}

async function submitAction(
  rowId: number,
  action: string,
  receiptId: string,
  extra: { reviewer?: string; reviewResult?: string; opinion?: string } = {},
) {
  actionBusy.value = true
  errorMessage.value = ''
  try {
    const result = await runActionWithReceipt(meta.key, rowId, action, receiptId, extra)
    if (!result.ok) throw new Error(result.message)
    actionFeedback.value = {
      ok: true,
      message: result.replayed
        ? `同一回执重投命中，未重复执行：${result.message}`
        : result.message,
      receiptId: result.receipt_id ?? receiptId,
      rowId,
      action,
      replayed: Boolean(result.replayed),
    }
    await reload()
    void loadVersionInfo()
  } catch (error) {
    // 网络失败时保留同一回执号，用户可点“用同一回执重投”，后端按回执幂等去重。
    actionFeedback.value = {
      ok: false,
      message: error instanceof Error ? error.message : '操作失败',
      receiptId,
      rowId,
      action,
      replayed: false,
    }
  } finally {
    actionBusy.value = false
  }
}

async function runAction(action: string, row: EntryRow) {
  // 每次点击生成一个业务回执号；同一次操作的重投始终复用该号（见 redeliverLast）。
  const receiptId = newReceiptId(meta.key === 'risk_grade' ? 'RISK-RCP' : 'RCP')
  await submitAction(Number(row.id), action, receiptId)
}

async function redeliverLast() {
  const last = actionFeedback.value
  if (!last || last.rowId === null) return
  await submitAction(last.rowId, last.action, last.receiptId)
}

let requestNumber = 0
async function reload() {
  const current = ++requestNumber
  errorMessage.value = ''
  try {
    const payload = await listEntries(meta.key, filters.value)
    if (current !== requestNumber) return
    rows.value = payload.items
    total.value = payload.total
  } catch (error) {
    if (current === requestNumber) errorMessage.value = error instanceof Error ? error.message : '业务列表读取失败'
  }
}

onMounted(() => {
  void reload()
  void loadVersionInfo()
})
</script>

<style scoped>
.version-badge {
  align-self: center;
  font-size: 12px;
  padding: 4px 10px;
  border-radius: 999px;
  border: 1px solid var(--border);
  background: #eef2f7;
  color: #334155;
  white-space: nowrap;
}
.version-badge[data-generation='v2-row'] {
  background: #ecfdf3;
  border-color: #abefc6;
  color: #067647;
}
.version-badge[data-phase='staging'] {
  background: #fffaeb;
  border-color: #fedf89;
  color: #b54708;
}
.version-badge[data-phase='rolled_back'] {
  background: #fef3f2;
  border-color: #fecdca;
  color: #b42318;
}
.original-bar {
  padding: 10px 12px;
  background: #fff;
  border: 1px dashed var(--border);
  border-radius: 8px;
}
.original-input { flex: 1; min-width: 260px; }
.action-feedback {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  align-items: center;
  border-radius: 8px;
  padding: 8px 12px;
  font-size: 13px;
  margin: 8px 0 12px;
}
.action-feedback.ok { background: #ecfdf3; border: 1px solid #abefc6; color: #067647; }
.action-feedback.err { background: #fef3f2; border: 1px solid #fecdca; color: #b42318; }
.feedback-receipt {
  font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
  font-size: 11px;
  background: rgba(255, 255, 255, 0.7);
  padding: 2px 6px;
  border-radius: 4px;
}
.redeliver-link { font-size: 13px; font-weight: 600; }
.redeliver-link:disabled { opacity: 0.5; cursor: wait; }
</style>
