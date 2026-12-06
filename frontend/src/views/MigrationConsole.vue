<template>
  <section class="page migration-console" data-testid="migration-console">
    <header class="page-head">
      <div>
        <h2>版本迁移切换台</h2>
        <p class="page-desc">
          地块登记与风险分级从 SQLite 整段 JSON（旧版本 modules）搬迁到逐条更新的新版本行结构；
          地块/评级迁移回执与跨版本动作回执全程留痕，支持切换中止、回原版本与同回执重投去重。
        </p>
      </div>
      <div class="page-actions">
        <button class="btn" data-testid="console-refresh" type="button" :disabled="loading" @click="refreshAll">
          {{ loading ? '刷新中…' : '刷新状态' }}
        </button>
        <RouterLink class="btn primary" to="/risk_grade">打开风险分级页</RouterLink>
      </div>
    </header>

    <p v-if="notice" class="notice" :class="notice.kind" data-testid="console-notice">{{ notice.text }}</p>

    <!-- 切换状态 -->
    <div class="stat-row">
      <article class="stat-card">
        <span class="stat-label">迁移阶段</span>
        <strong class="stat-value">
          <span class="phase-badge" :data-phase="status?.phase ?? 'unknown'">{{ phaseLabel(status?.phase) }}</span>
        </strong>
      </article>
      <article class="stat-card">
        <span class="stat-label">当前权威入口</span>
        <strong class="stat-value">{{ entryLabel(status?.active_entry) }}
          <small class="muted">进程模式 {{ status?.entry_mode ?? '—' }} / 实际 {{ entryLabel(status?.effective_entry) }}</small>
        </strong>
      </article>
      <article class="stat-card">
        <span class="stat-label">批次 / 令牌</span>
        <strong class="stat-value mono small">{{ status?.batch_id ?? '未开始' }}</strong>
        <span class="muted tiny mono">{{ status?.switch_token ?? '—' }}</span>
      </article>
      <article class="stat-card">
        <span class="stat-label">新表行数 / 回执</span>
        <strong class="stat-value small">
          地块 {{ status?.counts?.v2_rows?.plot_register ?? 0 }} ·
          评级 {{ status?.counts?.v2_rows?.risk_grade ?? 0 }}
        </strong>
        <span class="muted tiny">迁移回执 {{ migrationReceiptCount }} · 动作回执 {{ status?.counts?.action_receipts ?? 0 }} · 复核事件 {{ status?.counts?.risk_reviews ?? 0 }}</span>
      </article>
    </div>

    <div class="switch-bar panel">
      <div class="switch-actions">
        <button class="btn primary" data-testid="btn-snapshot" type="button" :disabled="busy" @click="doSnapshot">
          1. 执行存量搬迁快照
        </button>
        <button class="btn" data-testid="btn-commit" type="button" :disabled="busy" @click="doCommit">
          2. 完成切换（追平窗口写入）
        </button>
        <button class="btn danger" data-testid="btn-abort" type="button" :disabled="busy" @click="doAbort('abort')">
          中止切换
        </button>
        <button class="btn danger" data-testid="btn-rollback" type="button" :disabled="busy" @click="doAbort('rollback')">
          回原版本继续办理
        </button>
      </div>
      <label class="reason-field">
        <span>中止/回滚原因（可选）</span>
        <input v-model="reason" data-testid="abort-reason" placeholder="例如：演练中止一次切换，验证重投" />
      </label>
      <p class="muted tiny">
        快照只读取旧 JSON 并写入新行表与迁移回执，不动旧库；提交时按原 ID 逐条追平迁移窗口内旧页受理的复核；
        中止/回滚不删除新表与回执，旧入口随即恢复办理。
      </p>
    </div>

    <!-- 追溯查询 -->
    <section class="panel">
      <h3>按原编号核对 / 复核去向追溯</h3>
      <form class="filter-bar" @submit.prevent="runTrace">
        <label class="filter-item">
          <span>地块原编号</span>
          <input v-model="plotQuery" data-testid="trace-plot" placeholder="PLOT-001" />
        </label>
        <label class="filter-item">
          <span>风险记录原 ID</span>
          <input v-model.number="riskQuery" data-testid="trace-risk-id" placeholder="2" inputmode="numeric" />
        </label>
        <label class="filter-item grow">
          <span>旧动作回执号</span>
          <input v-model="receiptQuery" data-testid="trace-receipt" placeholder="OLD-REVIEW-003" />
        </label>
        <button class="btn primary" data-testid="trace-query" type="submit" :disabled="busy">追溯</button>
        <button class="btn ghost" type="button" @click="fillScenario">填入演练编号</button>
      </form>

      <div v-if="trace" class="trace-result" data-testid="trace-result">
        <ul class="check-list">
          <li :class="trace.verification.plot_migrated_with_receipt ? 'ok' : 'bad'">
            地块已迁移且持有地块迁移回执（MIG-PLOT-{...}）
          </li>
          <li :class="trace.verification.risk_migrated_with_receipt ? 'ok' : 'bad'">
            评级已迁移且逐条持有评级迁移回执
          </li>
          <li :class="trace.verification.associations_preserved ? 'ok' : 'bad'">
            风险状态与地块关联按原值保留
          </li>
          <li :class="trace.verification.remark_semantics_preserved ? 'ok' : 'bad'">
            缺失备注 / 空备注按旧口径读取一致
          </li>
          <li :class="trace.verification.same_old_receipt_consumed_once ? 'ok' : 'bad'">
            同一旧回执在两个版本只消费一次
          </li>
          <li :class="trace.verification.no_dual_effective_rating ? 'ok' : 'bad'">
            前端不会同时显示新旧两条有效评级
          </li>
        </ul>

        <div v-if="trace.plot.migration_receipt" class="receipt-line">
          <span class="muted">地块回执：</span>
          <code data-testid="plot-receipt-id">{{ trace.plot.migration_receipt.receipt_id }}</code>
          <span class="muted">→ {{ trace.plot.migration_receipt.target_table }}#{{ trace.plot.migration_receipt.target_id }}
            · 校验和 {{ trace.plot.migration_receipt.source_checksum }} · 状态 {{ trace.plot.migration_receipt.status }}</span>
        </div>

        <div class="table-scroll">
          <table class="data-table" data-testid="trace-risk-table">
            <thead>
              <tr>
                <th>风险原 ID</th><th>关联地块（旧→新）</th><th>当前状态</th><th>风险等级</th>
                <th>评级迁移回执</th><th>复核次数</th><th>复核回执去向</th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="rt in trace.risk_records" :key="rt.risk_id" :data-testid="`trace-risk-${rt.risk_id}`">
                <td>{{ rt.risk_id }}</td>
                <td>{{ rt.plot_number_legacy }} <span class="arrow">→</span> {{ rt.plot_number_v2 ?? '—' }}</td>
                <td>{{ rt.legacy_row?.status ?? rt.v2_row?.status ?? '—' }}</td>
                <td>{{ rt.legacy_row?.['风险等级'] ?? rt.v2_row?.['风险等级'] ?? '—' }}</td>
                <td>
                  <code v-if="rt.migration_receipt" :data-testid="`risk-mig-receipt-${rt.risk_id}`">
                    {{ rt.migration_receipt.receipt_id }}
                  </code>
                  <span v-else class="error-text">缺失</span>
                </td>
                <td>{{ rt.reviews.length }}</td>
                <td class="dest-cell">
                  <div v-for="d in destinationsFor(rt)" :key="d.receipt_id" class="dest-item">
                    <code>{{ d.receipt_id }}</code>
                    <span class="muted tiny">
                      {{ d.first_landing }}<template v-if="d.forwarded_to"> → {{ d.forwarded_to }}</template>
                      · 消费 {{ d.apply_count }} 次 · 投递 {{ d.delivery_count }} 次
                    </span>
                  </div>
                  <span v-if="!rt.action_receipts.length" class="muted tiny">无动作回执</span>
                </td>
              </tr>
              <tr v-if="!trace.risk_records.length">
                <td colspan="7" class="empty-state">该查询条件下没有风险记录</td>
              </tr>
            </tbody>
          </table>
        </div>
      </div>
    </section>

    <!-- 回执回查与重投 -->
    <section class="panel">
      <h3>旧入口动作回执回查 / 重投</h3>
      <form class="filter-bar" @submit.prevent="lookupReceipt">
        <label class="filter-item grow">
          <span>回执号（旧入口已受理的动作回执）</span>
          <input v-model="lookupId" data-testid="receipt-lookup-input" placeholder="OLD-REVIEW-003" />
        </label>
        <button class="btn primary" data-testid="receipt-lookup-btn" type="submit" :disabled="busy">回查回执</button>
        <button class="btn" data-testid="receipt-redeliver-btn" type="button" :disabled="busy || !receiptDetail" @click="redeliver">
          同次操作重投（幂等）
        </button>
      </form>
      <div v-if="receiptDetail" class="receipt-detail" data-testid="receipt-detail">
        <dl class="receipt-grid">
          <dt>回执号</dt><dd><code>{{ receiptDetail.receipt.receipt_id }}</code></dd>
          <dt>首次受理入口</dt><dd>{{ receiptDetail.receipt.entry }}</dd>
          <dt>操作</dt><dd>{{ receiptDetail.receipt.module }} #{{ receiptDetail.receipt.entry_id }} · {{ receiptDetail.receipt.action }}</dd>
          <dt>状态 / 消费</dt><dd>{{ receiptDetail.receipt.state }} · 业务生效 {{ receiptDetail.receipt.apply_count }} 次 · 投递 {{ receiptDetail.receipt.delivery_count }} 次</dd>
          <dt>首次落点</dt><dd><code>{{ receiptDetail.receipt.destination ?? '—' }}</code></dd>
          <dt>迁移后去向</dt><dd><code>{{ receiptDetail.receipt.forwarded_to ?? '尚未转发' }}</code></dd>
          <dt>最近投递方</dt><dd>{{ receiptDetail.receipt.consumed_by ?? '—' }} @ {{ receiptDetail.receipt.last_seen_at }}</dd>
        </dl>
        <div v-if="receiptDetail.reviews.length" class="table-scroll">
          <table class="data-table">
            <thead><tr><th>复核序号</th><th>风险 ID</th><th>结论</th><th>复核人</th><th>意见</th><th>来源入口</th></tr></thead>
            <tbody>
              <tr v-for="rv in receiptDetail.reviews" :key="rv.id ?? `${rv.receipt_id}-${rv.seq}`">
                <td>第 {{ rv.seq }} 条</td><td>{{ rv.risk_id }}</td><td>{{ rv.result_level ?? '—' }}</td>
                <td>{{ rv.reviewer ?? '—' }}</td><td>{{ rv.opinion ?? '—' }}</td><td>{{ rv.source_entry }}</td>
              </tr>
            </tbody>
          </table>
        </div>
        <p v-if="redeliverResult" class="notice" :class="redeliverResult.ok ? 'ok' : 'err'" data-testid="redeliver-result">
          {{ redeliverResult.replayed ? '重投命中同一回执，未重复执行：' : '首次执行：' }}{{ redeliverResult.message }}
          <span v-if="redeliverResult.receipt_id">（回执 {{ redeliverResult.receipt_id }}）</span>
        </p>
      </div>
    </section>

    <!-- 回执清单 -->
    <section class="panel">
      <h3>迁移回执与动作回执清单</h3>
      <div class="table-scroll">
        <table class="data-table" data-testid="receipt-list">
          <thead>
            <tr><th>类型</th><th>回执号</th><th>批次/入口</th><th>对象</th><th>状态</th><th>时间</th></tr>
          </thead>
          <tbody>
            <tr v-for="r in migrationReceipts" :key="r.receipt_id">
              <td><span class="tag tag-mig">{{ kindLabel(r.kind) }}</span></td>
              <td><code>{{ r.receipt_id }}</code></td>
              <td class="tiny">{{ r.batch_id }}</td>
              <td>{{ r.module ?? '—' }} #{{ r.source_id ?? r.target_id ?? '—' }} {{ r.natural_key ?? '' }}</td>
              <td>{{ r.status }}</td>
              <td class="tiny">{{ r.created_at }}</td>
            </tr>
            <tr v-for="a in actionReceipts" :key="`act-${a.receipt_id}`">
              <td><span class="tag tag-act">动作回执</span></td>
              <td><button class="link" type="button" @click="lookupId = a.receipt_id; lookupReceipt()"><code>{{ a.receipt_id }}</code></button></td>
              <td class="tiny">{{ a.entry }}</td>
              <td>{{ a.module }} #{{ a.entry_id }} · {{ a.action }}</td>
              <td>{{ a.state }}（生效 {{ a.apply_count }} / 投递 {{ a.delivery_count }}）</td>
              <td class="tiny">{{ a.first_seen_at }}</td>
            </tr>
            <tr v-if="!migrationReceipts.length && !actionReceipts.length">
              <td colspan="6" class="empty-state">暂无回执，请先执行存量搬迁快照并在业务页提交复核</td>
            </tr>
          </tbody>
        </table>
      </div>
      <p class="muted tiny">
        自动化演练：<code>python /workspace/scripts/run_migration_scenario.py</code>
        会启动旧（8011）/新（8012）两个入口对同一库执行完整故事并断言 52 项不变量。
      </p>
    </section>
  </section>
