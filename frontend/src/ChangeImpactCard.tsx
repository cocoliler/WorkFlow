import { useState } from 'react';
import type { ReactNode } from 'react';
import type { ChangeScope } from './discussions';
import './changeImpact.css';

export type ImpactProposal = {
  change_id: string; enrichment?: { report_id: string } | null; session_id: string; description: string; scope: ChangeScope;
  status: string; analysis_required: boolean;
  target: { kind: 'input' | 'working_draft' | 'candidate'; item_id?: string | null };
  source: 'requirement_change' | 'candidate_revision' | 'review_remediation' | 'agent_suggestion' | 'execution_feedback';
  source_ref?: string; source_seqs: number[];
};
type ImpactItem = {
  object_id: string | null; kind: string; title: string; reason: string; source_seqs: number[];
  permission: 'proposed_change' | 'check_only' | 'protected';
  path: { source_id: string; target_id: string; relation: string }[];
};
export type ImpactReport = {
  report_id: string; change_id: string; session_id: string; base_draft_id: string; base_revision: number; input_version: number;
  requested_scope: ChangeScope; effective_scope: string; risk_level: 'low' | 'medium' | 'high';
  analysis_status: string; error_code?: string; supplement: string;
  directly_affected: ImpactItem[]; indirectly_affected: ImpactItem[]; potentially_affected: ImpactItem[];
  protected_objects: ImpactItem[]; unaffected: { object_id: string; title: string }[];
  required_roles: string[]; clarification_questions: string[]; unknown_relationships: string[];
  related_issue_ids: string[]; source_seqs: number[];
};

const scopes: Record<string, string> = {
  NO_OP: '无实质变化', DIRECT: '直接处理', TARGETED: '局部修改', CROSS_MODULE: '跨模块修改',
  GLOBAL: '全局变更', NEEDS_CLARIFICATION: '需要澄清',
};
const states: Record<string, string> = {
  failed: '分析失败', confirmed: '计划已确认', canceled: '已取消', stale: '基线已过期',
};
const risks = { low: '低风险', medium: '中等风险', high: '高风险' };
const relations: Record<string, string> = {
  depends_on: '依赖', contains: '包含', actor: '参与角色', permission: '权限', scenario_flow: '场景流程',
  flow_module: '流程模块', acceptance: '验收条件', constraint: '约束', review: '评审问题', covers: '覆盖',
};

