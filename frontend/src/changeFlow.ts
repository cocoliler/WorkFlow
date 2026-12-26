import type { ImpactProposal, ImpactReport } from './ChangeImpactCard';

// Apply this only to a newly returned analysis. Reading history never schedules work.
export function canPreparePreview(report: Pick<ImpactReport, 'analysis_status' | 'requires_confirmation'
  | 'effective_scope' | 'risk_level' | 'directly_affected' | 'clarification_questions'>) {
  return report.analysis_status === 'ready' && report.requires_confirmation === false
    && report.effective_scope === 'TARGETED' && report.risk_level !== 'high'
    && report.directly_affected.length === 1 && report.directly_affected[0].permission === 'proposed_change'
    && !report.clarification_questions.length;
}

export function groupChanges(proposals: ImpactProposal[], reports: ImpactReport[]) {
  const latest = new Map(reports.map(report => [report.change_id, report]));
  type Entry = { proposal: ImpactProposal; report?: ImpactReport };
  const active: Entry[] = [];
  const history: Entry[] = [];
  for (const proposal of proposals) {
    const report = latest.get(proposal.change_id);
    if (!report && (!proposal.analysis_required || proposal.status !== 'proposed')) continue;
    const closed = proposal.status !== 'proposed' || ['canceled', 'superseded'].includes(report?.analysis_status ?? '');
    (closed ? history : active).push({ proposal, report });
  }
  return { active, history };
}
