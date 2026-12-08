import { useEffect, useMemo, useState, type ReactNode } from 'react';
import { api } from '../apiClient';
import { SidebarIcon } from '../SidebarIcon';
import { EngineeringPackagePanel } from './EngineeringPackagePanel';
import { ReplanImpact, VersionChanges } from './PlanReviewTools';
import { TaskDiff } from './TaskDiff';
import { WorkspaceDialog } from './WorkspaceDialog';
import { compareTasks } from './change-model';
import { coverageLabel, diagnosticTasks, requirementLinks, versionTitle } from './review-model';
import type { Draft, Frozen, Impact, Issue, LayeredValidation, Spec, Task, VersionDiff, WorkPackage } from './plan';
import './review-center.css';

export type ReviewTab = 'checks' | 'trace' | 'versions' | 'changes' | 'delivery';

export function useReviewValidation(open: boolean, route: string, revision: number, source: string, head: number) {
  const [refresh, setRefresh] = useState(0);
  const [loaded, setLoaded] = useState<{ key: string; value?: LayeredValidation; error?: string }>();
  const key = [route, revision, source, head, refresh].join('|');
  useEffect(() => {
    if (!open || !route) return;
    let current = true;
    const controller = new AbortController();
    void api<LayeredValidation>(route + '/validation', undefined, undefined, controller.signal)
      .then(value => { if (current) setLoaded({ key, value }); })
      .catch(cause => { if (current) setLoaded({ key, error: cause instanceof Error ? cause.message : '无法读取校验' }); });
    return () => { current = false; controller.abort(); };
  }, [key, open, route]);
  return { validation: loaded?.key === key ? loaded.value : undefined,
    validationError: loaded?.key === key ? loaded.error : undefined, recheck: () => setRefresh(count => count + 1) };
}

const layers = {
  structure: ['结构校验', '任务标识、依赖拓扑与工程工作流结构。'],
  engineering_semantics: ['工程语义审核', '程序规则核对需求覆盖、任务范围与验收描述。'],
  engineering_contract: ['工程契约校验', '检查产物引用、输入输出契约与资源声明。'],
  delivery: ['交付就绪校验', '检查签收来源、人工确认以及执行能力绑定状态。'],
} as const;
const statuses = { blocked: '阻断', pending: '待处理', warnings: '有警告', passed: '通过' };

function Findings({ issues, tasks, locate }: { issues: Issue[]; tasks: Task[]; locate(id: string, issue: Issue): void }) {
  const ordered = [...issues].sort((a, b) => (a.severity === 'error' ? 0 : a.severity === 'warning' ? 1 : 2) -
    (b.severity === 'error' ? 0 : b.severity === 'warning' ? 1 : 2));
  return <ul className="review-findings">{ordered.map((issue, index) => {
    const targets = diagnosticTasks(issue, tasks);
    return <li key={index} data-status={issue.severity ?? 'pending'}>
      <strong>{issue.message}</strong>
      <div className="muted">{issue.code && <code>{issue.code}</code>}{issue.path && <code>{issue.path}</code>}</div>
      {targets.length ? <div className="review-actions">{targets.map(id =>
        <button key={id} type="button" className="inspection-link" onClick={() => locate(id, issue)}>
          定位 {tasks.find(task => task.task_id === id)?.name ?? id}</button>)}</div>
        : <span className="muted">{issue.path ? '诊断范围见路径' : '版本级诊断'}</span>}
    </li>;
  })}</ul>;
}