</template>

<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import {
  abortSwitch,
  commitSwitch,
  getMigrationStatus,
  getReceipt,
  getTrace,
  listMigrationReceipts,
  redeliverReceipt,
  runSnapshot,
} from '@/api/migration'
import type {
  ActionReceipt,
  ActionResult,
  MigrationReceipt,
  MigrationStatus,
  MigrationTrace,
  RiskReviewEvent,
} from '@/data/types'

const status = ref<MigrationStatus | null>(null)
const migrationReceipts = ref<MigrationReceipt[]>([])
const actionReceipts = ref<ActionReceipt[]>([])
const loading = ref(false)
const busy = ref(false)
const notice = ref<{ kind: 'ok' | 'err'; text: string } | null>(null)
const reason = ref('')

const plotQuery = ref('PLOT-001')
const riskQuery = ref<number | null>(2)
const receiptQuery = ref('OLD-REVIEW-003')
const trace = ref<MigrationTrace | null>(null)

const lookupId = ref('OLD-REVIEW-003')
const receiptDetail = ref<{ receipt: ActionReceipt; reviews: RiskReviewEvent[] } | null>(null)
const redeliverResult = ref<ActionResult | null>(null)

const migrationReceiptCount = computed(() => {
  const c = status.value?.counts?.migration_receipts
  return c ? (c.plot ?? 0) + (c.risk ?? 0) + (c.batch ?? 0) + (c.switch ?? 0) : migrationReceipts.value.length
})

