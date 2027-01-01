export type EventRow = { event_id: string; event_type: string; timestamp?: string;
  payload: { phase?: string; state?: string; unit?: string; status?: string; completed_package_count?: number } };

export const phases: Record<string, string> = {
  understanding: '读取项目设计', blueprint: '构建实施骨架', contract: '设计统一工程契约', modules: '细化工作包',
  reconciliation: '协调跨模块依赖与工程校验', repair: '局部修复', completed: '工程校验完成',
  needs_input: '等待用户补充', failed: '阶段失败',
};
const states: Record<string, string> = {
  reading_design: '读取设计与签收要求', started: '开始处理', repairing: '开始定向修复',
  rejected: '本次结果未通过校验', validated: '校验通过', validating: '正在工程校验',
  failed: '处理失败', needs_input: '等待补充信息',
};
const terminal: Record<string, string> = {
  SUCCEEDED: '候选计划已生成', FAILED: '规划失败', CANCELED: '规划已取消', NEEDS_INPUT: '等待补充信息',
};

export function mergeEvents(current: EventRow[], incoming: EventRow[]) {
  const seen = new Set(current.map(row => row.event_id));
  const next = incoming.filter(row => { if (seen.has(row.event_id)) return false; seen.add(row.event_id); return true; });
  return next.length ? [...current, ...next] : current;
}

export function groupActivity(rows: EventRow[], names: Record<string, string>) {
  const groups: { key: string; phase: string; title: string; rows: { id: string; label: string; time?: string; tone: string }[] }[] = [];
  for (const row of rows) {
    const { phase, state, unit, status } = row.payload;
    const isStage = row.event_type === 'planning.stage';
    if (isStage && (!phase || !state)) continue;
    const key = isStage ? phase! : row.event_type;
    const title = isStage ? phases[key] ?? key : row.event_type === 'planning.queued' ? '已加入规划队列'
      : row.event_type === 'planning.started' ? '规划运行' : terminal[status ?? ''] ?? '规划已结束';
    let group = groups.at(-1);
    if (group?.phase !== key) {
      group = { key: row.event_id, phase: key, title, rows: [] };
      groups.push(group);
    }
    const label = isStage ? (unit && (names[unit] || (unit !== phase ? phases[unit] ?? unit : ''))
      ? (names[unit] ?? phases[unit] ?? unit) + ' · ' : '') + (states[state!] ?? state) : title;
    group.rows.push({ id: row.event_id, label, time: row.timestamp,
      tone: state === 'failed' || state === 'rejected' || status === 'FAILED' ? 'error'
        : state === 'validated' || status === 'SUCCEEDED' ? 'done' : 'default' });
  }
  return groups;
}
