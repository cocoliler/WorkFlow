import { useEffect, useRef, useState } from 'react';
import { ApiError, api } from '../apiClient';
import { SidebarIcon } from '../SidebarIcon';
import { useWorkspaceState } from '../workspaceMemory';
import { canApplyPreview } from './change-model';
import { TaskDiff, type TaskDelta } from './TaskDiff';
import { InspectIssues } from './PlanningInspector';
import type { Draft, Derivation, Issue } from './plan';

type Preview = { id: string; base_revision: number; explanation: string; can_apply: boolean;
  target_kind: 'task' | 'package'; target_id: string; package_id: string | null; changes: TaskDelta[];
  validation_report: Derivation['validation_report'] };
type Intent = 'change' | 'explain';
type Target = { kind: 'task' | 'package'; id: string; label: string };

const suggestions = {
  task: [['细化任务', '细化任务目标及实施步骤，保留必要依赖和已约定产物。'],
    ['补充验收', '补充可验证的验收条件，说明对应检查与预期结果。'], ['调整依赖', '检查并调整当前任务的前置依赖与输入产物。']],
  package: [['优化粒度', '重新梳理工作包内任务的粒度，保留对外接口和产物。'],
    ['合并重复任务', '查找并合并工作包内重复任务，同时修复受影响的依赖与产物引用。'],
    ['局部重新规划', '重新规划当前工作包内任务，维持外部任务的约定产物和需求覆盖。']],
};

