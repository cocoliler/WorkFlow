import { useState } from 'react';
import type { Orchestration, Task } from './plan';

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

export function TaskNavigator({ tasks, result, selected, locate }: {
  tasks: Task[]; result?: Orchestration; selected: string | null; locate(id: string): void;
}) {
  const [query, setQuery] = useState('');
  const term = query.trim().toLocaleLowerCase();
  const visible = tasks.filter(({ task_id, name, assigned_role }) => [task_id, name, assigned_role]
    .some((value) => value.toLocaleLowerCase().includes(term)));
  const groups = new Map<string, Task[]>();
  if (result) {
    const lookup = new Map(visible.map((task) => [task.task_id, task]));
    result.batches.forEach((batch, index) => {
      const matches = batch.flatMap((id) => lookup.has(id) ? [lookup.get(id)!] : []);
      if (matches.length) groups.set('批次 ' + (index + 1), matches);
    });
  } else {
    for (const task of visible) {
      const label = task.stage || '未设置阶段';
      groups.set(label, [...(groups.get(label) ?? []), task]);
    }
  }
  return <aside className="panel task-navigator" aria-label="画布任务索引">
    <div className="panel-title"><h2>任务索引</h2><span className="muted">{tasks.length}</span></div>
    <input type="search" aria-label="搜索画布任务" placeholder="搜索名称或 ID" value={query}
      onChange={(event) => setQuery(event.target.value)} />
    {!visible.length && <p className="muted">没有匹配的任务</p>}
    {[...groups].map(([label, group]) => <details key={label} open>
      <summary>{label} <small>{group.length} 项</small></summary>
      <ul>{group.map((task) => <li key={task.task_id}>
        <button onClick={() => locate(task.task_id)} aria-pressed={task.task_id === selected}>
          <span>{task.name || '未命名任务'}</span><code title={task.task_id}>{task.task_id}</code>
        </button>
      </li>)}</ul>
    </details>)}
  </aside>;
}
