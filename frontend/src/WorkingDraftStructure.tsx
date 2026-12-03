import type { ReactNode } from 'react';
import type { DraftEntry, InitialDraft, WorkingDraftContent } from './discussions';

const states = { confirmed: '已确认', proposed: '建议', assumed: '假设', open: '待确认' };

function View({ title, children, initiallyOpen = false }: { title: string; children: ReactNode; initiallyOpen?: boolean }) {
  return <details className="draft-view" open={initiallyOpen || undefined}>
    <summary>{title}</summary>
    <div>{children}</div>
  </details>;
}

function Entries({ title, items }: { title: string; items: DraftEntry[] }) {
  if (!items.length) return null;
  return <section><h4>{title}</h4><ul>{items.map((item) =>
    <li key={item.id} tabIndex={-1} data-working-draft-item={item.id}>{item.text} <small>{states[item.status]}</small></li>)}</ul></section>;
}

function WorkingDraftViews({ content, locate }: { content: WorkingDraftContent; locate: (seq: number) => void }) {
  const modules = new Map(content.modules.map((item) => [item.id, item]));
  const actors = new Map(content.actors.map((item) => [item.id, item.text]));
  const children = new Map<string | null, typeof content.modules>();
  content.modules.forEach((item) => {
    const parent = item.parent_id && modules.has(item.parent_id) ? item.parent_id : null;
    const group = children.get(parent) ?? [];
    group.push(item);
    children.set(parent, group);
  });
  function moduleTree(parent: string | null): ReactNode {
    const group = children.get(parent);
    return group?.length ? <ul>{group.map((item) => <li key={item.id} tabIndex={-1} data-working-draft-item={item.id}>
      <strong>{item.name}</strong> · {item.text} <small>{states[item.status]}</small>
      {moduleTree(item.id)}
    </li>)}</ul> : null;
  }
  return <>
    <View title="产品与使用场景" initiallyOpen>
      {!content.scenarios.length && <p className="room-meta">典型场景尚未细化。</p>}
      <Entries title="产品目标" items={content.goals} />
      <Entries title="目标用户" items={content.actors} />
      {!!content.scenarios.length && <section><h4>典型场景</h4><ul>{content.scenarios.map((item) =>
        <li key={item.id} tabIndex={-1} data-working-draft-item={item.id}>{item.text} · {item.trigger} → {item.outcome}</li>)}</ul></section>}
      <Entries title="首版范围" items={content.scope_in} /><Entries title="暂缓范围" items={content.scope_out} />
    </View>
    <View title="功能模块与职责">{moduleTree(null)}<Entries title="设计补充" items={content.suggestions} /></View>
    <View title="业务流程与模块关系">
      {content.business_flows.map((flow) => <section key={flow.id} tabIndex={-1} data-working-draft-item={flow.id}><h4>{flow.text}</h4><ol>
        {flow.steps.map((step) => <li key={step.id} tabIndex={-1} data-working-draft-item={step.id}>
          <strong>{modules.get(step.module_id)?.name ?? step.module_id}</strong>
          {actors.has(step.actor_id) && ` · ${actors.get(step.actor_id)}`} · {step.text} → {step.outcome}</li>)}
      </ol></section>)}
      {!!content.modules.some((item) => item.depends_on.length) && <section><h4>依赖关系</h4>
        <ul>{content.modules.filter((item) => item.depends_on.length).map((item) => <li key={item.id} tabIndex={-1} data-working-draft-item={item.id}>
          {item.name} 依赖 {item.depends_on.map((id) => modules.get(id)?.name ?? id).join('、')}
        </li>)}</ul></section>}
    </View>
    <View title="系统边界与外部依赖">
      {!content.boundaries.length && !content.external_dependencies.length && <p className="room-meta">系统边界和依赖尚未细化。</p>}
      <Entries title="系统边界" items={content.boundaries} /><Entries title="外部依赖" items={content.external_dependencies} />
    </View>
    <View title="约束、风险与待确认事项">
      {!!content.constraints.length && <section><h4>硬性约束</h4><ul>{content.constraints.map((item) =>
        <li key={item.id} tabIndex={-1} data-working-draft-item={item.id}><strong>{item.origin === 'enterprise' ? '企业规则' : '用户约束'}</strong> · {item.text}
          {item.rule_ref && <small> · {item.rule_ref}</small>}
          {item.source_seqs.map((seq) => <button type="button" key={seq} onClick={() => locate(seq)}>#{seq}</button>)}
        </li>)}</ul></section>}
      <Entries title="假设" items={content.assumptions} /><Entries title="风险" items={content.risks} />
      {!!content.open_questions.length && <section><h4>待确认事项</h4><ul>{content.open_questions.map((item) =>
        <li key={item.question_id} tabIndex={-1} data-working-draft-item={item.question_id}><strong>{item.question}</strong>
          <small> · {{ blocking: '阻断', important: '重要', deferred: '可延后' }[item.category]}</small>
          <div>{item.reason}</div>
          {item.affected_modules.length > 0 && <small>涉及 {item.affected_modules.map((id) => modules.get(id)?.name ?? id).join('、')}</small>}
          {item.source_seqs.map((seq) => <button type="button" key={seq} onClick={() => locate(seq)}>#{seq}</button>)}
        </li>)}</ul></section>}
    </View>
    {Object.entries(content.custom_sections).map(([name, value]) => <View key={name} title={name}>
      {Array.isArray(value) ? <ul>{value.map((item, index) => <li key={index}>{item}</li>)}</ul> : <p>{value}</p>}
    </View>)}
  </>;
}

const legacySections = [
  ['产品目标', 'goals'], ['目标用户', 'target_users'], ['主要场景', 'scenarios'],
  ['核心模块', 'core_modules'], ['模块关系', 'module_relations'], ['业务流程', 'business_flow'],
  ['系统边界', 'system_boundary'], ['首版范围', 'scope_in'], ['暂缓范围', 'scope_out'],
  ['外部依赖', 'external_dependencies'], ['约束', 'constraints'], ['假设', 'assumptions'],
  ['风险', 'risks'], ['待确认问题', 'open_questions'],
] as const;

export function WorkingDraftStructure({ draft, locate }: { draft: InitialDraft; locate: (seq: number) => void }) {
  if (draft.working_draft) return <WorkingDraftViews content={draft.working_draft.content} locate={locate} />;
  return <div className="initial-outline-sections">{legacySections.map(([label, key]) => {
    const entries = draft.content[key];
    const List = key === 'business_flow' ? 'ol' : 'ul';
    return entries?.length ? <section key={key}><h3>{label}</h3>
      <List>{entries.map((entry, index) => <li key={index}>{entry}</li>)}</List></section> : null;
  })}</div>;
}
