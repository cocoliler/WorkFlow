import { useEffect, useRef, useState } from 'react';
import { api } from '../apiClient';
import { SidebarIcon } from '../SidebarIcon';
import { groupActivity, mergeEvents, phases, type EventRow } from './activity-model';
import type { Issue } from './plan';
import { InspectIssues } from './PlanningInspector';
import './inspector.css';

type EventPage = { items: EventRow[]; next_cursor: number; has_more: boolean };
type ContractView = { content_hash?: string; definition?: {
  data_models?: unknown[]; api_endpoints?: unknown[]; status_enums?: unknown[]; module_interfaces?: unknown[] } };
type Progress = { phase: string; completed_packages: string[]; active_units: string[];
  blueprint: { packages: { id: string; name: string }[] } | null; contract?: ContractView | null;
  failure?: { unit: string; message: string } };

export function PlanningActivity({ root, runId, status, progress, error, questions, taskCount, issues }: {
  root: string; runId: string; status: string; progress?: Progress;
  error?: { code: string; message: string }; questions?: string[]; taskCount?: number; issues?: Issue[];
}) {
  const [rows, setRows] = useState<EventRow[]>([]);
  const [fetchError, setFetchError] = useState('');
  const [retry, setRetry] = useState(0);
  const active = status === 'QUEUED' || status === 'RUNNING';
  const cursor = useRef(0);
  useEffect(() => {
    const abort = new AbortController();
    let timer: number | undefined;
    async function refresh() {
      try {
        let more: boolean;
        do {
          const after = cursor.current;
          const page = await api<EventPage>(root + '/planning-runs/' + runId + '/activity?after=' + after,
            undefined, undefined, abort.signal);
          if (abort.signal.aborted) return;
          if (page.has_more && page.next_cursor <= after) throw new Error('规划活动分页未推进，请刷新。');
          cursor.current = page.next_cursor;
          setRows(current => mergeEvents(current, page.items));
          more = page.has_more;
        } while (more && !abort.signal.aborted);
        setFetchError('');
      } catch (cause) {
        if (!abort.signal.aborted) setFetchError(cause instanceof Error ? cause.message : '无法读取规划活动');
      } finally {
        if (active && !abort.signal.aborted) timer = window.setTimeout(refresh, 1500);
      }
    }
    void refresh();
    return () => { abort.abort(); window.clearTimeout(timer); };
  }, [root, runId, active, retry]);

  const packages = progress?.blueprint?.packages ?? [];
  const contract = progress?.contract?.definition;
  const names = Object.fromEntries(packages.map(item => [item.id, item.name]));
  const groups = groupActivity(rows, names);
  const current = active && progress?.phase ? phases[progress.phase] ?? progress.phase
    : status === 'QUEUED' ? '正在排队' : status === 'RUNNING' ? '正在规划' : null;
  return <section className="planning-activity" aria-label="规划活动记录">
    <header><SidebarIcon kind="pulse" /><h3>规划活动</h3>{current && <span role="status">{current}</span>}</header>
    {error && <p role="alert" className="activity-error"><strong>{error.code}</strong> · {error.message}</p>}
    {progress?.failure && <p className="activity-error">{names[progress.failure.unit] ?? phases[progress.failure.unit] ?? progress.failure.unit}
      {' · '}{progress.failure.message}</p>}
    {!!questions?.length && <div className="activity-questions"><strong>需要补充</strong><ul>{questions.map((question, index) =>
      <li key={index}>{question}</li>)}</ul></div>}
    <InspectIssues issues={issues ?? []} />
    {fetchError && <p role="alert">{fetchError} <button type="button" onClick={() => setRetry(value => value + 1)}>刷新活动</button></p>}
    {contract && <div className="activity-artifact"><strong>统一工程契约 · {progress?.contract?.content_hash?.slice(0, 8)}</strong>
      <ul><li>数据表 {contract.data_models?.length ?? 0} 张 · API {contract.api_endpoints?.length ?? 0} 个</li>
        <li>业务状态 {contract.status_enums?.length ?? 0} 组 · 模块接口 {contract.module_interfaces?.length ?? 0} 个</li></ul></div>}
    {!!packages.length && <div className="activity-artifact"><strong>实施骨架 · {packages.length} 个工作包</strong>
      <ul>{packages.map(pack => <li key={pack.id}>{pack.name}
        {progress?.failure?.unit === pack.id ? <span data-tone="error">处理失败</span>
          : progress?.completed_packages.includes(pack.id) ? <span data-tone="done">已校验</span>
          : active && progress?.active_units.includes(pack.id) ? <span data-tone="active">处理中</span> : null}
      </li>)}</ul></div>}
    {taskCount !== undefined && <p className="activity-artifact">{taskCount} 项候选工程任务</p>}
    <ol className="activity-timeline">{groups.map((group, index) => {
      const latest = index === groups.length - 1;
      const tone = group.rows.at(-1)?.tone;
      return <li key={group.key} data-tone={tone}><details open={latest || tone === 'error' || undefined}>
        <summary>{group.title}{group.rows.length > 1 && <span>{group.rows.length} 条事件</span>}</summary>
        <ul>{group.rows.map(row => <li key={row.id} data-tone={row.tone}>{row.label}
          {row.time && <time dateTime={row.time}>{new Date(row.time).toLocaleTimeString('zh-CN', { hour12: false })}</time>}</li>)}</ul>
      </details></li>;
    })}</ol>
    {!groups.length && !fetchError && <p className="muted">暂无可显示的阶段事件。</p>}
  </section>;
}