export function ChangePanel({ root, draft, target, project, requirementIds, dependencyNames, diagnostics, packages,
                              disabled, onApplied, onApplying, onReload }: {
  root: string; draft: Draft; target: Target; project: string; requirementIds: string[]; dependencyNames: string[];
  diagnostics: Issue[]; packages: { id: string; name: string }[];
  disabled: boolean; onApplied(updated: Draft): void; onApplying(applying: boolean): void; onReload(): void;
}) {
  const slot = 'planning.assistant.' + draft.id + ':' + target.kind + ':' + target.id;
  const [saved, setSaved] = useWorkspaceState<{ instruction: string; preview: Preview | null; requestText?: string; conflict?: string }>(slot, () => ({ instruction: '', preview: null }));
  const [error, setError] = useState('');
  const [pending, setPending] = useState<Intent | 'apply' | null>(null);
  const [lastIntent, setLastIntent] = useState<Intent | null>(null);
  const request = useRef<AbortController | null>(null);
  const input = useRef<HTMLTextAreaElement>(null);
  useEffect(() => () => request.current?.abort(), []);
  const route = root + '/planning-drafts/' + draft.id + '/change-previews';
  const { instruction, preview } = saved;
  const stale = !!preview && (preview.base_revision !== draft.revision || saved.conflict === preview.id);

  async function perform(operation: Intent | 'apply', action: (signal: AbortSignal) => Promise<void>) {
    if (request.current || disabled) return;
    const controller = new AbortController();
    request.current = controller;
    setPending(operation);
    setError('');
    if (operation === 'apply') onApplying(true);
    try { await action(controller.signal); }
    catch (cause) {
      if (controller.signal.aborted) return;
      setError(cause instanceof Error ? cause.message : '提案请求失败');
      if (operation === 'apply' && cause instanceof ApiError && cause.code === 'REVISION_CONFLICT') {
        setSaved(value => ({ ...value, conflict: preview?.id }));
      }
    } finally {
      request.current = null;
      if (!controller.signal.aborted) setPending(null);
      if (operation === 'apply') onApplying(false);
    }
  }

  function fill(text: string) { setSaved(value => ({ ...value, instruction: text })); input.current?.focus(); }
  function generate(intent: Intent) {
    if (intent === 'change' && !instruction.trim()) return;
    setLastIntent(intent);
    void perform(intent, async signal => {
      const value = await api<Preview>(route, { expected_revision: draft.revision, target_kind: target.kind,
        target_id: target.id, intent, instruction: instruction.trim() || '解释当前依赖与产物交接。' },
        undefined, signal, undefined, 70000);
      if (!signal.aborted) setSaved(previous => ({ ...previous, preview: value, requestText: instruction.trim(), conflict: undefined }));
    });
  }

  return <section className="planning-assistant" aria-label="局部规划助手">
    <header><SidebarIcon kind="chat" /><h3>局部规划助手</h3></header>
    <details className="assistant-context"><summary>{target.kind === 'task' ? '任务' : '工作包'} · {target.label}</summary>
      <dl className="inspection-properties"><dt>项目</dt><dd>{project}</dd><dt>当前版本</dt><dd>草稿 r{draft.revision}</dd>
        <dt>需求</dt><dd>{requirementIds.join('、') || '无关联需求'}</dd>
        <dt>上下游</dt><dd>{dependencyNames.join('、') || '无外部相邻任务'}</dd></dl>
    </details>
    <form className="assistant-composer" onSubmit={event => { event.preventDefault(); generate('change'); }}>
      <div className="assistant-suggestions">{suggestions[target.kind].map(([label, prompt]) =>
        <button type="button" key={label} disabled={disabled || !!pending} onClick={() => fill(prompt)}>{label}</button>)}
        {diagnostics[0] && <button type="button" disabled={disabled || !!pending}
          onClick={() => fill('修复当前校验问题：' + diagnostics[0].message)}>修复校验问题</button>}
      </div>
      <textarea ref={input} aria-label="修改要求" rows={3} maxLength={2000} disabled={disabled || !!pending} value={instruction}
        onChange={event => setSaved(value => ({ ...value, instruction: event.target.value }))}
        placeholder="描述希望调整的内容。生成提案后可逐项复核。" />
      <div className="assistant-actions">
        <button type="button" disabled={disabled || !!pending} onClick={() => generate('explain')}>解释依赖</button>
        <button className="primary" disabled={disabled || !!pending || !instruction.trim()}>生成修改提案</button>
      </div>
    </form>
    {disabled && <p className="muted">保存或取消当前编辑后可生成提案。来源规格更新时需先重新规划。</p>}
    {pending && <p role="status">{pending === 'apply' ? '正在应用并校验变更…' : '正在等待模型返回所选范围的结果…'}</p>}
    {error && <p role="alert">{error} {lastIntent && !pending && !stale && <button type="button" disabled={disabled}
      onClick={() => generate(lastIntent)}>重试生成</button>}</p>}
    {preview && <div className="change-preview">
      <h4>{preview.changes.length ? '修改提案' : '模型说明'}</h4><p className="inspection-text">{preview.explanation}</p>
      <p className="muted">基准草稿 r{preview.base_revision}{preview.package_id &&
        ' · ' + (packages.find(pack => pack.id === preview.package_id)?.name ?? preview.package_id)}</p>
      {stale && <div className="assistant-stale"><p role="alert">此提案基准已过期。请重新读取草稿并生成提案。</p>
        <button type="button" disabled={disabled || !!pending} onClick={onReload}>重新读取草稿</button></div>}
      {saved.requestText !== undefined && saved.requestText !== instruction.trim() &&
        <p className="muted">提案对应先前提交的请求。输入区的新内容尚未生成提案。</p>}
      {!!preview.changes.length && <>
        <p>{preview.changes.filter(delta => delta.kind === 'added').length} 新增 · {preview.changes.filter(delta => delta.kind === 'updated').length} 修改 ·
          {' '}{preview.changes.filter(delta => delta.kind === 'removed').length} 删除</p>
        {preview.changes.map(delta => <TaskDiff key={delta.task_id} delta={delta} expanded={preview.changes.length === 1} />)}
        <p>{preview.validation_report.valid ? '编排校验通过' : preview.can_apply ? '仍有既存校验问题' : '当前提案未通过应用条件'}</p>
      </>}
      <InspectIssues issues={[...preview.validation_report.errors, ...preview.validation_report.warnings]} />
      <details className="inspection-advanced"><summary>原始提案 JSON</summary><pre>{JSON.stringify(preview, null, 2)}</pre></details>
      <div className="assistant-actions">
        <button type="button" disabled={!!pending} onClick={() => { setError(''); setSaved(value => ({ instruction: value.instruction, preview: null })); }}>放弃提案</button>
        {!!preview.changes.length && <button type="button" className="primary"
          disabled={disabled || !!pending || stale || !canApplyPreview(preview, draft.revision, target.kind, target.id)}
          onClick={() => void perform('apply', async signal => {
            const updated = await api<Draft>(route + '/' + preview.id + '/apply', { expected_revision: preview.base_revision }, undefined, signal);
            if (!signal.aborted) { setSaved({ instruction: '', preview: null }); onApplied(updated); }
          })}>确认应用变更</button>}
      </div>
    </div>}
  </section>;
}
