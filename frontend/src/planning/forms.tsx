import { cloneElement, useEffect, useId, useRef, useState, type ReactElement } from 'react';
import { type Issue, type Requirement, type SpecContent as Spec, type Task } from './plan';

export function Field({ label, children, error }: {
  label: string; children: ReactElement<{ 'aria-invalid'?: boolean; 'aria-describedby'?: string }>; error?: string;
}) {
  const errorId = useId();
  return <label className="field"><span>{label}</span>
    {error ? cloneElement(children, { 'aria-invalid': true, 'aria-describedby': errorId }) : children}
    {error && <small className="spec-error" id={errorId} aria-hidden="true">{error}</small>}
  </label>;
}

export function Lines({ label, value, onChange, disabled, error }: {
  label: string; value: string[]; onChange(value: string[]): void; disabled?: boolean; error?: string;
}) {
  return <Field label={label} error={error}><textarea rows={2} value={value.join('\n')} disabled={disabled}
    placeholder="每行一项" onChange={(event) => onChange(event.target.value.split('\n'))}
    onBlur={() => { if (value.some((line) => !line.trim())) onChange(value.filter((line) => line.trim())); }} /></Field>;
}

export function Issues({ issues, focus, warning = false, resolveCritical }: {
  issues: Issue[]; focus?(index: number, taskId?: string): void; warning?: boolean;
  resolveCritical?(issue: Issue): void;
}) {
  if (!issues.length) return null;
  const label = warning ? '校验警告' : '校验问题';
  return <section className={warning ? 'issues warnings' : 'issues'} aria-label={label}>
    <h3>{issues.length} 项{label}</h3>
    <ul>{issues.map((issue, index) => {
      const { path, message, task_ids, code } = issue;
      const task = /^\/tasks\/(\d+)(?:\/|$)/.exec(path);
      return <li key={index}>
        {(task || task_ids?.length) && focus
          ? <button className="link" onClick={() => focus(task ? Number(task[1]) : -1, task_ids?.[0])}>定位</button>
          : <code>{path}</code>}
        <span>{message}</span>
        {code === 'CRITICAL_ASSUMPTION' && resolveCritical &&
          <button className="link" onClick={() => resolveCritical(issue)}>确认并转为一般假设</button>}
      </li>;
    })}</ul>
  </section>;
}

const overviewLists = [['goals', '目标'], ['target_users', '目标用户']] as const;
const acceptanceLists = [['delivery_requirements', '交付要求'], ['acceptance_criteria', '总体验收标准']] as const;
const optionalLists = [
  ['technical_constraints', '技术约束'], ['development_constraints', '开发约束'],
  ['confirmed_assumptions', '已确认假设'],
] as const;
type SpecList = typeof overviewLists[number] | typeof acceptanceLists[number] | typeof optionalLists[number];