function Checks({ validation, error, retry, tasks, locate }: {
  validation?: LayeredValidation; error?: string; retry(): void; tasks: Task[]; locate(id: string, issue: Issue): void;
}) {
  return <section aria-label="四层校验" className="review-stack">
    <div className="review-section-title"><h3>四层校验</h3><button onClick={retry}>重新检查</button></div>
    <p className="muted">下列结果来自服务端确定性规则。独立模型审核在当前接口中无结果。</p>
    {!validation && <p role={error ? 'alert' : 'status'}>{error || '正在读取当前版本的校验…'}</p>}
    {validation && <div className="review-check-list">{[...validation.layers].sort((a, b) => Number(b.status === 'blocked') - Number(a.status === 'blocked'))
      .map(layer => <details className="review-check" key={layer.id} open={layer.status === 'blocked' || undefined}>
        <summary><span><SidebarIcon kind={layer.status === 'passed' ? 'check' : layer.status === 'blocked' ? 'alert' : 'clock'} />
          {layers[layer.id][0]}</span><span data-status={layer.status}>{statuses[layer.status]}{layer.issues.length > 0 && ' · ' + layer.issues.length}</span></summary>
        <p className="muted">{layers[layer.id][1]}</p>
        {!!layer.issues.length && <Findings issues={layer.issues} tasks={tasks} locate={locate} />}
      </details>)}</div>}
  </section>;
}

export function RequirementTrace({ spec, tasks, packages, coverage, trace, locate }: {
  spec?: Spec; tasks: Task[]; packages: WorkPackage[]; coverage: Draft['derivation']['validation_report']['coverage'];
  trace(id: string): void; locate(id: string): void;
}) {
  const [query, setQuery] = useState('');
  const [filter, setFilter] = useState<'all' | 'uncovered' | 'covered'>('all');
  const list = useMemo(() => (spec?.content.requirements ?? []).map(requirement =>
    ({ requirement, ...requirementLinks(requirement.id, tasks, packages) })), [spec, tasks, packages]);
  if (!spec) return <p>当前版本的签收规格详情不可用。</p>;
  const term = query.trim().toLowerCase();
  const rows = list.filter(row => {
    const { id, text } = row.requirement;
    const status = coverageLabel(id, coverage);
    return (filter === 'all' || (filter === 'uncovered' ? status === '未覆盖' : status === '规划覆盖检查通过')) &&
      [id, text, ...row.tasks.map(task => task.name), ...row.packages.map(pack => pack.name)].some(value => value.toLowerCase().includes(term));
  });
  return <section aria-label="需求追踪" className="review-stack">
    <div className="review-filter"><input type="search" aria-label="搜索需求" placeholder="需求 ID、正文或任务" value={query}
      onChange={event => setQuery(event.target.value)} /><select aria-label="覆盖筛选" value={filter} onChange={event => setFilter(event.target.value as typeof filter)}>
      <option value="all">全部覆盖状态</option><option value="uncovered">未覆盖</option><option value="covered">覆盖检查通过</option>
    </select></div>
    <p className="muted">覆盖结论来自规划校验。单项审核结论及执行验收状态由各自来源提供。</p>
    {!rows.length && <p>没有符合条件的需求。</p>}
    {rows.map(({ requirement, tasks: related, packages: work }) => <details className="review-check" key={requirement.id}
      open={coverage.uncovered_ids.includes(requirement.id) || undefined}>
      <summary><span><code>{requirement.id}</code> <span className="trace-title">{requirement.text}</span></span>
        <span data-status={coverage.uncovered_ids.includes(requirement.id) ? 'blocked' : 'default'}>{coverageLabel(requirement.id, coverage)}</span></summary>
      <p>{requirement.text}</p>
      <button className="inspection-link" onClick={() => trace(requirement.id)}>查看签收设计来源</button>
      {work.length > 0 && <p>关联工作包 · {work.map(pack => pack.name).join('、')}</p>}
      <h4>需求验收条件</h4><ul>{requirement.acceptance_criteria.map((value, index) => <li key={index}>{value}</li>)}</ul>
      {related.length ? related.map(task => <section key={task.task_id} className="trace-task">
        <button className="inspection-link" onClick={() => locate(task.task_id)}>{task.name}</button>
        <p>交付物 · {task.deliverables.map(row => row.id + ' ' + row.text).join('、') || '无声明产物'}</p>
        {task.acceptance_criteria.length > 0 && <ul>{task.acceptance_criteria.map((value, index) => <li key={index}>{value}</li>)}</ul>}
      </section>) : <p className="muted">暂无关联任务</p>}
    </details>)}
  </section>;
}