function phaseLabel(phase?: string): string {
  return ({ legacy: '旧版本（未搬迁）', staging: '搬迁中·待切换', new: '新版本已接管', rolled_back: '已中止·回旧版' } as Record<string, string>)[phase ?? ''] ?? phase ?? '未知'
}
function entryLabel(entry?: string): string {
  return ({ old: '旧入口 v1（JSON 整段）', new: '新入口 v2（逐行结构）' } as Record<string, string>)[entry ?? ''] ?? entry ?? '—'
}
function kindLabel(kind: string): string {
  return ({ plot: '地块迁移', risk: '评级迁移', batch: '批次', switch: '切换事件' } as Record<string, string>)[kind] ?? kind
}

type RiskTraceRow = MigrationTrace['risk_records'][number]

function destinationsFor(rt: RiskTraceRow) {
  const ids = new Set(rt.action_receipts.map((a) => a.receipt_id))
  return trace.value?.verification.review_destinations.filter((d) => ids.has(d.receipt_id)) ?? []
}

function showNotice(kind: 'ok' | 'err', text: string) {
  notice.value = { kind, text }
}

async function refreshAll() {
  loading.value = true
  try {
    const [st, list] = await Promise.all([getMigrationStatus(), listMigrationReceipts()])
    status.value = st
    migrationReceipts.value = list.migration_receipts
    actionReceipts.value = list.action_receipts
  } catch (error) {
    showNotice('err', error instanceof Error ? error.message : '状态读取失败')
  } finally {
    loading.value = false
  }
}

