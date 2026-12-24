const implementationText = /\b(?:REQ|FR|NFR|ADR)-[\w-]+\b|\b(?:source_map|source_seqs|seq|priority|content\.requirements)(?![\w])|\/requirements\/\S+/iu;

export function reviewPlainText(text: string) {
  return text.replace(/\*\*([^*\n]+)\*\*|`([^`\n]+)`/gu, (_, bold, code) => bold ?? code)
    .replace(/\s+/gu, ' ').trim();
}

export function reviewSummary(text: string, fallback = '') {
  return reviewPlainText(text).split(/(?<=[。！？；!?;])\s*/u)
    .find(part => !implementationText.test(part) && /[\p{L}\p{N}]/u.test(part) && part.length <= 140) ?? fallback;
}

export function reviewQuestion(text: string) {
  const parts = reviewPlainText(text).split(/(?<=[。！？；!?;])\s*/u)
    .filter(part => !implementationText.test(part) && /[\p{L}\p{N}]/u.test(part) && part.length <= 140);
  const isImpact = (part: string) => /影响|后续.*(?:需要|依赖)/u.test(part);
  const prompt = parts.slice().reverse().find(part => /[？?]$/u.test(part))
    ?? parts.find(part => !isImpact(part)) ?? '';
  const title = /交付形式|交付物|运行平台|目标平台/u.test(prompt) ? '确认交付目标' : '';
  const impact = parts.find(part => part !== prompt && isImpact(part));
  return { title: title || (prompt ? '' : '确认待定事项'), prompt, impact,
    context: parts.find(part => part !== prompt && part !== impact) };
}

export function reviewOption(text: string) {
  return reviewPlainText(text).split(/(?<=[。！？；!?;])\s*/u)
    .filter(part => !implementationText.test(part)).join(' ');
}

export function gapReviewItem(rule: string, priority: string, objective: string, identity: string, targets: string[] = []) {
  const invalidReference = rule === 'relations.invalid';
  const category = priority === 'NEEDS_USER' ? 'confirm'
    : invalidReference || rule === 'engineering.acceptance' || rule === 'acceptance.observable'
      || priority === 'REQUIRED' ? 'repair' : 'advice';
  // The diagnostic encodes a directed relation. A shared missing target and
  // relation kind identify the same repair without merging unrelated references.
  const relation = invalidReference ? objective.match(/→\s*([^（）\s]+)（([^）]+)）\s*$/u) : null;
  return {
    category,
    key: category === 'confirm' ? identity
      : relation ? JSON.stringify([rule, relation[1], relation[2]])
      : targets.length ? JSON.stringify([rule, [...targets].sort(), objective]) : identity,
    label: invalidReference ? '存在失效引用' : reviewSummary(objective, '查看审查事项'),
  };
}

export function groupReviewItems<T extends { category: string; key: string; label: string }>(items: T[]) {
  const groups = new Map<string, { category: string; key: string; label: string; items: T[] }>();
  for (const item of items) {
    const key = JSON.stringify([item.category, item.key]);
    const existing = groups.get(key);
    if (existing) existing.items.push(item);
    else groups.set(key, { category: item.category, key, label: item.label, items: [item] });
  }
  return [...groups.values()];
}


export function automaticDepth(kind: 'candidate' | 'working_draft') {
  return kind === 'candidate' ? 'structured' : 'outline';
}

export function needsAutomaticCheck(report: { draft_id: string; stale: boolean } | undefined, draftId: string) {
  return !report || report.stale || report.draft_id !== draftId;
}

export function answerSelection(previous: string[], id: string, text: string) {
  if (!text.trim()) return previous.filter(key => key !== id);
  return previous.includes(id) || previous.length >= 12 ? previous : [...previous, id];
}

export function engineeringBlockers(count: number) {
  return `有 ${count} 项工程交接阻断`;
}

type Blocker = { gap_id?: string; rule_id?: string; description: string; target_object_refs: string[]; evidence_refs?: number[] };
export function reviewGate(canSign: boolean, status?: {
  signed: boolean; handoff_ready: boolean; review_accepted?: boolean; report_id: string | null; blockers: Blocker[];
}, failed = false) {
  const unique = new Map<string, Blocker>();
  for (const gap of status?.blockers ?? []) {
    const key = gap.gap_id || JSON.stringify([gap.rule_id, [...gap.target_object_refs].sort(), [...gap.evidence_refs ?? []].sort()]);
    unique.set(key, gap);
  }
  const signed = !!status?.signed;
  const blockers = signed && status?.handoff_ready ? [] : [...unique.values()];
  const checked = !!status?.report_id;
  const only = !status?.signed && canSign && (blockers.length > 0 || failed);
  const recovery = !signed || status?.handoff_ready ? undefined
    : !checked && status?.review_accepted !== false ? 'check' : 'revise';
  const title = signed ? !recovery ? '已签收 · 可交接'
    : recovery === 'check' ? '已签收 · 待检查工程交接'
    : blockers.length ? `已签收 · 工程交接受阻 ${blockers.length} 项`
    : status?.review_accepted === false ? '已签收 · 需修订并重新评审' : '已签收 · 需重新修订签收'
    : !canSign ? '需要确认或修订'
    : failed ? '检查未完成，可重试'
    : blockers.length ? `规格可签收 · 工程交接受阻 ${blockers.length} 项`
    : checked ? '规格可签收 · 工程预检通过' : '工程尚未检查';
  const label = !canSign || status?.signed ? '' : only ? '仅签收规格' : checked ? '确认并签收' : '检查并签收';
  return { blockers, title, label, only, failed, signed, recovery };
}
export type ReviewGate = ReturnType<typeof reviewGate>;

// Gap reports outlive their session state. Both views must use the live gate.
export function reviewTitle(gate: ReviewGate | undefined, sessionTitle: string) {
  return gate?.label || gate?.signed ? gate.title : sessionTitle;
}

export function semanticSummary(report?: {
  semantic_status: string; semantic_error?: string | null; semantic_total?: number | null; semantic_reused?: number;
  observations?: {scope: string; outcome: string; targets: string[]; rule: {detection_method: string}}[];
}) {
  if (!report || report.semantic_status === 'disabled') return '尚未进行 AI 风险复核';
  if (report.semantic_status !== 'complete') {
    const reasons: Record<string, string> = {timeout: '请求超时', input_too_large: '完整证据超出输入限额',
      missing_evidence: '缺少可验证的来源', invalid_semantic_output: '模型结果或引用无效', impact_model_config: '模型未配置'};
    const reason = reasons[report.semantic_error ?? ''] ?? (report.semantic_status === 'budget_exhausted' ? '预算不足' :
      report.semantic_status === 'unavailable' ? '当前模式不可用' : '模型调用失败');
    return `AI 风险复核未完成（${reason}），已保留规则检查结果`;
  }
  const checks = report.observations?.filter(item => item.rule.detection_method === 'semantic') ?? [];
  const range = checks.find(item => item.scope === '@semantic');
  if (range?.outcome === 'not_applicable') return '本次没有适用的复核对象';
  if (range?.outcome !== 'pass' || report.semantic_total == null) return 'AI 风险复核覆盖范围未知';
  const count = checks.filter(item => item.outcome === 'fail').length;
  const reused = report.semantic_reused ? '沿用本版复核结果，本次未调用模型。' : '';
  return `${reused}已复核 ${new Set(range.targets).size} / ${report.semantic_total} 个对象，` +
    (count ? `所选范围内发现 ${count} 项风险` : '所选范围内未发现新风险');
}


export function revisionProposal(verdict: string | null | undefined, reviewId: string | undefined,
  reopening: boolean, note: string) {
  if (verdict === 'revise' && !reopening) {
    if (!reviewId) return null;
    return { source: 'review_remediation' as const, reviewId, description: note.trim() || '按本版评审意见修订' };
  }
  return note.trim() ? { source: 'candidate_revision' as const, description: note.trim(), reviewId: undefined } : null;
}
