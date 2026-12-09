import { useState, type ReactNode } from 'react';
import { InspectorRegion } from '../InspectorPanel';
import { SidebarIcon } from '../SidebarIcon';
import type { Issue, Spec, Task, WorkPackage } from './plan';
import './inspector.css';

export type RelationInspection = {
  id: string;
  kind: string;
  source: { id: string; name: string; port?: string; taskId?: string };
  target: { id: string; name: string; port?: string; taskId?: string };
  artifacts?: { output: string; input: string }[];
  boundary?: { source: string; target: string }[];
  issues?: Issue[];
  locateNode?(id: string): void;
};

export function PlanningInspector({ kind, title, subtitle, resize, close, actions, children }: {
  kind: string; title: string; subtitle?: ReactNode; resize?: ReactNode; close(): void;
  actions?: ReactNode; children: ReactNode;
}) {
  return <InspectorRegion label="规划检查器" resize={resize}>
    <section className="planning-inspector">
      <header className="inspection-header">
        <div className="inspection-heading"><span className="inspection-kind"><SidebarIcon kind={kind === '工作包' ? 'package' : kind.includes('依赖') ? 'workflow' : kind === '校验诊断' ? 'alert' : 'file'} />{kind}</span>
          <h2>{title}</h2>{subtitle && <div className="inspection-subtitle">{subtitle}</div>}
        </div>
        <div className="inspection-actions">{actions}<button type="button" aria-label="关闭检查器" title="关闭检查器"
          onClick={close}><SidebarIcon kind="close" /></button></div>
      </header>
      <div className="inspection-body">{children}</div>
    </section>
  </InspectorRegion>;
}

function Section({ title, children }: { title: string; children: ReactNode }) {
  return <section className="inspection-section"><h3>{title}</h3>{children}</section>;
}

export function InspectIssues({ issues }: { issues: Issue[] }) {
  if (!issues.length) return null;
  return <Section title="校验诊断"><ul className="inspection-issues">{issues.map((issue, index) =>
    <li key={index}>{issue.message} {issue.path && <code>{issue.path}</code>}</li>)}</ul></Section>;
}

function TaskLink({ id, tasks, locate }: { id: string; tasks: Task[]; locate(id: string): void }) {
  const task = tasks.find(row => row.task_id === id);
  return task ? <button type="button" className="inspection-link" title={id} onClick={() => locate(id)}>{task.name}</button>
    : <code>{id}</code>;
}

function Requirements({ ids, spec, trace }: { ids: string[]; spec?: Spec; trace(id: string): void }) {
  return ids.length ? <ul>{ids.map(id => {
    const requirement = spec?.content.requirements.find(row => row.id === id);
    return <li key={id}>{requirement ? <button className="inspection-link" onClick={() => trace(id)}>
      <code>{id}</code> {requirement.text}</button> : <code>{id}</code>}</li>;
  })}</ul> : <p className="muted">暂无关联需求</p>;
}

const panels = [['overview', '概览'], ['dependencies', '依赖'], ['artifacts', '产物'], ['acceptance', '验收']] as const;

export function TaskDetails({ task, tasks, owner, spec, locate, trace, issues }: {
  task: Task; tasks: Task[]; owner?: WorkPackage; spec?: Spec; locate(id: string): void;
  trace(id: string): void; issues: Issue[];
}) {
  const [panel, setPanel] = useState<typeof panels[number][0]>('overview');
  const consumers = tasks.filter(row => row.dependencies.includes(task.task_id));
  return <>
    <nav className="inspection-tabs" aria-label="任务详情视图">{panels.map(([id, title]) =>
      <button type="button" key={id} aria-pressed={panel === id} onClick={() => setPanel(id)}>{title}</button>)}</nav>
    {panel === 'overview' && <>
      <dl className="inspection-properties">
        {owner && <><dt>工作包</dt><dd>{owner.name}</dd></>}
        <dt>建议角色</dt><dd>{task.assigned_role}</dd>
        <dt>阶段</dt><dd>{task.stage}</dd><dt>优先级</dt><dd>{{ high: '高', medium: '中', low: '低' }[task.priority]}</dd>
      </dl>
      <Section title="任务目标与实施约束"><p className="inspection-text">{task.description}</p></Section>
      <Section title="来源需求"><Requirements ids={task.source_requirement_ids} spec={spec} trace={trace} /></Section>
      <details className="inspection-advanced"><summary>高级属性</summary>
        <dl className="inspection-properties"><dt>类别</dt><dd>{task.category}</dd>
          <dt>规划依据</dt><dd>{task.rationale || '—'}</dd>
          {task.estimated_effort && <><dt>工时估算</dt><dd>{task.estimated_effort.min_hours}–{task.estimated_effort.max_hours} 小时 · {task.estimated_effort.basis}</dd></>}
        </dl>
        {!!task.assumptions.length && <ul>{task.assumptions.map(row =>
          <li key={row.id}>{row.impact === 'critical' ? '关键假设' : '假设'} · {row.text}</li>)}</ul>}
      </details>
    </>}
    {panel === 'dependencies' && <>
      <Section title={'上游任务 · ' + task.dependencies.length}>{task.dependencies.length ? <ul>{task.dependencies.map(id =>
        <li key={id}><TaskLink id={id} tasks={tasks} locate={locate} /></li>)}</ul> : <p className="muted">无上游任务</p>}</Section>
      <Section title={'下游任务 · ' + consumers.length}>{consumers.length ? <ul>{consumers.map(row =>
        <li key={row.task_id}><TaskLink id={row.task_id} tasks={tasks} locate={locate} /></li>)}</ul> : <p className="muted">无下游任务</p>}</Section>
    </>}
    {panel === 'artifacts' && <>
      <Section title={'输入产物 · ' + task.inputs.length}>{task.inputs.length ? <ul>{task.inputs.map((input, index) => {
        const content = input.kind === 'task' ? tasks.find(row => row.task_id === input.task_id)?.deliverables
          .find(row => row.id === input.deliverable_id)?.text : undefined;
        return <li key={index}>{input.kind === 'spec' ? <button className="inspection-link" onClick={() => trace(input.requirement_id)}>
          规格需求 {input.requirement_id}</button> : <><TaskLink id={input.task_id} tasks={tasks} locate={locate} /> · <code>{input.deliverable_id}</code>
          {content && <div>{content}</div>}</>}</li>;
        })}</ul>
        : <p className="muted">无声明输入</p>}</Section>
      <Section title={'输出产物 · ' + task.deliverables.length}><ul>{task.deliverables.map(row =>
        <li key={row.id}><code>{row.id}</code> · {row.text}</li>)}</ul></Section>
    </>}
    {panel === 'acceptance' && <Section title="验收条件"><ol>{task.acceptance_criteria.map((line, index) =>
      <li key={index}>{line}</li>)}</ol></Section>}
    <InspectIssues issues={issues} />
  </>;
}

