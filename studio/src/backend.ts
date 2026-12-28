import type {BackendMeta, BackendReport, Live, ModuleRun, NativeCatalog, NativeLibrary, NativePreset, Replay} from './model'

export const MODULE_ORDER = ['core', 'command', 'combat', 'research', 'economy', 'ai'] as const

const SOURCE_LABELS: Record<NativeLibrary['sourceStatus'], string> = {
  matched: '源码匹配',
  unconfigured: '未配置 Rust 库',
  missing: '库文件缺失',
  mismatch: '源码版本不匹配',
  drifted: '启动后库文件已变更',
  invalid: '库校验未通过',
}

const MODULE_STATUS_LABELS: Record<ModuleRun['status'], string> = {
  active: '已调用 Rust',
  active_with_fallback: 'Rust · 含 Python 回退',
  enabled_unused: '已启用 · 未调用',
  disabled: 'Python（未启用）',
}

export function sourceStatusLabel(lib?: NativeLibrary | null): string {
  if (!lib) return '未记录'
  return SOURCE_LABELS[lib.sourceStatus] || lib.sourceStatus
}

export function moduleStatusLabel(row: ModuleRun): string {
  return MODULE_STATUS_LABELS[row.status] || row.status
}

export function summarizeCounts(counts?: Record<string, number> | null): string {
  if (!counts) return '0'
  const items = Object.entries(counts).filter(([, v]) => v > 0)
  return items.length ? items.map(([k, v]) => `${k} ${v}`).join(' · ') : '0'
}

/** Admin-configured presets are selectable only when a verified source-matched library is active. */
export function selectablePresets(native?: NativeCatalog | null): NativePreset[] {
  if (!native || !native.available || native.library.sourceStatus !== 'matched' || native.library.problems.length > 0) {
    return []
  }
  return native.presets
}

export function hasRustChoices(native?: NativeCatalog | null): boolean {
  return selectablePresets(native).some(p => p.modules.length > 0)
}

export type BackendView = {
  origin: 'live' | 'replay' | 'legacy'
  redacted: boolean
  redactionReason: string
  report: BackendReport | null
  meta: BackendMeta | null
}

const DEFAULT_SEAT_REDACTION_REASON =
  '坐席战争迷雾视角仅显示静态后端配置与库身份，不暴露全局调用、回退或命令类别统计；切换全图视角或查看离线回放可见完整合计。'

export function isSeatRedacted(live: Live | null): boolean {
  if (!live) return false
  return live.seat !== null || Boolean(live.backend?.statsRedacted) || live.backend?.scope === 'seat'
}

export function resolveBackendView(live: Live | null, record: Replay | null): BackendView {
  if (record) {
    const report = record.summary?.backend ?? null
    const meta = record.meta?.backend ?? null
    return {origin: report || meta ? 'replay' : 'legacy', redacted: false, redactionReason: '', report, meta}
  }
  const raw = live?.backend ?? null
  const meta = live?.meta?.backend ?? raw
  if (isSeatRedacted(live)) {
    return {
      origin: 'live',
      redacted: true,
      redactionReason: raw?.redactionReason || DEFAULT_SEAT_REDACTION_REASON,
      report: null,
      meta,
    }
  }
  return {origin: 'live', redacted: false, redactionReason: '', report: raw, meta}
}

export function activePresetLabel(native: NativeCatalog | null | undefined, selected: string): string {
  const preset = native?.presets?.find(p => p.id === selected)
  return preset ? preset.label : '纯 Python（默认）'
}
