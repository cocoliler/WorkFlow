import type { Task } from './plan';

export const fields: Record<keyof Task, string> = {
  task_id: '任务 ID', name: '任务名称', description: '目标与实施约束', dependencies: '前置依赖', inputs: '输入产物',
  deliverables: '输出产物', acceptance_criteria: '验收条件', source_requirement_ids: '来源需求',
  assigned_role: '建议角色', priority: '优先级', stage: '阶段', category: '类别', rationale: '规划依据',
  assumptions: '假设', estimated_effort: '工时估算',
};

export function changedFields(before: Task | null, after: Task | null) {
  return (Object.keys(fields) as (keyof Task)[]).filter(key =>
    JSON.stringify(before?.[key]) !== JSON.stringify(after?.[key]));
}

export function listDelta(before: string[], after: string[]) {
  function difference(source: string[], comparison: string[]) {
    const counts = new Map<string, number>();
    comparison.forEach(value => counts.set(value, (counts.get(value) ?? 0) + 1));
    return source.filter(value => {
      const count = counts.get(value) ?? 0;
      if (count) counts.set(value, count - 1);
      return count === 0;
    });
  }
  const removed = difference(before, after);
  const added = difference(after, before);
  return { removed, added, reordered: !removed.length && !added.length && before.some((item, index) => item !== after[index]) };
}

export function canApplyPreview(preview: { can_apply: boolean; base_revision: number; target_kind: string; target_id: string },
                                revision: number, kind: string, id: string) {
  return preview.can_apply && preview.base_revision === revision && preview.target_kind === kind && preview.target_id === id;
}

export function compareTasks(before: Task[], after: Task[]) {
  const old = new Map(before.map(task => [task.task_id, task]));
  const next = new Map(after.map(task => [task.task_id, task]));
  return [...new Set([...old.keys(), ...next.keys()])].flatMap(id => {
    const previous = old.get(id) ?? null;
    const following = next.get(id) ?? null;
    const fields = changedFields(previous, following);
    return fields.length ? [{ task_id: id, kind: !previous ? 'added' as const : !following ? 'removed' as const : 'updated' as const,
      before: previous, after: following, fields }] : [];
  });
}