export function PackageDetails({ pack, packages, tasks, spec, trace, locate, drill }: {
  pack: WorkPackage; packages: WorkPackage[]; tasks: Task[]; spec?: Spec;
  trace(id: string): void; locate(id: string): void; drill?(): void;
}) {
  const local = new Set(pack.task_ids);
  const owners = new Map(packages.flatMap(item => item.task_ids.map(id => [id, item.id] as const)));
  const requirements = pack.requirement_ids ?? [...new Set(tasks.filter(row => local.has(row.task_id)).flatMap(row => row.source_requirement_ids))];
  const boundary = tasks.flatMap(task => task.dependencies
    .filter(source => owners.has(source) && owners.has(task.task_id) && local.has(source) !== local.has(task.task_id))
    .map(source => ({ source, target: task.task_id })));
  return <>
    <Section title="工作包目标"><p className="inspection-text">{pack.objective}</p></Section>
    <Section title="关联需求"><Requirements ids={requirements} spec={spec} trace={trace} /></Section>
    {!!pack.interfaces?.length && <Section title="模块接口"><ul>{pack.interfaces.map((value, index) => <li key={index}>{value}</li>)}</ul></Section>}
    <Section title={'工程任务 · ' + pack.task_ids.length}>
      {drill && <button type="button" onClick={drill}>进入子工作流</button>}
      <ul>{pack.task_ids.map(id => <li key={id}><TaskLink id={id} tasks={tasks} locate={locate} /></li>)}</ul>
    </Section>
    {!!boundary.length && <Section title={'跨包依赖 · ' + boundary.length}><ul>{boundary.map(({ source, target }) =>
      <li key={source + ':' + target}><TaskLink id={source} tasks={tasks} locate={locate} /> → <TaskLink id={target} tasks={tasks} locate={locate} /></li>)}</ul></Section>}
  </>;
}

export function RelationDetails({ relation, tasks, locate }: { relation: RelationInspection; tasks: Task[]; locate(id: string): void }) {
  function endpoint(value: RelationInspection['source']) {
    if (value.taskId) return <TaskLink id={value.taskId} tasks={tasks} locate={locate} />;
    return relation.locateNode ? <button type="button" className="inspection-link" onClick={() => relation.locateNode?.(value.id)}>{value.name}</button> : value.name;
  }
  return <>
    <dl className="inspection-properties">
      <dt>依赖类型</dt><dd>{relation.kind}</dd>
      <dt>来源</dt><dd>{endpoint(relation.source)}</dd><dt>目标</dt><dd>{endpoint(relation.target)}</dd>
      {relation.source.port && <><dt>上游输出</dt><dd><code>{relation.source.port}</code></dd></>}
      {relation.target.port && <><dt>下游输入</dt><dd><code>{relation.target.port}</code></dd></>}
    </dl>
    {!!relation.artifacts?.length && <Section title="传递产物"><ul>{relation.artifacts.map(item =>
      <li key={item.output + ':' + item.input}>{item.output} → {item.input}</li>)}</ul></Section>}
    {!!relation.boundary?.length && <Section title="实际跨包任务依赖"><ul>{relation.boundary.map(item =>
      <li key={item.source + ':' + item.target}><TaskLink id={item.source} tasks={tasks} locate={locate} /> → <TaskLink id={item.target} tasks={tasks} locate={locate} /></li>)}</ul></Section>}
    <InspectIssues issues={relation.issues ?? []} />
  </>;
}