function History({ drafts, plans, specs, current, busy, select, derive, compare }: {
  drafts: Draft[]; plans: Frozen[]; specs: Spec[]; current: string; busy: boolean; select(id: string): void;
  derive(): void; compare(id: string): void;
}) {
  const versions = [...drafts.filter(row => !row.frozen_plan_id), ...plans];
  const latestSpec = specs.at(-1);
  return <section className="review-stack" aria-label="版本历史">
    <p className="muted">包括当前项目的草稿和已冻结版本。</p>
    <ul className="review-version-list">{versions.map(row => {
      const draft = 'frozen_plan_id' in row;
      const source = specs.find(spec => spec.id === row.spec_revision_id);
      const parentId = row.parent_plan_id ?? (draft ? row.incremental?.parent_plan_id : row.incremental_review?.parent_plan_id);
      const parent = plans.find(plan => plan.id === parentId);
      const newer = !draft && plans.find(plan => plan.mode === row.mode && plan.revision > row.revision);
      return <li key={row.id} data-current={row.id === current}>
        <div><strong>{versionTitle(row)}</strong><span>{row.mode === 'TEST' ? '样例' : '真实规划'}{row.id === current && ' · 当前'}
          {!draft && ' · 只读'}{latestSpec && row.spec_revision_id !== latestSpec.id && ' · 来源过期'}{newer && ' · 已有新版'}</span></div>
        <small>{source ? '签收规格 v' + source.revision : row.spec_revision_id}
          {row.updated_at && ' · 更新 ' + new Date(row.updated_at).toLocaleString('zh-CN')}
          {row.created_at && ' · 创建 ' + new Date(row.created_at).toLocaleString('zh-CN')}</small>
        {parentId && <small>父版本 · {parent ? versionTitle(parent) : parentId}</small>}
        <div className="review-actions">
          {row.id !== current && <><button onClick={() => select(row.id)} disabled={busy}>浏览版本</button>
            <button onClick={() => compare(row.id)} disabled={busy}>与当前对比</button></>}
          {row.id === current && !draft && <button onClick={derive} disabled={busy || Boolean(latestSpec && row.spec_revision_id !== latestSpec.id)}>派生草稿</button>}
        </div>
      </li>;
    })}</ul>
  </section>;
}