export function SpecEditor({ spec, issues, setSpec, focusRequirementId }: {
  spec: Spec; issues: Issue[]; setSpec(spec: Spec): void; focusRequirementId?: string;
}) {
  const [showMissing, setShowMissing] = useState(false);
  const focusedRequirement = useRef<HTMLDivElement>(null);
  useEffect(() => {
    focusedRequirement.current?.focus({ preventScroll: true });
    focusedRequirement.current?.scrollIntoView({ block: 'nearest' });
  }, [spec, focusRequirementId]);
  const showAll = showMissing || issues.length <= 2;
  function error(path: string, label: string) {
    const problem = issues.find((issue) => issue.path === path || issue.path.startsWith(path + '/'));
    if (!problem) return;
    if (problem.message === '请填写此字段' || problem.message.startsWith('至少需要')) {
      if (showAll) return '请填写' + label;
      return;
    }
    return problem.message;
  }

  function update(index: number, patch: Partial<Requirement>) {
    setSpec({ ...spec, requirements: spec.requirements.map((item, i) => i === index ? { ...item, ...patch } : item) });
  }

  function list([key, label]: SpecList) {
    return <Lines key={key} label={label} error={error('/' + key, label)} value={spec[key]}
      onChange={(value) => setSpec({ ...spec, [key]: value })} />;
  }

  function addRequirement() {
    setSpec({ ...spec, requirements: [...spec.requirements, {
      id: 'REQ_' + crypto.randomUUID().slice(0, 8), kind: 'functional', text: '', priority: 'must', acceptance_criteria: [],
    }] });
  }

  const requirementIssue = issues.find((issue) => issue.path === '/requirements');
  const hasOptional = !!spec.supplemental_text.trim() || optionalLists.some(([key]) => spec[key].some((item) => item.trim()));
  const optionalInvalid = issues.some(({ path }) => path === '/supplemental_text'
    || optionalLists.some(([key]) => path === '/' + key || path.startsWith('/' + key + '/')));

  return <div className="panel spec-form">
    <section className="spec-section" aria-labelledby="spec-overview">
      <div className="panel-title">
        <h2 id="spec-overview">产品概况</h2>
        {issues.length > 2 && <button className="spec-quiet" aria-pressed={showMissing}
          onClick={() => setShowMissing(!showMissing)}>{showMissing ? '隐藏必填提示' : '标示待填写项'}</button>}
      </div>
      <Field label="产品名称" error={error('/product_name', '产品名称')}><input maxLength={120} value={spec.product_name}
        placeholder="输入产品名称" onChange={(event) => setSpec({ ...spec, product_name: event.target.value })} /></Field>
      <Field label="产品背景" error={error('/background', '产品背景')}><textarea rows={2} maxLength={4000} value={spec.background}
        placeholder="描述要解决的问题" onChange={(event) => setSpec({ ...spec, background: event.target.value })} /></Field>
      <div className="spec-grid">{overviewLists.map(list)}</div>
    </section>

    <section className="spec-section" aria-labelledby="spec-requirements">
      <div className="panel-title">
        <div className="spec-section-title"><h2 id="spec-requirements">需求条目</h2>
          {spec.requirements.length > 0 && <span className="spec-count">{spec.requirements.length}</span>}</div>
        {spec.requirements.length > 0 && <button className="spec-add" disabled={spec.requirements.length >= 200} onClick={addRequirement}>添加需求</button>}
      </div>
      {spec.requirements.length === 0 && <div className="spec-requirements-empty">
        <p>添加至少一项需求，并写明如何验收。</p>
        <button className="spec-add" onClick={addRequirement}>添加需求</button>
      </div>}
      {spec.requirements.length > 0 && requirementIssue && <p className="spec-error">{requirementIssue.message}</p>}
      {spec.requirements.map((requirement, index) => {
        const path = '/requirements/' + index;
        const focused = focusRequirementId === requirement.id;
        return <div key={index} className="spec-requirement" ref={focused ? focusedRequirement : undefined}
          tabIndex={focused ? -1 : undefined} role={focused ? 'group' : undefined} aria-label={focused ? requirement.id : undefined}>
          <div className="spec-grid spec-requirement-meta">
            <Field label="需求 ID" error={error(path + '/id', '需求 ID')}><input value={requirement.id}
              onChange={(event) => update(index, { id: event.target.value })} /></Field>
            <Field label="类型" error={error(path + '/kind', '类型')}><select value={requirement.kind}
              onChange={(event) => update(index, { kind: event.target.value as Requirement['kind'] })}>
              <option value="functional">功能需求</option><option value="nonfunctional">非功能需求</option>
            </select></Field>
            <Field label="需求优先级" error={error(path + '/priority', '需求优先级')}><select value={requirement.priority}
              onChange={(event) => update(index, { priority: event.target.value as Requirement['priority'] })}>
              <option value="must">必须</option><option value="should">应该</option><option value="could">可选</option>
            </select></Field>
          </div>
          <Field label="需求描述" error={error(path + '/text', '需求描述')}><textarea rows={2} value={requirement.text}
            onChange={(event) => update(index, { text: event.target.value })} /></Field>
          <Lines label="需求验收标准" error={error(path + '/acceptance_criteria', '需求验收标准')} value={requirement.acceptance_criteria}
            onChange={(value) => update(index, { acceptance_criteria: value })} />
          <button className="spec-quiet danger" onClick={() => setSpec({ ...spec, requirements: spec.requirements.filter((_, i) => i !== index) })}>移除需求</button>
        </div>;
      })}
    </section>

    <section className="spec-section" aria-labelledby="spec-acceptance">
      <h2 id="spec-acceptance">交付与验收</h2>
      <div className="spec-grid">{acceptanceLists.map(list)}</div>
    </section>

    <details className="spec-options" open={optionalInvalid || undefined}>
      <summary>约束与补充说明 <span>{optionalInvalid ? '待修正' : hasOptional ? '可选 · 已填写' : '可选'}</span></summary>
      <div className="spec-options-fields">
        <div className="spec-grid">{optionalLists.map(list)}</div>
        <Field label="补充说明" error={error('/supplemental_text', '补充说明')}><textarea rows={2} maxLength={12000}
          value={spec.supplemental_text} onChange={(event) => setSpec({ ...spec, supplemental_text: event.target.value })} /></Field>
      </div>
    </details>
  </div>;
}