export function ChangeImpactCard({ proposal, report, busy, analyzing, canRebase, roleLabels, locate, objectAction, analyze, command, footer }: {
  proposal: ImpactProposal; report?: ImpactReport; busy: boolean; analyzing: boolean; canRebase: boolean;
  roleLabels: Record<string, string>; locate: (seq: number) => void;
  objectAction: (id: string, kind: string) => (() => void) | undefined;
  analyze: (scope: ChangeScope, supplement: string) => void;
  command: (action: 'confirm' | 'cancel', constraintIds?: string[]) => void;
  footer?: ReactNode;
}) {
  const [editing, setEditing] = useState(false);
  const [scope, setScope] = useState(report?.requested_scope ?? proposal.scope);
  const [supplement, setSupplement] = useState(report?.supplement ?? '');
  const status = report?.analysis_status;
  const closed = status === 'confirmed' || status === 'canceled' || proposal.status !== 'proposed';
  const upgrade = report?.requested_scope === 'local' && ['GLOBAL', 'CROSS_MODULE'].includes(report.effective_scope);
  const constraintIds = report?.directly_affected.flatMap(item =>
    item.object_id && item.permission === 'protected' ? [item.object_id] : []) ?? [];
  const onlyConstraintQuestions = status === 'needs_clarification' && proposal.source === 'requirement_change'
    && constraintIds.length > 0 && report?.clarification_questions.every(question => [
      '请确认拟调整的硬性约束及其适用范围。', '本次变更涉及已确认约束，请先确认约束变更。',
    ].includes(question));
  function sources(seqs: number[]) {
    return seqs.map(seq => <button className="quiet-control" key={seq} type="button"
      aria-label={`定位消息 ${seq}`} onClick={() => locate(seq)}>#{seq}</button>);
  }
  function objectTitle(item: ImpactItem) {
    const action = item.object_id ? objectAction(item.object_id, item.kind) : undefined;
    return action ? <button className="quiet-control" type="button" onClick={action}>{item.title} ↗</button> : item.title;
  }
  function impacts(label: string, items: ImpactItem[]) {
    if (!items.length) return null;
    return <section><h4>{label}</h4><ul>{items.map((item, index) => <li key={item.object_id ?? index}>
      <strong>{objectTitle(item)}</strong> · {item.reason} {sources(item.source_seqs)}
      {item.path.length > 0 && <small>{item.path.map(link =>
        `${link.source_id} → ${link.target_id}（${relations[link.relation] ?? link.relation}）`).join(' / ')}</small>}
    </li>)}</ul></section>;
  }
  return <article className="change-impact room-surface" aria-label="需求变更影响报告">
    <header className="room-surface-header"><div><h3 className="room-heading">需求变更</h3><p>{proposal.description}</p></div>
      {report && status !== 'failed' && <span className="room-badge"
        data-tone={report.risk_level === 'low' ? undefined : 'attention'}>{risks[report.risk_level]}</span>}
    </header>
    <p className="impact-meta">{report && `基线 v${report.base_revision} · `}
      {(report?.requested_scope ?? proposal.scope) === 'local' ? '请求局部修改' : '请求全局变更'}
      {report && ` · ${scopes[report.effective_scope]}`}
      {status && states[status] && ` · ${states[status]}`}
    </p>
    {upgrade && <p className="impact-notice">分析范围已扩大，请核对跨模块或全局影响后确认。</p>}
    {analyzing && <p role="status">正在分析影响…</p>}
    {status === 'stale' && <p>当前草稿已变更。可基于当前草稿重新创建提案。</p>}
    {status === 'failed' && <p role="status">分析失败，可重试。{report?.error_code && `（${report.error_code}）`}</p>}
    {!!report?.directly_affected.length && <section><h4>直接影响</h4><ul>{report.directly_affected.map((item, index) =>
      <li key={item.object_id ?? index}>{objectTitle(item)}</li>)}</ul></section>}
    {!!report?.required_roles.length && <section><h4>建议参与角色</h4>
      <ul className="impact-roles">{report.required_roles.map(role => <li key={role}>{roleLabels[role] ?? role}</li>)}</ul>
    </section>}
    {!!report?.clarification_questions.length && <section className="room-subsection"><h4>待确认问题</h4>
      <ul>{report.clarification_questions.map(question => <li key={question}>{question}</li>)}</ul></section>}
    {report && status !== 'failed' && <details><summary>查看影响依据</summary>
      {impacts('直接影响的依据', report.directly_affected)}
      {impacts('间接影响', report.indirectly_affected)}
      {impacts('可能受影响', report.potentially_affected)}
      {impacts('受保护约束', report.protected_objects)}
      {!!report.unaffected.length && <p>未发现关联：{report.unaffected.map(item => item.title).join('、')}</p>}
      {!!report.unknown_relationships.length && <p>待核实关联：{report.unknown_relationships.join('、')}</p>}
      {!!report.related_issue_ids.length && <p>关联问题：{report.related_issue_ids.join('、')}</p>}
      {sources(report.source_seqs)}
    </details>}
    {!closed && editing && <div className="impact-edit">
      <label>请求范围<select value={scope} onChange={event => setScope(event.target.value as ChangeScope)}>
        <option value="local">局部修改</option><option value="global">全局变更</option>
      </select></label>
      <label>补充变更信息<textarea rows={2} maxLength={4000} value={supplement}
        onChange={event => setSupplement(event.target.value)} /></label>
    </div>}
    {!closed && <div className="action-row">
      {status === 'ready' && report?.effective_scope !== 'NO_OP' && <button type="button" className="primary"
        disabled={busy || editing} onClick={() => command('confirm')}>确认计划</button>}
      {onlyConstraintQuestions && <button type="button" disabled={busy || editing}
        onClick={() => command('confirm', constraintIds)}>授权替换所列硬约束</button>}
      {editing ? <button type="button" disabled={busy} onClick={() => {
        analyze(scope, supplement.trim()); setEditing(false);
      }}>分析更新</button> : status === 'failed' || !report
        ? <button type="button" disabled={busy} onClick={() => analyze(scope, supplement)}>{report ? '重试分析' : '分析变更'}</button>
        : status === 'stale' ? <button type="button" disabled={busy || !canRebase} onClick={() => analyze(scope, supplement)}>基于当前草稿分析</button>
        : null}
      {status !== 'stale' && <button type="button" disabled={busy}
        onClick={() => setEditing(!editing)}>{editing ? '收起补充' : '补充信息或调整范围'}</button>}
      <button type="button" disabled={busy && !analyzing} onClick={() => command('cancel')}>取消变更</button>
    </div>}
    {footer}
  </article>;
}
