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