const advancedFields = ['inputs', 'assumptions', 'estimated_effort'] as const;
function AdvancedTask({ task, tasks, patch, readonly, issue }: {
  task: Task; tasks: Task[]; patch(value: Partial<Task>): void; readonly: boolean; issue?: string;
}) {
  const updateInput = (index: number, value: Task['inputs'][number]) =>
    patch({ inputs: task.inputs.map((input, i) => i === index ? value : input) });
  return <details><summary>输入绑定、假设与工时</summary>
    {issue && <p className="spec-error task-section-error" tabIndex={-1}>{issue}</p>}
    <fieldset disabled={readonly}>
      <h3>输入绑定</h3>
      {task.inputs.map((input, index) => {
        const source = input.kind === 'task' ? tasks.find(row => row.task_id === input.task_id) : undefined;
        return <div className="deliverable" key={index}>
          <Field label="来源"><select value={input.kind} onChange={event =>
            updateInput(index, event.target.value === 'spec' ? { kind: 'spec', requirement_id: '' }
              : { kind: 'task', task_id: '', deliverable_id: '' })}>
            <option value="spec">设计规格</option><option value="task">上游产物</option>
          </select></Field>
          {input.kind === 'spec' ? <Field label="需求 ID"><input value={input.requirement_id}
            onChange={event => updateInput(index, { ...input, requirement_id: event.target.value })} /></Field> : <>
            <Field label="上游任务"><select value={input.task_id} onChange={event =>
              updateInput(index, { kind: 'task', task_id: event.target.value, deliverable_id: '' })}>
              <option value="">选择上游任务</option>
              {tasks.filter(row => task.dependencies.includes(row.task_id)).map(row =>
                <option key={row.task_id} value={row.task_id}>{row.name}</option>)}
            </select></Field>
            <Field label="产物"><select value={input.deliverable_id} onChange={event =>
              updateInput(index, { ...input, deliverable_id: event.target.value })}>
              <option value="">选择产物</option>{source?.deliverables.map(row => <option key={row.id} value={row.id}>{row.id} · {row.text}</option>)}
            </select></Field>
          </>}
          {!readonly && <button onClick={() => patch({ inputs: task.inputs.filter((_, i) => i !== index) })}>移除输入</button>}
        </div>;
      })}
      {!readonly && <button onClick={() => patch({ inputs: [...task.inputs, { kind: 'spec', requirement_id: '' }] })}>添加输入</button>}
      <h3>待确认假设</h3>
      {task.assumptions.map((assumption, index) => <div className="deliverable" key={index}>
        <Field label="假设内容"><input value={assumption.text} onChange={event => patch({
          assumptions: task.assumptions.map((row, i) => i === index ? { ...row, text: event.target.value } : row),
        })} /></Field>
        <Field label="影响"><select value={assumption.impact} onChange={event => patch({
          assumptions: task.assumptions.map((row, i) => i === index ? { ...row, impact: event.target.value === 'critical' ? 'critical' : 'low' } : row),
        })}><option value="low">低影响</option><option value="critical">阻断</option></select></Field>
        {!readonly && <button onClick={() => patch({ assumptions: task.assumptions.filter((_, i) => i !== index) })}>移除假设</button>}
      </div>)}
      {!readonly && <button onClick={() => patch({
        assumptions: [...task.assumptions, { id: 'A_' + crypto.randomUUID().slice(0, 8), text: '', impact: 'low' }],
      })}>添加假设</button>}
      <label><input type="checkbox" checked={!!task.estimated_effort} onChange={event => patch({
        estimated_effort: event.target.checked ? { min_hours: 1, max_hours: 1, basis: '', is_estimate: true } : null,
      })} /> 记录估算工时</label>
      {task.estimated_effort && (['min_hours', 'max_hours', 'basis'] as const).map((key, index) =>
        <Field key={key} label={['最少工时', '最多工时', '估算依据'][index]}><input type={key === 'basis' ? 'text' : 'number'}
          value={task.estimated_effort![key]} onChange={event => patch({
            estimated_effort: { ...task.estimated_effort!, [key]: key === 'basis' ? event.target.value : Number(event.target.value) },
          })} /></Field>)}
    </fieldset>
  </details>;
}
const taskSuggestions = {
  category: ['design', 'development', 'build', 'integration', 'testing', 'verify', 'documentation', 'deployment'],
  stage: ['design', 'foundation', 'build', 'integration', 'verify', 'acceptance', 'release'],
  assigned_role: ['analyst', 'architect', 'developer', 'frontend_engineer', 'backend_engineer', 'tester', 'qa', 'devops'],
} satisfies Partial<Record<keyof Task, string[]>>;

