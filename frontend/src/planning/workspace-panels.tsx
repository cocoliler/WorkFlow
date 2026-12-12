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
  const [collapsed, setCollapsed] = useState<string[]>([]);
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
  return <nav className="task-navigator planning-outline" aria-label="实施骨架和任务索引">
    <button className="planning-outline-root" aria-pressed={!activePackage && !selected}
      onClick={() => selectPackage(null)}>实施骨架 <span>{tasks.length}</span></button>
    <input type="search" aria-label="搜索画布任务" placeholder="搜索名称或 ID" value={query}
      onChange={(event) => setQuery(event.target.value)} />
    {!visible.length && <p className="muted">没有匹配的任务</p>}
    {groups.map(({ key, label, scopeId, tasks: group }) => {
      const open = Boolean(term) || !collapsed.includes(key);
      const toggle = () => setCollapsed(rows => rows.includes(key) ? rows.filter(id => id !== key) : [...rows, key]);
      return <section key={key} className="planning-outline-group">
      <div className="planning-outline-row">
        <button className="planning-quiet outline-chevron" aria-label={(open ? '收起 ' : '展开 ') + label}
          aria-expanded={open} disabled={Boolean(term)} onClick={toggle}>{open ? '⌄' : '›'}</button>
        {scopeId ? <button type="button" className="outline-scope" aria-pressed={activePackage === scopeId}
          onClick={() => selectPackage(scopeId)}>{label}<span>{group.length}</span></button>
          : <span className="outline-scope">{label}<span>{group.length}</span></span>}
      </div>
      {open && <ul>{group.map((task) => <li key={task.task_id}>
        <button onClick={() => locate(task.task_id)} aria-pressed={task.task_id === selected}>
          <span title={task.task_id}>{task.name || '未命名任务'}</span>
        </button>
      </li>)}</ul>}
    </section>; })}
  </nav>;
}