export function PlanningReviewCenter({ open, tab, setTab, close, item, draft, frozen, spec, specs, latest,
                                       packages, route, plans, drafts, validation, validationError, recheck, busy, error,
                                       reasons, freeze, reloadVersion, gates, trace, locate, focus, selectVersion, derive, impact, readImpact,
                                       queueReplan, diff, diffError, acknowledged, confirm, compareId, setCompare, highlight }: {
  open: boolean; tab: ReviewTab; setTab(tab: ReviewTab): void; close(): void;
  item: Draft | Frozen; draft?: Draft; frozen?: Frozen; spec?: Spec; specs: Spec[]; latest?: Spec;
  packages: WorkPackage[]; route: string; plans: Frozen[]; drafts: Draft[];
  validation?: LayeredValidation; validationError?: string; recheck(): void; busy: boolean; error: string;
  reasons: string[]; freeze(): void; reloadVersion(): void; gates: ReactNode; trace(id: string): void; locate(id: string): void; focus(id: string, issue: Issue): void;
  selectVersion(id: string): void; derive(): void; impact: Impact | null; readImpact(): void; queueReplan(): void;
  diff: VersionDiff | null; diffError: string; acknowledged: boolean; confirm?(checked: boolean): void;
  compareId: string | null; setCompare(id: string | null): void;
  highlight(id: string, changes: Record<string, 'added' | 'updated'>, deleted: { id: string; name: string }[]): void;
}) {
  const tasks = item.proposal.tasks;
  const report = item.derivation.validation_report;
  const base = [...drafts, ...plans].find(row => row.id === compareId && row.id !== item.id);
  const comparison = base ? compareTasks(base.proposal.tasks, tasks) : null;
  const changes = comparison ?? diff?.changes;
  const tabs: { id: ReviewTab; label: string }[] = [
    { id: 'checks', label: '审核' }, { id: 'trace', label: '需求追踪' }, { id: 'versions', label: '版本历史' },
    { id: 'changes', label: '版本差异' }, ...(frozen ? [{ id: 'delivery' as const, label: '工程交付' }] : []),
  ];
  return <WorkspaceDialog title="规划审核中心" className="planning-review-drawer" open={open} close={close}>
    <div className="review-center">
      <header className="review-summary">
        <div><strong>{versionTitle(item)}</strong><span> {frozen ? '· 只读' : '· 审核中'}</span></div>
        <p>{spec ? '签收规格 v' + spec.revision : '来源规格 ' + item.spec_revision_id} · {tasks.length} 项任务 · {packages.length} 个工作包</p>
        <p>{report.coverage.covered_ids.length} 项覆盖 · {report.coverage.uncovered_ids.length} 项未覆盖
          {latest && latest.id !== item.spec_revision_id && <strong data-status="blocked"> · 来源规格已更新至 v{latest.revision}</strong>}</p>
      </header>
      <nav className="inspection-tabs review-tabs" aria-label="审核中心视图">{tabs.map(entry =>
        <button type="button" key={entry.id} aria-pressed={entry.id === tab} onClick={() => setTab(entry.id)}>{entry.label}</button>)}</nav>
      {error && <div className="review-stack"><p role="alert" className="review-error">{error}</p>
        <button disabled={busy} onClick={reloadVersion}>重新读取版本</button></div>}
      {tab === 'checks' && <>
        <Checks validation={validation} error={validationError} retry={recheck} tasks={tasks} locate={focus} />
        {gates}
        {draft && <section className="review-freeze">
          <h3>冻结条件</h3>
          {reasons.length ? <ul>{reasons.map(reason => <li key={reason}>{reason}</li>)}</ul>
            : <p>当前版本满足冻结前置条件。提交后由服务端复核。</p>}
          <button className="primary" disabled={busy || !!reasons.length} onClick={freeze}>冻结当前版本</button>
        </section>}
      </>}
      {tab === 'trace' && <RequirementTrace key={item.id} spec={spec} tasks={tasks} packages={packages} coverage={report.coverage} trace={trace} locate={locate} />}
      {tab === 'versions' && <History drafts={drafts} plans={plans} specs={specs} current={item.id} busy={busy}
        select={selectVersion} derive={derive} compare={id => { setCompare(id); setTab('changes'); }} />}
      {tab === 'changes' && <section className="review-stack" aria-label="版本差异">
        {frozen && <><button disabled={busy} onClick={readImpact}>{impact ? '刷新变更影响' : '查看变更影响'}</button>
          {impact && <ReplanImpact impact={impact} busy={busy} start={queueReplan} tasks={tasks} locate={locate} />}</>}
        {base && comparison && <>
          <div className="review-section-title"><h3>{versionTitle(base)} → {versionTitle(item)}</h3>
            <button onClick={() => setCompare(null)}>退出对比</button></div>
          <p>{comparison.length} 项任务变化</p>
          {comparison.map(row => <TaskDiff key={row.task_id} delta={row} />)}
        </>}
        {!base && diff && <VersionChanges key={diff.diff_hash} diff={diff} acknowledged={acknowledged} confirm={confirm} />}
        {!base && !diff && <p role={diffError ? 'alert' : undefined}>{diffError || '通过版本历史选择对比基准，或打开已有增量版本。'}</p>}
        {!!changes?.length && <button onClick={() => highlight(item.id,
          Object.fromEntries(changes.flatMap(change => change.kind === 'removed' ? [] : [[change.task_id, change.kind]])),
          changes.flatMap(change => change.kind === 'removed' ? [{ id: change.task_id, name: change.before?.name ?? change.task_id }] : []))}>
          在画布高亮版本差异</button>}
      </section>}
      {tab === 'delivery' && frozen && <EngineeringPackagePanel key={frozen.id} route={route} locate={locate} trace={trace} />}
    </div>
  </WorkspaceDialog>;
}
