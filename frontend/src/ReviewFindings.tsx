import { requirementTarget } from './specDiff';
import { DiscussionMessageText } from './DiscussionMessageText';
import { messagePreview } from './messagePreview';
import type { Finding, Requirement, Session } from './discussions';

export const verdictLabels: Record<string, string> = { pass: '通过', revise: '建议修订', needs_input: '需要补充' };
const severityLabels: Record<string, string> = {
  blocking: '阻断问题', major: '主要问题', minor: '普通建议', advisory: '建议',
  critical: '严重问题', warning: '警告', info: '提示', error: '错误',
};

export function ReviewConclusion({ review, version, summary }: {
  review: Session['reviews'][number]; version?: number; summary?: string | null;
}) {
  const counts = new Map<string, number>();
  for (const finding of review.findings) {
    if (finding.severity) counts.set(finding.severity, (counts.get(finding.severity) ?? 0) + 1);
  }
  return <div className="review-conclusion" data-verdict={review.verdict}>
    <small>独立评审结论{version !== undefined && ` · 候选规格 v${version}`}</small>
    <h3>{verdictLabels[review.verdict] ?? review.verdict}</h3>
    {summary && <DiscussionMessageText text={messagePreview(summary, 300)} agentProse />}
    {!!counts.size && <div className="finding-counts">{[...counts].map(([severity, n]) =>
      <span key={severity} data-severity={severity}>{n} 项{severityLabels[severity] ?? severity}</span>)}</div>}
  </div>;
}

export function ReviewFindings({ findings, requirements, openRequirement, locate, sourceLabel, detailed }: {
  findings: Finding[];
  requirements?: Requirement[];
  openRequirement?: (id: string) => void;
  locate?: (seq: number) => void;
  sourceLabel?: (seq: number) => string;
  detailed?: boolean;
}) {
  return <ol className="review-findings">{findings.map((finding, index) => {
    const target = finding.target_item;
    const id = requirements && (requirementTarget(target ?? '', requirements) ?? requirementTarget(finding.path ?? '', requirements));
    const body = (finding.summary || finding.message || '').trim();
    // Findings are plain text. Preview only at a sentence boundary, keeping the original in details.
    const lead = !detailed && body.length > 180
      ? body.match(/^[^。！？]*[。！？][」”】]?[^。！？]*[。！？][」”】]?/u)?.[0] ?? body
      : body;
    const condition = finding.close_condition?.trim();
    const technical = [finding.path, target, finding.code, finding.issue_id, finding.responsible_role].filter(Boolean);
    return <li className="review-finding" key={finding.finding_id ?? index}>
      <div className="finding-meta"><strong data-severity={finding.severity}>{severityLabels[finding.severity ?? ''] ?? finding.severity ?? '评审意见'}</strong>
        {finding.finding_id && <small>{finding.finding_id}</small>}</div>
      {body && <div className="finding-lead"><DiscussionMessageText text={lead} agentProse={!detailed} /></div>}
      {id && openRequirement ? <button type="button" onClick={() => openRequirement(id)}>关联需求 {id}</button>
        : target && !target.startsWith('/') && <small>关联条目 {target}</small>}
      {(condition || body !== lead || technical.length > 0 || finding.source_seqs?.length || (finding.message && finding.message !== body)) ?
        <details className="finding-details" open={detailed || undefined}><summary>查看完整意见与依据</summary>
          {body !== lead && <p>{body}</p>}
          {finding.message && finding.message !== body && <p>{finding.message}</p>}
          {condition && <div className="finding-condition"><strong>关闭条件</strong><p>{condition}</p></div>}
          {!!finding.source_seqs?.length && <div className="finding-sources">来源 {finding.source_seqs.map(seq => locate
            ? <button key={seq} onClick={() => locate(seq)}>{sourceLabel?.(seq) ?? `#${seq}`}</button> : <span key={seq}> #{seq}</span>)}</div>}
          {!!technical.length && <dl className="finding-fields">{([
            ['目标', target], ['路径', finding.path], ['代码', finding.code], ['关联问题', finding.issue_id], ['负责角色', finding.responsible_role],
          ] as const).filter(([, value]) => value).map(([label, value]) => <div key={label}><dt>{label}</dt><dd><code>{value}</code></dd></div>)}</dl>}
        </details> : null}
    </li>;
  })}</ol>;
}