function TaskOptionField({ label, value, options, error, onChange }: {
  label: string; value: string; options: string[]; error?: string; onChange(value: string): void;
}) {
  const [menu, setMenu] = useState<'all' | 'matches' | null>(null);
  const [active, setActive] = useState(-1);
  const input = useRef<HTMLInputElement>(null);
  const list = useRef<HTMLUListElement>(null);
  const listId = useId();
  const query = value.trim().toLowerCase();
  const suggestions = menu === 'matches'
    ? options.filter((option) => option.toLowerCase().startsWith(query))
    : options;
  const open = menu !== null && suggestions.length > 0;

  useEffect(() => {
    if (open && active >= 0) list.current?.children[active]?.scrollIntoView({ block: 'nearest' });
  }, [open, active]);

  function choose(next: string) {
    onChange(next);
    setMenu(null);
    input.current?.focus();
  }

  return <div className="task-option-field" onBlur={(event) => {
    if (!event.currentTarget.contains(event.relatedTarget)) setMenu(null);
  }}>
    <Field label={label} error={error}>
      <input ref={input} value={value} role="combobox" aria-autocomplete="list"
        aria-expanded={open} aria-controls={listId} autoComplete="off"
        aria-activedescendant={open && active >= 0 ? listId + '-' + active : undefined}
        onChange={(event) => {
          const next = event.target.value;
          setActive(-1);
          setMenu(next.trim() ? 'matches' : null);
          onChange(next);
        }}
        onKeyDown={(event) => {
          if (event.key === 'ArrowDown' || event.key === 'ArrowUp') {
            event.preventDefault();
            const step = event.key === 'ArrowDown' ? 1 : -1;
            const count = open ? suggestions.length : options.length;
            setActive(open && active >= 0 ? (active + step + count) % count
              : step > 0 ? 0 : count - 1);
            if (!open) setMenu('all');
          } else if (open && event.key === 'Enter' && active >= 0) {
            event.preventDefault();
            choose(suggestions[active]);
          } else if (open && event.key === 'Escape') {
            event.stopPropagation();
            setMenu(null);
          }
        }} />
    </Field>
    <button className="task-option-toggle" aria-label={'展开' + label + '选项'}
      aria-expanded={open} aria-controls={listId}
      onMouseDown={(event) => event.preventDefault()}
      onClick={() => {
        input.current?.focus();
        setActive(options.indexOf(value));
        setMenu(menu === 'all' ? null : 'all');
      }}><span className="project-chevron" aria-hidden="true" /></button>
    <ul id={listId} ref={list} role="listbox" aria-label={label + '选项'} hidden={!open} className="task-option-list">
      {suggestions.map((option, index) => <li key={option} id={listId + '-' + index} role="option"
        aria-selected={value === option} data-highlighted={active === index}
        onMouseDown={(event) => event.preventDefault()} onClick={() => choose(option)}>{option}</li>)}
    </ul>
  </div>;
}