async function doSnapshot() {
  busy.value = true
  notice.value = null
  try {
    const result = await runSnapshot()
    showNotice('ok', `快照完成：批次 ${result.batch_id}，地块 ${result.copied.plot_register.length} 条、评级 ${result.copied.risk_grade.length} 条已逐行迁入新表并生成回执。`)
    await refreshAll()
  } catch (error) {
    showNotice('err', error instanceof Error ? error.message : '快照失败')
  } finally {
    busy.value = false
  }
}

async function doCommit() {
  busy.value = true
  notice.value = null
  try {
    const result = await commitSwitch(status.value?.switch_token ?? undefined)
    showNotice('ok', `切换已提交：追平地块 ${result.copied_rows.plot_register ?? 0}、评级 ${result.copied_rows.risk_grade ?? 0} 行，转发回执 ${result.forwarded_receipts.length} 份。`)
    await refreshAll()
    await runTrace()
  } catch (error) {
    showNotice('err', error instanceof Error ? error.message : '提交切换失败')
  } finally {
    busy.value = false
  }
}

async function doAbort(mode: 'abort' | 'rollback') {
  busy.value = true
  notice.value = null
  try {
    const result = await abortSwitch({ reason: reason.value || undefined, switch_token: status.value?.switch_token ?? undefined, mode })
    showNotice('ok', result.message)
    await refreshAll()
  } catch (error) {
    showNotice('err', error instanceof Error ? error.message : '中止切换失败')
  } finally {
    busy.value = false
  }
}

function fillScenario() {
  plotQuery.value = 'PLOT-001'
  riskQuery.value = 2
  receiptQuery.value = 'OLD-REVIEW-003'
}

