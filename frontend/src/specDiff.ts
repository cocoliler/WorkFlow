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