export function TaskEditor({ task, tasks, readonly, issues, patch, connect, disconnect, remove, close, confirm }: {
  task: Task; tasks: Task[]; readonly: boolean; issues: Issue[]; patch(value: Partial<Task>): void;
  connect(source: string): void; disconnect(source: string): void; remove(): void; close(): void; confirm(): void;
}) {
  const [upstream, setUpstream] = useState('');
  const [validationAttempt, setValidationAttempt] = useState(0);

  const inspector = useRef<HTMLElement>(null);
  const heading = useId();
  const optionFields = [['category', '类别'], ['stage', '阶段'], ['assigned_role', '建议角色']] as const;

  useEffect(() => {
    if (!validationAttempt) return;
    const first = inspector.current?.querySelector<HTMLElement>('[aria-invalid="true"], .task-section-error');
    if (!first) return;
    const details = first.closest('details');
    if (details) details.open = true;
    first.focus();
    first.scrollIntoView({ block: 'nearest' });
  }, [validationAttempt]);

  function fieldError(...paths: string[]) {
    if (!validationAttempt) return;
    return issues.find(({ path }) => paths.some((field) => path === field || path.startsWith(field + '/')))?.message;
  }

  function confirmTask() {
    if (issues.length) setValidationAttempt((attempt) => attempt + 1);
    else confirm();
  }

  const overviewError = validationAttempt ? issues.find(({ path }) => path === '' || path === '/task_id')?.message : undefined;
  const deliverablesError = validationAttempt ? issues.find(({ path }) => path === '/deliverables')?.message : undefined;
  const dependencyError = fieldError('/dependencies');
  const advancedError = fieldError(...advancedFields.map((field) => '/' + field));

  return <section ref={inspector} className="task-editor" aria-labelledby={heading}>
    <div className="task-edit-actions" id={heading}>
      <button type="button" onClick={close}>取消编辑</button>
      <button type="button" className="primary" disabled={readonly} onClick={confirmTask}>保存任务</button>
    </div>
    {overviewError && <p className="spec-error task-section-error" tabIndex={-1}>{overviewError}</p>}
    <fieldset disabled={readonly}>
      <details open><summary>任务属性</summary>
      <Field label="任务名称" error={fieldError('/name')}><input value={task.name}
        onChange={(event) => patch({ name: event.target.value })} /></Field>
      {optionFields.map(([key, label]) => {
        if (readonly) return <Field key={key} label={label}><input value={task[key]} readOnly /></Field>;
        const options = [...new Set([
          ...taskSuggestions[key],
          ...tasks.filter((item) => item.task_id !== task.task_id)
            .map((item) => item[key].trim())
            .filter((value) => /^[A-Za-z][A-Za-z0-9_-]*$/.test(value)),
        ])];
        return <TaskOptionField key={key} label={label} value={task[key]} options={options}
          error={fieldError('/' + key)} onChange={(value) => patch({ [key]: value })} />;
      })}
      <Field label="任务目标与实施约束" error={fieldError('/description')}><textarea rows={3} value={task.description} onChange={(event) => patch({ description: event.target.value })} /></Field>
      <Field label="优先级" error={fieldError('/priority')}><select value={task.priority} onChange={(event) => patch({ priority: event.target.value as Task['priority'] })}>
        <option value="high">高</option><option value="medium">中</option><option value="low">低</option>
      </select></Field>
      </details>
      <details><summary>上游依赖 · {task.dependencies.length}</summary>
      {dependencyError && <p className="spec-error task-section-error" tabIndex={-1}>{dependencyError}</p>}
      <ul className="dependency-list">{task.dependencies.map((id) => <li key={id}>
        <span>{tasks.find((item) => item.task_id === id)?.name || id}</span>
        {!readonly && <button aria-label={'移除依赖 ' + id} onClick={() => disconnect(id)}>移除</button>}
      </li>)}</ul>
      {!readonly && <div className="inline-form">
        <select aria-label="上游任务" value={upstream} onChange={(event) => setUpstream(event.target.value)}>
          <option value="">选择上游任务</option>
          {tasks.filter((item) => item.task_id !== task.task_id && !task.dependencies.includes(item.task_id)).map((item) =>
            <option key={item.task_id} value={item.task_id}>{item.name || item.task_id}</option>)}
        </select>
        <button disabled={!upstream} onClick={() => { connect(upstream); setUpstream(''); }}>添加依赖</button>
      </div>}
      </details>
      <details><summary>输出产物 · {task.deliverables.length}</summary>
      {deliverablesError && <p className="spec-error task-section-error" tabIndex={-1}>{deliverablesError}</p>}
      {task.deliverables.map((item, index) => <div key={index} className="deliverable">
        <Field label="交付 ID" error={fieldError('/deliverables/' + index + '/id')}><input value={item.id} onChange={(event) =>
          patch({ deliverables: task.deliverables.map((entry, i) => i === index ? { ...entry, id: event.target.value } : entry) })} /></Field>
        <Field label="交付内容" error={fieldError('/deliverables/' + index + '/text')}><input value={item.text} onChange={(event) =>
          patch({ deliverables: task.deliverables.map((entry, i) => i === index ? { ...entry, text: event.target.value } : entry) })} /></Field>
        {!readonly && <button onClick={() => patch({ deliverables: task.deliverables.filter((_, i) => i !== index) })}>移除交付物</button>}
      </div>)}
      {!readonly && <button onClick={() => patch({ deliverables: [...task.deliverables, { id: 'OUT_' + crypto.randomUUID().slice(0, 8), text: '' }] })}>添加交付物</button>}
      </details>
      <details><summary>验收与来源需求</summary>
      <Lines label="任务验收标准" error={fieldError('/acceptance_criteria')} value={task.acceptance_criteria} onChange={(value) => patch({ acceptance_criteria: value })} />
      <Lines label="关联需求 ID" error={fieldError('/source_requirement_ids')} value={task.source_requirement_ids} onChange={(value) => patch({ source_requirement_ids: value })} />
      <Field label="规划依据" error={fieldError('/rationale')}><textarea value={task.rationale} onChange={(event) => patch({ rationale: event.target.value })} /></Field>
      </details>
    </fieldset>
    <AdvancedTask task={task} tasks={tasks} patch={patch} readonly={readonly} issue={advancedError} />
    {!readonly && <button className="danger" onClick={remove}>删除任务</button>}
  </section>;
}
