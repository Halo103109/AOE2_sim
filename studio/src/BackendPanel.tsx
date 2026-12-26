import React from 'react'
import {Cpu} from 'lucide-react'
import {Pick} from './forms'
import {Live, NativeCatalog, Replay} from './model'
import {
  MODULE_ORDER,
  hasRustChoices,
  moduleStatusLabel,
  resolveBackendView,
  selectablePresets,
  sourceStatusLabel,
  summarizeCounts,
} from './backend'

export function BackendPicker({native, selected, disabled, onSelect}:{
  native?: NativeCatalog; selected: string; disabled: boolean; onSelect: (id: string) => void
}){
  const presets = selectablePresets(native)
  const canPickRust = hasRustChoices(native)
  const lib = native?.library
  const current = presets.find(p => p.id === selected) || presets[0]
  return <section className="backendCard" data-testid="backendConfig">
    <div className="backendHead">
      <span><Cpu size={14}/>执行后端</span>
      <span className={'backendBadge ' + (canPickRust ? 'ok' : lib?.problems?.length ? 'bad' : 'py')}>
        {canPickRust ? sourceStatusLabel(lib) : lib?.problems?.length ? sourceStatusLabel(lib) : '纯 Python'}
      </span>
    </div>
    {canPickRust ? <>
      <Pick label="执行后端组合" value={current.id} disabled={disabled}
        options={Object.fromEntries(presets.map(p => [p.id, p.label]))}
        onChange={onSelect}/>
      <small>
        {current.modules.length
          ? '本局将启用模块：' + current.modules.join('、')
          : '默认纯 Python 执行，不调用 Rust 模块。'}
      </small>
      {lib && <small>
        库 {lib.crate || '?'}/{lib.profile || '?'}/{lib.target || '?'} · 源 {lib.source || '无'} · SHA {lib.sha256 ? lib.sha256.slice(0, 12) : '无'}
      </small>}
    </> : <>
      <div className="infoRow"><span>当前可用</span><b>纯 Python（默认）</b></div>
      <small>{native?.reason || '启动时未配置可信 Rust 动态库，仅可使用 Python 后端。'}</small>
      {lib?.problems?.map((problem, idx) => <p className="warn" key={idx}>{problem}</p>)}
    </>}
  </section>
}

export function BackendPanel({live, record}:{live: Live | null; record: Replay | null}){
  const view = resolveBackendView(live, record)
  const report = view.report
  const meta = view.meta || report
  const lib = report?.library || meta?.library
  if (view.origin === 'legacy') {
    return <>
      <div className="infoRow"><span>执行后端</span><b>未记录（旧回放）</b></div>
      <small className="hint">此回放早于多后端记录版本，按纯 Python 兼容回放。</small>
    </>
  }
  const enabledList = report ? report.enabled : (meta?.enabled ?? [])
  const enabledCount = enabledList.length
  const calledCount = report?.called?.length ?? 0
  const summaryTitle = view.redacted
    ? '后端配置与库身份 · 坐席视角'
    : !enabledCount
      ? '后端执行统计 · 纯 Python'
      : `后端执行统计 · 已调用 ${calledCount}/${enabledCount} 组`
  return <>
    <div className="infoRow">
      <span>执行后端</span>
      <b>{(meta?.label || '纯 Python（默认）') + (view.origin === 'replay' ? ' · 回放记录' : '')}</b>
    </div>
    {view.redacted ? (
      <div className="infoRow">
        <span>已启用模块</span>
        <b>{enabledCount ? enabledList.join('、') : '纯 Python'}</b>
      </div>
    ) : (
      <div className="infoRow">
        <span>实际执行</span>
        <b>{report ? (report.activeBackend === 'rust' ? `Rust（${calledCount} 组已进入）` : enabledCount ? 'Python（已启用组尚未触发）' : 'Python') : 'Python'}</b>
      </div>
    )}
    <div className="infoRow">
      <span>库源码状态</span>
      <b>{sourceStatusLabel(lib)}</b>
    </div>
    <details className="reference" data-testid="backendStats">
      <summary>{summaryTitle}</summary>
      {lib && <>
        <div className="infoRow"><span>源码匹配</span><b>{sourceStatusLabel(lib)}</b></div>
        {lib.sha256 && <div className="infoRow"><span>库 SHA-256</span><b title={lib.sha256}>{lib.sha256.slice(0, 12)}</b></div>}
        {(lib.crate || lib.profile || lib.target) && <div className="infoRow"><span>库构建</span><b>{[lib.crate, lib.profile, lib.target].filter(Boolean).join(' / ')}</b></div>}
        {lib.source && <div className="infoRow"><span>源码标识</span><b>{lib.source}{lib.expectedSource && lib.source !== lib.expectedSource ? ' ≠ ' + lib.expectedSource : ''}</b></div>}
        {lib.compiler && <div className="infoRow"><span>编译器</span><b>{lib.compiler}</b></div>}
        {lib.problems.map((p, i) => <p className="warn" key={i}>{p}</p>)}
      </>}
      {view.redacted ? (
        <p className="hint" data-testid="backendSeatNotice">{view.redactionReason}</p>
      ) : (
        report?.modules && <div className="moduleList">
          {MODULE_ORDER.map(name => {
            const row = report.modules?.[name]
            if (!row) return null
            return <div className={'moduleRow ' + row.status} key={name} data-module={name}>
              <div><b>{name}</b><span>{moduleStatusLabel(row)}</span></div>
              {row.enabled && <>
                <small>调用 {row.callsTotal}（{summarizeCounts(row.calls)}） · 完成 {row.completedTotal}（{summarizeCounts(row.completed)}）</small>
                {row.fallbackTotal > 0 && <small>回退 {row.fallbackTotal}（{summarizeCounts(row.fallback)}）</small>}
              </>}
              {row.reason && <small className="reason">{row.reason}</small>}
            </div>
          })}
        </div>
      )}
    </details>
  </>
}
