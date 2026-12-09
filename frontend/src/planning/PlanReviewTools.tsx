import { TaskDiff } from './TaskDiff';
import type { Impact, Task, VersionDiff } from './plan';

const unavailable: Record<string, string> = {
  LATEST_HANDOFF_PENDING: '最新签收规格需要完成工程交接。',
  TEST_BASE_REQUIRES_REAL_PLAN: '存在业务变化时，请使用真实规划版本作为增量基准。',
  MODEL_NOT_CONFIGURED: '真实规划模型尚未配置。',
  SUPERSEDED_BASE: '请选择最新冻结计划作为基准。',
};

export function ImpactSummary({ impact }: { impact: Impact }) {
  return <div className="plan-impact">
    <p>目标签收规格 v{impact.current_spec_revision} · {impact.global_change ? '全局变化 · ' : ''}
      {impact.affected_task_ids.length} 项受影响 · {impact.preserved_task_ids.length} 项保留</p>
    {impact.changed_requirement_ids.length > 0 && <p>变更需求 {impact.changed_requirement_ids.join('、')}</p>}
    {impact.added_requirement_ids.length > 0 && <p>新增需求 {impact.added_requirement_ids.join('、')}</p>}
    {impact.removed_requirement_ids.length > 0 && <p>移除需求 {impact.removed_requirement_ids.join('、')}</p>}
    {impact.affected_module_ids.length > 0 && <p>受影响模块 {impact.affected_module_ids.join('、')}</p>}
    {impact.affected_task_ids.length > 0 && <details><summary>查看影响任务</summary><ul>
      <li>直接影响 {impact.direct_task_ids.join('、') || '无'}</li>
      <li>下游影响 {impact.affected_task_ids.filter(id => !impact.direct_task_ids.includes(id)).join('、') || '无'}</li>
    </ul></details>}
  </div>;
}

export function ReplanImpact({ impact, busy, start, tasks, locate }: {
  impact: Impact; busy: boolean; start(): void; tasks: Task[]; locate(id: string): void;
}) {
  return <section className="panel form-panel" aria-label="变更影响">
    <ImpactSummary impact={impact} />
    {!!impact.affected_task_ids.length && <details><summary>定位受影响任务</summary><ul>{impact.affected_task_ids.map(id => {
      const task = tasks.find(row => row.task_id === id);
      return <li key={id}>{task ? <button className="inspection-link" onClick={() => locate(id)}>{task.name}</button> : <code>{id}</code>}
        {' · '}{impact.direct_task_ids.includes(id) ? '直接影响' : '依赖传播'}</li>;
    })}</ul></details>}
    {!!impact.preserved_task_ids.length && <details><summary>查看保留任务</summary><ul>{impact.preserved_task_ids.map(id =>
      <li key={id}>{tasks.find(row => row.task_id === id)?.name ?? id}</li>)}</ul></details>}
    {impact.replan_available && <button className="primary" disabled={busy} onClick={start}>发起增量规划</button>}
    {impact.replan_unavailable_reason && unavailable[impact.replan_unavailable_reason] &&
      <p role="status">{unavailable[impact.replan_unavailable_reason]}</p>}
  </section>;
}

export function VersionChanges({ diff, acknowledged, confirm }: {
  diff: VersionDiff; acknowledged: boolean; confirm?: (checked: boolean) => void;
}) {
  return <section className="panel form-panel change-preview" aria-label="增量版本差异">
    <details open>
      <summary>增量版本差异 · 基准 v{diff.parent_revision} · {diff.changes.length} 项任务变化</summary>
      <ImpactSummary impact={diff.impact} />
      <p>{diff.unchanged_task_ids.length} 项任务内容保持一致</p>
      {diff.changes.map(delta => <TaskDiff key={delta.task_id} delta={delta} />)}
      {diff.blocking_questions.length > 0 && <ul>{diff.blocking_questions.map((text, index) => <li key={index}>{text}</li>)}</ul>}
    </details>
    {confirm && <label><input type="checkbox" checked={acknowledged}
      onChange={event => confirm(event.target.checked)} /> 已复核此版本差异</label>}
  </section>;
}
