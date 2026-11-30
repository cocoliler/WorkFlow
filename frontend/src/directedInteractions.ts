import type { DirectedRole, DirectedType, UserInteractionType } from './discussions';

export const directedLabels: Record<DirectedType, string> = {
  ask_agent: '定向提问',
  focused_analysis: '深入分析',
  compare_options: '比较方案',
  request_second_opinion: '请求其他专家',
  team_delegation: '交给主持人分派',
};

export function composerMode(mode: UserInteractionType) {
  if (mode === 'question' || mode === 'ask_agent') return 'question';
  return mode === 'requirement_change' ? 'change' : 'analysis';
}

export function resolveComposerMode(mode: UserInteractionType, targetRole?: string): UserInteractionType {
  if (mode === 'question' || mode === 'ask_agent') return targetRole ? 'ask_agent' : 'question';
  if (mode === 'team_delegation' || mode === 'focused_analysis') return targetRole ? 'focused_analysis' : 'team_delegation';
  return mode;
}

export function selectableRoles(roles: DirectedRole[], participantIds: ReadonlySet<string>,
  selectedId: string, otherExpert: boolean, referencedRole?: string) {
  return [...new Map(roles.map((role) => [role.role, role])).values()].filter((role) =>
    otherExpert ? role.role !== referencedRole : participantIds.has(role.role) || role.role === selectedId);
}

export function mentionAt(text: string, caret: number) {
  const match = /(?:^|\s)[@＠]([^\s@＠]*)$/u.exec(text.slice(0, caret));
  if (!match) return null;
  const start = caret - match[1].length - 1;
  const suffix = /^[^\s@＠]*/u.exec(text.slice(caret))?.[0] ?? '';
  return { query: match[1], start, end: caret + suffix.length };
}

export function matchingRoles(roles: DirectedRole[], query: string) {
  const term = query.toLowerCase();
  return roles.filter((role) => role.role.toLowerCase().includes(term) || role.name.toLowerCase().includes(term));
}

export function nextOption(index: number, delta: number, count: number) {
  if (!count) return -1;
  if (index < 0) return delta > 0 ? 0 : count - 1;
  return (index + delta + count) % count;
}
