import type { DirectedTask, LocalDiscussion, Session } from './discussions';

const prefix = /^(?:我想(?:做|设计|开发|搭建|创建|建)|我希望(?:做|设计|开发|搭建|创建|建)|请(?:做|设计|开发|搭建|创建)|想(?:做|设计|开发)|做|设计|开发|搭建)(?:一个|一款|一套|个)?(?:简单的|用于)?/u;

export function sessionTitle(original: string, draftName?: string) {
  const preferred = draftName?.trim();
  if (preferred) return preferred;
  const text = original.trim().replace(/\s+/gu, ' ');
  const declared = /^(?:项目名称|项目名|名称|项目)[：:]\s*([^。！？；，,]+)/u.exec(text)?.[1]?.trim();
  if (declared) return declared;
  const first = text.split(/[。！？；，,]/u, 1)[0].replace(prefix, '').trim();
  return first || text || '未命名协作';
}

export function mergeHistory(items: LocalDiscussion[], active?: LocalDiscussion) {
  if (!active) return items;
  const recorded = items.find((item) => item.id === active.id);
  if (!recorded) return [active, ...items];
  return items.map((item) => item.id === active.id
    ? { ...item, status: active.status, title: item.title || active.title } : item);
}

const roleOrder = ['host', 'product', 'architect', 'designer', 'research', 'business', 'challenger', 'recorder', 'reviewer'];
const taskStates: Record<DirectedTask['execution_status'], string> = {
  QUEUED: 'queued', RUNNING: 'running', CANCELING: 'canceling', COMPLETED: 'succeeded',
  FAILED: 'failed', CANCELED: 'cancelled', STALE: 'stale',
};
const active = new Set(['running', 'canceling']);
const waiting = new Set(['pending', 'queued']);

export function agentTeam(session: Session) {
  const members = new Map(session.participants.filter((person) => person.role !== 'user').map((person) =>
    [person.role, { ...person, directed: undefined as DirectedTask | undefined }]));
  const byRole = new Map<string, DirectedTask[]>();
  for (const task of session.directed_tasks ?? []) {
    if (task.input_version !== session.input_version) continue;
    const list = byRole.get(task.target_role) ?? [];
    list.push(task);
    byRole.set(task.target_role, list);
  }
  for (const [role, tasks] of byRole) {
    tasks.sort((a, b) => b.focus_seq - a.focus_seq);
    const task = tasks.find((item) => active.has(taskStates[item.execution_status]))
      ?? tasks.find((item) => item.execution_status === 'QUEUED') ?? tasks[0];
    const member = members.get(role);
    const status = taskStates[task.execution_status];
    if (member && (active.has(member.status) || (waiting.has(member.status) && !active.has(status)))) continue;
    if (member && !active.has(status) && !waiting.has(status) && ['failed', 'timed_out', 'abandoned'].includes(member.status)) continue;
    members.set(role, { role, status, attempt_no: null, error_code: task.error_code, directed: task });
  }
  const order = (role: string) => roleOrder.includes(role) ? roleOrder.indexOf(role) : roleOrder.indexOf('challenger') - 0.5;
  return [...members.values()].sort((a, b) => order(a.role) - order(b.role) || a.role.localeCompare(b.role));
}

export const teamStatuses: Record<string, { label: string; icon: 'clock' | 'progress' | 'check' | 'alert' | 'minus' | 'pause' }> = {
  queued: { label: '等待中', icon: 'clock' }, pending: { label: '等待中', icon: 'clock' },
  running: { label: '运行中', icon: 'progress' }, canceling: { label: '正在取消', icon: 'progress' },
  done: { label: '已发言', icon: 'check' }, succeeded: { label: '已完成', icon: 'check' },
  failed: { label: '执行失败', icon: 'alert' }, timed_out: { label: '执行超时', icon: 'alert' },
  abandoned: { label: '已放弃', icon: 'minus' }, ignored: { label: '已忽略', icon: 'minus' },
  cancelled: { label: '已取消', icon: 'minus' }, stale: { label: '已失效', icon: 'minus' },
};
