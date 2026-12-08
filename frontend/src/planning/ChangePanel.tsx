import { useEffect, useRef, useState } from 'react';
import { api } from '../apiClient';
import type { Draft, Derivation, Task } from './plan';

export type TaskDelta = { task_id: string; kind: 'added' | 'removed' | 'updated'; before: Task | null; after: Task | null };
type Preview = { id: string; base_revision: number; explanation: string; can_apply: boolean; changes: TaskDelta[];
  validation_report: Derivation['validation_report'] };
type Target = { kind: 'task' | 'package'; id: string; label: string };
const labels = { added: '添加', removed: '删除', updated: '修改' };
const fields: Partial<Record<keyof Task, string>> = {
  name: '任务名称', description: '描述与实施约束', dependencies: '前置依赖', inputs: '输入产物',
  deliverables: '交付物', acceptance_criteria: '验收条件', source_requirement_ids: '需求来源',
  assigned_role: '建议角色', priority: '优先级', stage: '阶段', category: '类别', rationale: '规划依据',
  assumptions: '假设', estimated_effort: '估算',
};

export function TaskDiff({ delta, expanded = false }: { delta: TaskDelta; expanded?: boolean }) {
  const keys = (Object.keys(fields) as (keyof Task)[])
    .filter((key) => JSON.stringify(delta.before?.[key]) !== JSON.stringify(delta.after?.[key]));
  return <details open={expanded}><summary>{labels[delta.kind]} · {delta.after?.name ?? delta.before?.name ?? delta.task_id}</summary>
    {keys.map(key => <div key={key} className="change-field">
      <strong>{fields[key]}</strong>
      {delta.before && <pre className="change-before">{JSON.stringify(delta.before[key], null, 2)}</pre>}
      {delta.after && <pre className="change-after">{JSON.stringify(delta.after[key], null, 2)}</pre>}
    </div>)}
  </details>;
}

export function ChangePanel({ root, draft, target, disabled, onApplied }: {
  root: string; draft: Draft; target: Target; disabled: boolean; onApplied(updated: Draft): void;
}) {
  const [instruction, setInstruction] = useState('');
  const [preview, setPreview] = useState<Preview | null>(null);
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const request = useRef<AbortController | null>(null);
  useEffect(() => () => request.current?.abort(), []);
  const route = root + '/planning-drafts/' + draft.id + '/change-previews';

  async function perform(action: (signal: AbortSignal) => Promise<void>) {
    if (busy || disabled) return;
    request.current?.abort();
    const controller = new AbortController();
    request.current = controller;
    setBusy(true);
    setError('');
    try { await action(controller.signal); }
    catch (cause) { if (!controller.signal.aborted) setError(cause instanceof Error ? cause.message : '提案请求失败'); }
    finally { if (!controller.signal.aborted) setBusy(false); }
  }

  function generate(intent: 'change' | 'explain') {
    void perform(async signal => {
      setPreview(null);
      const value = await api<Preview>(route, {
        expected_revision: draft.revision, target_kind: target.kind, target_id: target.id, intent,
        instruction: instruction.trim() || '解释当前依赖、上游产物和验收关系。',
      }, undefined, signal, undefined, 70000);
      if (!signal.aborted) setPreview(value);
    });
  }

  return <section className="panel form-panel change-panel" aria-label="局部智能修改">
    <h3>局部智能修改</h3>
    <label>修改要求 · {target.label}<textarea rows={3} maxLength={2000} disabled={disabled || busy} value={instruction}
      onChange={(event) => { setInstruction(event.target.value); setPreview(null); }}
      placeholder="例如补齐验收、合并重复任务或修复当前依赖" /></label>
    <div className="actions">
      <button disabled={disabled || busy || !instruction.trim()} onClick={() => generate('change')}>生成模型提案</button>
      <button disabled={disabled || busy} onClick={() => generate('explain')}>解释依赖</button>
    </div>
    {busy && <p role="status">正在处理所选范围…</p>}
    {error && <p role="alert">{error}</p>}
    {preview && <div className="change-preview">
      <p>{preview.explanation}</p>
      {preview.changes.length > 0 && <>
        <p>草稿 r{preview.base_revision} · {preview.changes.length} 项任务变更</p>
        {preview.changes.map(delta => <TaskDiff key={delta.task_id} delta={delta} expanded />)}
        {preview.validation_report.errors.length > 0 && <details open><summary>校验诊断</summary><ul>
          {preview.validation_report.errors.map((issue, index) => <li key={index}>{issue.message}</li>)}
        </ul></details>}
        <button className="primary" disabled={disabled || busy || !preview.can_apply || preview.base_revision !== draft.revision}
          onClick={() => void perform(async signal => {
            const updated = await api<Draft>(route + '/' + preview.id + '/apply', {
              expected_revision: preview.base_revision,
            }, undefined, signal);
            if (!signal.aborted) { setPreview(null); onApplied(updated); }
          })}>确认应用变更</button>
      </>}
    </div>}
  </section>;
}
