/** 工作台的记录、分页结果与操作回执。 */

export type EntryRow = {
  id: number
  status: string
  pending: boolean
  abnormal: boolean
  [field: string]: string | number | boolean
}

export type ModuleMeta = {
  key: string
  name: string
  entity: string
  desc: string
  fields: string[]
  statuses: string[]
  actions: string[]
  actionTargets: Record<string, string>
  hold?: { action: string; source: string; match_field: string; source_status: string; message: string } | null
  metrics: string[]
}

export type PageResult = {
  items: EntryRow[]
  total: number
  page: number
  size: number
}

export type ActionResult = {
  ok: boolean
  message: string
  entry?: EntryRow | null
  receipt_id?: string | null
  replayed?: boolean
  receipt?: ActionReceipt | null
}

export type ActionReceipt = {
  receipt_id: string
  entry?: string
  module?: string
  entry_id?: number | null
  natural_key?: string | null
  action?: string
  state?: string
  apply_count?: number
  delivery_count?: number
  destination?: string | null
  forwarded_to?: string | null
  first_seen_at?: string
  last_seen_at?: string
  consumed_by?: string | null
  result?: { ok?: boolean; message?: string; entry?: EntryRow | null }
  review?: RiskReviewEvent | null
}

export type RiskReviewEvent = {
  id?: number
  seq: number
  risk_id: number
  plot_number?: string | null
  receipt_id: string
  action?: string
  result_level?: string | null
  reviewer?: string | null
  opinion?: string | null
  source_entry?: string
  created_at?: string
}

export type MigrationStatus = {
  phase: 'legacy' | 'staging' | 'new' | 'rolled_back' | string
  active_entry: 'old' | 'new' | string
  entry_mode?: string
  effective_entry?: 'old' | 'new' | string
  generations?: Record<string, 'v1-json' | 'v2-row' | string>
  batch_id?: string | null
  switch_token?: string | null
  snapshot_at?: string | null
  committed_at?: string | null
  aborted_at?: string | null
  abort_reason?: string | null
  updated_at?: string
  counts?: {
    legacy_json?: Record<string, number>
    v2_rows?: Record<string, number>
    migration_receipts?: Record<string, number>
    action_receipts?: number
    risk_reviews?: number
  }
}

export type MigrationTrace = {
  query: { plot_number?: string | null; risk_id?: number | null; receipt_id?: string | null }
  phase: string
  active_entry: string
  authoritative_backend: 'legacy_json' | 'v2_row' | string
  remark_semantics?: Record<string, {
    missing_remark_ids: number[]
    empty_remark_ids: number[]
    old_accessor_reads_empty: boolean
    v2_matches_old_accessor: boolean
  }>
  plot: { legacy: EntryRow | null; v2: EntryRow | null; migration_receipt: MigrationReceipt | null }
  risk_records: Array<{
    risk_id: number
    plot_number_legacy?: string
    plot_number_v2?: string | null
    legacy_row: EntryRow
    v2_row: EntryRow | null
    migration_receipt: MigrationReceipt | null
    reviews: RiskReviewEvent[]
    action_receipts: ActionReceipt[]
    state_consistent: boolean
  }>
  receipt: ActionReceipt | null
  verification: {
    plot_migrated_with_receipt: boolean
    risk_migrated_with_receipt: boolean
    associations_preserved: boolean
    remark_semantics_preserved: boolean
    review_destinations: Array<{
      receipt_id: string
      action: string
      apply_count: number
      delivery_count: number
      first_landing: string | null
      forwarded_to: string | null
      current_authoritative: string
      traceable: boolean
    }>
    same_old_receipt_consumed_once: boolean
    no_dual_effective_rating: boolean
  }
}

export type MigrationReceipt = {
  receipt_id: string
  batch_id: string
  kind: 'plot' | 'risk' | 'batch' | 'switch' | string
  module?: string | null
  source_id?: number | null
  natural_key?: string | null
  target_table?: string | null
  target_id?: number | null
  source_checksum?: string | null
  remark_key_present?: number | null
  status: string
  detail?: string | null
  created_at?: string
  verified_at?: string | null
}

export type OverviewResult = {
  cards: { label: string; value: number }[]
  modules: { name: string; created: number; pending: number; abnormal: number }[]
}
