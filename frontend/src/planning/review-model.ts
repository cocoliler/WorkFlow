import type { Assumption, Draft, Frozen, Issue, Plan, Task, WorkPackage } from './plan';

export function versionTitle(version: Draft | Frozen) {
  return 'frozen_plan_id' in version
    ? (version.incremental ? '增量草稿 r' : '审核草稿 r') + version.revision
    : '冻结 v' + version.revision;
}

export function coverageLabel(id: string, coverage: { covered_ids: string[]; uncovered_ids: string[] }) {
  if (coverage.uncovered_ids.includes(id)) return '未覆盖';
  if (coverage.covered_ids.includes(id)) return '规划覆盖检查通过';
  return '无覆盖结论';
}

export function requirementLinks(id: string, tasks: Task[], packages: WorkPackage[]) {
  const related = tasks.filter(task => task.source_requirement_ids.includes(id));
  const ids = new Set(related.map(task => task.task_id));
  return { tasks: related, packages: packages.filter(pack =>
    pack.requirement_ids?.includes(id) || pack.task_ids.some(taskId => ids.has(taskId))) };
}

export function diagnosticTasks(issue: Issue, tasks: Task[]) {
  const ids = new Set(tasks.map(task => task.task_id));
  const index = /^\/tasks\/(\d+)(?:\/|$)/.exec(issue.path);
  const edges = issue.edges?.flatMap(edge => [edge.source, edge.target]) ?? [];
  const direct = [...edges, ...issue.task_ids ?? []].filter(id => ids.has(id));
  return [...new Set(direct.length ? direct : index && tasks[Number(index[1])] ? [tasks[Number(index[1])].task_id] : [])];
}

export function resolveCriticalAssumption(proposal: Plan, issue: Issue) {
  if (issue.code !== 'CRITICAL_ASSUMPTION') return null;
  const match = /^\/tasks\/(\d+)\/assumptions\/(\d+)(?:\/|$)/.exec(issue.path);
  if (!match) return null;
  const taskIndex = Number(match[1]);
  const assumptionIndex = Number(match[2]);
  const task = proposal.tasks[taskIndex];
  const assumption = task?.assumptions[assumptionIndex];
  if (!assumption || assumption.impact !== 'critical') return null;
  return {
    assumption,
    proposal: {
      ...proposal,
      tasks: proposal.tasks.map((row, index) => index === taskIndex ? {
        ...row,
        assumptions: row.assumptions.map((item, position) =>
          position === assumptionIndex ? { ...item, impact: 'low' as const } : item),
      } : row),
    },
  };
}

export function freezeReasons(options: {
  canFreeze: boolean | undefined; dirty: boolean; stale: boolean; valid: boolean; questions: number;
  assumptions: Assumption[]; accepted: string[]; incremental: boolean; reviewed: boolean;
}) {
  const reasons: string[] = [];
  if (options.canFreeze === undefined) reasons.push('等待读取当前版本的四层校验');
  if (options.canFreeze === false || !options.valid) reasons.push('当前版本存在阻断诊断');
  if (options.dirty) reasons.push('有未保存修改');
  if (options.stale) reasons.push('来源规格已更新');
  if (options.questions) reasons.push('还有待处理问题');
  if (options.assumptions.some(item => item.impact === 'critical')) reasons.push('还有关键假设需要处理');
  if (options.assumptions.some(item => item.impact === 'low' && !options.accepted.includes(item.id))) reasons.push('尚未确认全部低影响假设');
  if (options.incremental && !options.reviewed) reasons.push('尚未复核当前增量差异');
  return reasons;
}
