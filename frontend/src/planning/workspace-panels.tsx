import { useState } from 'react';
import type { Orchestration, Task, WorkPackage } from './plan';

export function BatchPanel({ result, tasks, select }: {
  result: Orchestration; tasks: Task[]; select?(id: string): void;
}) {
  const taskNames = new Map(tasks.map(({ task_id, name }) => [task_id, name || task_id]));
  return <details className="orchestration" aria-label="编排结果">
    <summary>并行批次 <span>{result.batches.length} 批 · {result.edges.length} 条依赖</span></summary>
    <ol className="batch-cards">
      {result.batches.map((batch, index) => <li key={index} data-tone={index % 4}>
        <span className="batch-title">批次 {index + 1}<small>{batch.length} 项任务</small></span>
        <ul>{batch.map((id) => <li key={id}>{select
          ? <button className="batch-task" onClick={() => select(id)}>{taskNames.get(id) ?? id}</button>
          : <span>{taskNames.get(id) ?? id}</span>}</li>)}</ul>
      </li>)}
    </ol>
  </details>;
}

export function TaskNavigator({ tasks, packages, selected, activePackage, locate, selectPackage }: {
  tasks: Task[]; packages: WorkPackage[]; selected: string | null; activePackage: string | null;
  locate(id: string): void; selectPackage(id: string | null): void;
}) {
  const [query, setQuery] = useState('');
  const term = query.trim().toLocaleLowerCase();
  const visible = tasks.filter(({ task_id, name, assigned_role }) => [task_id, name, assigned_role]
    .some((value) => value.toLocaleLowerCase().includes(term)));
  const assigned = new Set(packages.flatMap(item => item.task_ids));
  const outside = visible.filter(task => !assigned.has(task.task_id));
  const groups = packages.map(item => ({
    key: item.id, label: item.name, scopeId: item.id as string | null,
    tasks: visible.filter(task => item.task_ids.includes(task.task_id)),
  })).filter(item => item.tasks.length || !term);
  if (outside.length) groups.push({ key: 'unassigned', label: packages.length ? '未分配工作包' : '全部任务',
                                   scopeId: null, tasks: outside });
  return <details className="panel task-navigator" aria-label="实施骨架和任务索引" open>
    <summary>实施骨架 <span className="muted">{tasks.length} 项任务</span></summary>
    <input type="search" aria-label="搜索画布任务" placeholder="搜索名称或 ID" value={query}
      onChange={(event) => setQuery(event.target.value)} />
    {!visible.length && <p className="muted">没有匹配的任务</p>}
    {activePackage && <button type="button" className="link" onClick={() => selectPackage(null)}>返回全部任务</button>}
    {groups.map(({ key, label, scopeId, tasks: group }) => <details key={key} open>
      <summary>{label} <small>{group.length} 项</small></summary>
      {scopeId && <button type="button" aria-pressed={activePackage === scopeId}
        onClick={() => selectPackage(scopeId)}>查看工作包</button>}
      <ul>{group.map((task) => <li key={task.task_id}>
        <button onClick={() => locate(task.task_id)} aria-pressed={task.task_id === selected}>
          <span>{task.name || '未命名任务'}</span><code title={task.task_id}>{task.task_id}</code>
        </button>
      </li>)}</ul>
    </details>)}
  </details>;
}
