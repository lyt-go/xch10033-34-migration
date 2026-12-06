/** 迁移切换台与跨版本回执回查接口封装。 */
import { request } from './client'
import type {
  ActionReceipt,
  ActionResult,
  MigrationReceipt,
  MigrationStatus,
  MigrationTrace,
  RiskReviewEvent,
} from '@/data/types'

async function json<T>(path: string, init?: RequestInit): Promise<T> {
  const response = await request(path, init)
  const text = await response.text()
  const data = text ? (JSON.parse(text) as T) : ({} as T)
  if (!response.ok) {
    const detail = (data as { detail?: string }).detail ?? `接口返回 ${response.status}`
    throw new Error(detail)
  }
  return data
}

function post<T>(path: string, body?: Record<string, unknown>): Promise<T> {
  return json<T>(path, { method: 'POST', body: JSON.stringify(body ?? {}) })
}

export function getMigrationStatus(): Promise<MigrationStatus> {
  return json<MigrationStatus>('/api/migration/status')
}

export function runSnapshot(batchId?: string): Promise<{
  ok: boolean
  stage: string
  batch_id: string
  switch_token: string
  snapshot_at: string
  copied: Record<string, Array<{ id: number; receipt_id: string; checksum: string }>>
  message: string
}> {
  return post('/api/migration/snapshot', batchId ? { batch_id: batchId } : {})
}

export function commitSwitch(switchToken?: string): Promise<{
  ok: boolean
  stage: string
  batch_id: string
  committed_at: string
  copied_rows: Record<string, number>
  forwarded_receipts: Array<{ receipt_id: string; module: string; entry_id: number; forwarded_to: string }>
  message: string
}> {
  return post('/api/migration/commit', switchToken ? { switch_token: switchToken } : {})
}

export function abortSwitch(payload: {
  reason?: string
  switch_token?: string
  mode?: 'abort' | 'rollback'
}): Promise<{ ok: boolean; stage: string; changed?: boolean; message: string; status: MigrationStatus }> {
  return post('/api/migration/abort', { mode: 'rollback', ...payload })
}

export function getTrace(params: { plot?: string; riskId?: number; receiptId?: string }): Promise<MigrationTrace> {
  const query = new URLSearchParams()
  if (params.plot) query.set('plot', params.plot)
  if (params.riskId !== undefined) query.set('risk_id', String(params.riskId))
  if (params.receiptId) query.set('receipt_id', params.receiptId)
  const suffix = query.toString() ? `?${query.toString()}` : ''
  return json<MigrationTrace>(`/api/migration/trace${suffix}`)
}

export function getReceipt(receiptId: string): Promise<{ receipt: ActionReceipt; reviews: RiskReviewEvent[] }> {
  return json(`/api/receipts/${encodeURIComponent(receiptId)}`)
}

export function redeliverReceipt(receiptId: string): Promise<ActionResult> {
  return post<ActionResult>(`/api/receipts/${encodeURIComponent(receiptId)}/redeliver`)
}

export function listMigrationReceipts(): Promise<{
  migration_receipts: MigrationReceipt[]
  action_receipts: ActionReceipt[]
}> {
  return json('/api/migration/receipts?limit=200')
}

/** 带回执号的业务动作：旧页面用它把同一次复核的回执贯穿两个版本。 */
export function runActionWithReceipt(
  moduleKey: string,
  entryId: number,
  action: string,
  receiptId: string,
  extra: { reviewer?: string; reviewResult?: string; opinion?: string; remark?: string } = {},
): Promise<ActionResult> {
  return json<ActionResult>(`/api/${moduleKey}/${entryId}/actions`, {
    method: 'POST',
    body: JSON.stringify({ action, receipt_id: receiptId, ...extra }),
  })
}

export function newReceiptId(prefix = 'RCP'): string {
  const rand = Math.random().toString(36).slice(2, 8)
  return `${prefix}-${Date.now().toString(36).toUpperCase()}-${rand.toUpperCase()}`
}
