import type { Task } from './plan';
import { changedFields, fields, listDelta } from './change-model';

export type TaskDelta = { task_id: string; kind: 'added' | 'removed' | 'updated'; before: Task | null; after: Task | null };
const labels = { added: '新增', removed: '删除', updated: '修改' };

function listValues(task: Task | null, key: keyof Task): string[] | null {
  if (key === 'inputs') return (task?.inputs ?? []).map(input => input.kind === 'spec'
    ? '规格需求 ' + input.requirement_id : input.task_id + ' → ' + input.deliverable_id);
  if (key === 'deliverables') return (task?.deliverables ?? []).map(item => item.id + ' · ' + item.text);
  if (key === 'assumptions') return (task?.assumptions ?? []).map(item =>
    item.id + ' · ' + (item.impact === 'critical' ? '关键假设' : '一般假设') + ' · ' + item.text);
  if (key === 'dependencies' || key === 'acceptance_criteria' || key === 'source_requirement_ids') return task?.[key] ?? [];
  return null;
}

function scalar(task: Task | null, key: keyof Task) {
  if (key === 'estimated_effort') {
    const effort = task?.estimated_effort;
    return effort ? effort.min_hours + '–' + effort.max_hours + ' 小时 · ' + effort.basis : '—';
  }
  return String(task?.[key] ?? '—') || '—';
}

function Values({ title, values, tone }: { title: string; values: string[]; tone: 'before' | 'after' }) {
  return <div className={'diff-values ' + tone}><span>{title}</span><ul>{values.map((value, index) =>
    <li key={index}>{value}</li>)}</ul></div>;
}

export function TaskDiff({ delta, expanded = false }: { delta: TaskDelta; expanded?: boolean }) {
  const { before, after } = delta;
  const task = after ?? before;
  return <details className="semantic-task-diff" open={expanded || undefined}>
    <summary><span data-change={delta.kind}>{labels[delta.kind]}</span> {task?.name ?? delta.task_id}</summary>
    <div className="diff-content"><p className="muted"><code>{delta.task_id}</code>{task && ' · ' + task.assigned_role}</p>
      {changedFields(before, after).map(key => {
        const oldList = listValues(before, key);
        const nextList = listValues(after, key);
        const list = oldList && nextList ? listDelta(oldList, nextList) : null;
        return <section className="change-field" key={key}><h4>{fields[key]}</h4>
          {list && oldList && nextList ? <>
            {!!list.removed.length && <Values title="移除或替换" tone="before" values={list.removed} />}
            {!!list.added.length && <Values title="新增或替换" tone="after" values={list.added} />}
            {list.reordered && <><Values title="原顺序" tone="before" values={oldList} />
              <Values title="新顺序" tone="after" values={nextList} /></>}
            {!list.removed.length && !list.added.length && !list.reordered && <p className="muted">无条目</p>}
          </> : <>
            {before && <Values title="修改前" tone="before" values={[scalar(before, key)]} />}
            {after && <Values title="修改后" tone="after" values={[scalar(after, key)]} />}
          </>}
        </section>;
      })}
      <details className="inspection-advanced"><summary>原始任务 JSON</summary>
        <pre>{JSON.stringify({ before, after }, null, 2)}</pre></details>
    </div>
  </details>;
}