async function runTrace() {
  busy.value = true
  notice.value = null
  try {
    trace.value = await getTrace({
      plot: plotQuery.value.trim() || undefined,
      riskId: riskQuery.value === null || Number.isNaN(riskQuery.value) ? undefined : Number(riskQuery.value),
      receiptId: receiptQuery.value.trim() || undefined,
    })
  } catch (error) {
    showNotice('err', error instanceof Error ? error.message : '追溯查询失败')
    trace.value = null
  } finally {
    busy.value = false
  }
}

async function lookupReceipt() {
  const id = lookupId.value.trim()
  if (!id) return
  busy.value = true
  redeliverResult.value = null
  try {
    receiptDetail.value = await getReceipt(id)
  } catch (error) {
    receiptDetail.value = null
    showNotice('err', error instanceof Error ? error.message : '回执回查失败')
  } finally {
    busy.value = false
  }
}

async function redeliver() {
  const id = lookupId.value.trim()
  if (!id) return
  busy.value = true
  try {
    redeliverResult.value = await redeliverReceipt(id)
    await lookupReceipt()
    await refreshAll()
  } catch (error) {
    showNotice('err', error instanceof Error ? error.message : '重投失败')
  } finally {
    busy.value = false
  }
}

onMounted(() => {
  void refreshAll()
})
</script>

<style scoped>
.migration-console h3 { font-size: 15px; margin: 18px 0 10px; }
.panel { background: #fff; border: 1px solid var(--border); border-radius: 10px; padding: 14px 16px; margin-bottom: 14px; }
.switch-bar { display: flex; flex-wrap: wrap; gap: 12px; align-items: flex-end; }
.switch-actions { display: flex; flex-wrap: wrap; gap: 8px; }
.reason-field { display: flex; flex-direction: column; gap: 4px; font-size: 12px; color: var(--muted); min-width: 240px; flex: 1; }
.reason-field input, .filter-item input { border: 1px solid var(--border); border-radius: 6px; padding: 7px 9px; font-size: 13px; }
.filter-item.grow { flex: 1; min-width: 220px; }
.btn.danger { border-color: #f0a3a3; color: #b42318; background: #fff; }
.btn.danger:hover { background: #fef3f2; }
.notice { border-radius: 8px; padding: 9px 12px; font-size: 13px; margin: 8px 0; }
.notice.ok { background: #ecfdf3; border: 1px solid #abefc6; color: #067647; }
.notice.err { background: #fef3f2; border: 1px solid #fecdca; color: #b42318; }
.phase-badge { display: inline-block; padding: 3px 10px; border-radius: 999px; font-size: 13px; background: #eef2f7; color: #334155; border: 1px solid var(--border); }
.phase-badge[data-phase='staging'] { background: #fffaeb; color: #b54708; border-color: #fedf89; }
.phase-badge[data-phase='new'] { background: #ecfdf3; color: #067647; border-color: #abefc6; }
.phase-badge[data-phase='rolled_back'] { background: #fef3f2; color: #b42318; border-color: #fecdca; }
.muted { color: var(--muted); }
.tiny { font-size: 11px; }
.small { font-size: 15px; }
.mono code, code { font-family: ui-monospace, SFMono-Regular, Menlo, monospace; font-size: 12px; background: #f1f5f9; padding: 1px 5px; border-radius: 4px; }
.check-list { list-style: none; padding: 0; margin: 0 0 12px; display: grid; grid-template-columns: repeat(auto-fit, minmax(280px, 1fr)); gap: 6px 16px; }
.check-list li { font-size: 13px; padding: 6px 10px; border-radius: 6px; background: #f8fafc; border: 1px solid var(--border); }
.check-list li.ok::before { content: '✓ '; color: #067647; font-weight: 700; }
.check-list li.bad { background: #fef3f2; border-color: #fecdca; color: #b42318; }
.check-list li.bad::before { content: '✗ '; font-weight: 700; }
.receipt-line { font-size: 13px; margin: 6px 0 10px; display: flex; flex-wrap: wrap; gap: 6px; align-items: center; }
.arrow { color: var(--muted); }
.dest-cell { min-width: 220px; }
.dest-item { display: flex; flex-direction: column; gap: 2px; margin-bottom: 4px; }
.receipt-grid { display: grid; grid-template-columns: 130px 1fr; gap: 6px 12px; font-size: 13px; margin: 0 0 12px; }
.receipt-grid dt { color: var(--muted); }
.receipt-grid dd { margin: 0; word-break: break-all; }
.tag { display: inline-block; padding: 1px 8px; border-radius: 999px; font-size: 11px; white-space: nowrap; }
.tag-mig { background: #e0edff; color: #1849a9; }
.tag-act { background: #ecfdf3; color: #067647; }
</style>
