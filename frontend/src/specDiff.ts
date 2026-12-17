import type { Requirement } from './discussions';

function unmatched(from: string[], against: string[]) {
  const counts = new Map<string, number>();
  for (const text of against) counts.set(text, (counts.get(text) ?? 0) + 1);
  const remaining: string[] = [];
  const matched: string[] = [];
  for (const text of from) {
    const count = counts.get(text) ?? 0;
    if (count) {
      counts.set(text, count - 1);
      matched.push(text);
    } else remaining.push(text);
  }
  return { remaining, matched };
}

export function compareRequirements(previous: Requirement[], current: Requirement[]) {
  const oldById = new Map(previous.map(item => [item.id, item]));
  const newById = new Map(current.map(item => [item.id, item]));
  return [...new Set([...newById.keys(), ...oldById.keys()])].map(id => {
    const before = oldById.get(id);
    const after = newById.get(id);
    const added = unmatched(after?.acceptance_criteria ?? [], before?.acceptance_criteria ?? []);
    const removed = unmatched(before?.acceptance_criteria ?? [], after?.acceptance_criteria ?? []);
    const reordered = JSON.stringify(added.matched) !== JSON.stringify(removed.matched);
    const fields = (['text', 'priority', 'kind'] as const).filter(key => before?.[key] !== after?.[key]);
    const lineage = JSON.stringify(before?.source_seqs ?? []) !== JSON.stringify(after?.source_seqs ?? [])
      || JSON.stringify(before?.covers ?? []) !== JSON.stringify(after?.covers ?? []);
    const status: 'added' | 'removed' | 'modified' | 'unchanged' = !before ? 'added' : !after ? 'removed'
      : fields.length || added.remaining.length || removed.remaining.length || reordered || lineage ? 'modified' : 'unchanged';
    return { id, before, after, status, fields, added: added.remaining, removed: removed.remaining, reordered, lineage };
  });
}

export function requirementTarget(value: string, items: Requirement[]) {
  const indexed = /^\/requirements\/(\d+)(?:\/|$)/.exec(value);
  return indexed ? items[Number(indexed[1])]?.id : items.find(item => item.id === value)?.id;
}

// Count identities, not priority flags, change records, or the number of edits.
export function describeRevision(entries: ReturnType<typeof compareRequirements>, changes: unknown) {
  const prior = new Set(entries.filter(e => e.before).map(e => e.id));
  const current = new Set(entries.filter(e => e.after).map(e => e.id));
  const removed = entries.filter(e => e.status === 'removed');
  const kept = prior.size - removed.length;
  const summary = `原 ${prior.size} 条，移出 ${removed.length} 条，保留 ${kept} 条，新增 ${current.size - kept} 条`;
  const destinations = new Map<string, {label: string; reason: string}>();
  const counts: Record<string, number> = {};
  const records = Array.isArray(changes) ? changes : [];
  for (const { id } of removed) {
    const matches = records.filter(row => row?.previous_id === id);
    const row = matches[0];
    const reason = typeof row?.reason === 'string' ? row.reason.trim() : '';
    const ids = row?.replacement_ids;
    let group = '未记录去向';
    let label = '';
    if (matches.length > 1 || (row && (!Array.isArray(ids) || ids.some((key: string) => !current.has(key))))) {
      group = '去向待核对';
    } else if (ids?.length) {
      if (ids.length > 1) group = '拆分';
      else if (prior.has(ids[0]) || records.some(other =>
        other?.previous_id !== id && prior.has(other?.previous_id) &&
        Array.isArray(other.replacement_ids) && other.replacement_ids.includes(ids[0]))) group = '合并';
      else group = '改为';
      label = (group === '改为' ? group : group + '至') + ' ' + ids.join('、');
    } else if (/待(?:用户)?(?:裁决|确认|决定)/.test(reason)) group = '待用户裁决';
    else if (/暂存|暂缓|延期|待验证/.test(reason)) group = '暂存';
    else if (reason) group = '未指定后继';
    counts[group] = (counts[group] ?? 0) + 1;
    destinations.set(id, {label: label || group, reason});
  }
  return { summary, counts, destinations };
}
