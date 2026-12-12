import type { ActivityAttempt, Draft, Message, Session } from './discussions';

export type DisplayMode = 'compact' | 'standard' | 'detailed';

export type SpeechEvent =
  | { type: 'Message'; message: Message }
  | { type: 'Decision'; message: Message }
  | { type: 'Summary'; message: Message };

export type DiscussionEvent = SpeechEvent
  | { type: 'Thinking'; text: string }
  | { type: 'Progress'; messages: Message[] }
  | { type: 'ToolCall'; attempt: ActivityAttempt }
  | { type: 'Artifact'; draft: Draft; signed: boolean };

export type TimelineEntry = SpeechEvent | Extract<DiscussionEvent, { type: 'Progress' }>;

export const displayModes: Record<DisplayMode, string> = { compact: '简洁', standard: '标准', detailed: '详细' };

function isProgress(message: Message) {
  return message.kind === 'system' || (message.kind === 'decision' && message.role === 'host' && (
    message.text === '提交候选稿送审' || /^(点名回应|开定向补充轮)：/.test(message.text)
  ));
}

function isExecutionFailure(message: Message) {
  return /失败|超时|阻断|\b(?:error|failed|timeout|blocked)\b/i.test(message.text ?? '');
}

export function isCriticalMessage(message: Message) {
  return !!message.issue_ids?.length || ['challenge', 'decision', 'review', 'clarification', 'integration'].includes(message.kind)
    || isExecutionFailure(message) || /重要风险|关键风险|重大风险|高风险|必须确认|需要你确认|critical risk/i.test(message.text ?? '');
}

export function groupDiscussionMessages(messages: Message[]) {
  const groups: { key: number; round: number; topic?: string | null; messages: Message[] }[] = [];
  for (const message of messages) {
    const round = message.round_no ?? 0;
    const topic = message.topic_id || null;
    const last = groups.at(-1);
    // Older records and user replies can omit the topic. Keep their chronological position.
    if (last && last.round === round && (!topic || !last.topic || last.topic === topic)) {
      last.topic ??= topic;
      last.messages.push(message);
    } else groups.push({ key: message.seq, round, topic, messages: [message] });
  }
  return groups;
}

export function visibleMessages(messages: Message[], mode: DisplayMode, reveal: number | null) {
  if (mode !== 'compact') return messages;
  return messages.filter((message) => message.seq === reveal || message.role === 'user' ||
    message.interaction_type === 'question' || message.interaction_type === 'directed_analysis' ||
    message.task_id?.includes(':analysis:') || message.task_id?.includes(':directed:') ||
    (isCriticalMessage(message) && (!isProgress(message) || isExecutionFailure(message))) ||
    (!isProgress(message) && ['agenda', 'decision', 'draft', 'review', 'integration', 'clarification', 'challenge'].includes(message.kind)));
}

export function timelineEntries(messages: Message[]): TimelineEntry[] {
  const entries: TimelineEntry[] = [];
  for (const message of messages) {
    if (isProgress(message) && !isExecutionFailure(message)) {
      const last = entries.at(-1);
      if (last?.type === 'Progress' && last.messages[0].role === message.role && last.messages[0].round_no === message.round_no
        && last.messages[0].topic_id === message.topic_id && last.messages[0].task_id === message.task_id
        && last.messages[0].input_version === message.input_version && last.messages[0].kind === message.kind
        && (!!message.task_id || last.messages[0].text === message.text)
        && (message.kind !== 'decision' || last.messages[0].text.split('：')[0] === message.text.split('：')[0])) {
        last.messages.push(message);
      } else {
        entries.push({ type: 'Progress', messages: [message] });
      }
    } else if (message.kind === 'decision') {
      entries.push({ type: 'Decision', message });
    } else if (message.kind === 'integration') {
      entries.push({ type: 'Summary', message });
    } else {
      entries.push({ type: 'Message', message });
    }
  }
  return entries;
}

export function discussionArtifact(session: Session | null): Extract<DiscussionEvent, { type: 'Artifact' }> | null {
  const draft = session?.active_draft;
  if (!draft) return null;
  const signed = session.drafts.some((version) => version.draft_id === draft.draft_id && version.signed) || session.status === 'completed';
  return { type: 'Artifact', draft, signed };
}

export function discussionBudgetError(code?: string | null) {
  if (code === 'discussion_budget_exhausted') return '会话剩余 token 不足';
  if (code === 'discussion_call_budget_exhausted') return '会话模型调用次数已用完';
  return null;
}

export function workingDraftStatus(session: Session) {
  const draft = session.initial_draft;
  if (session.status === 'paused') return '讨论已暂停';
  if (session.status === 'canceled') return '讨论已取消';
  if (draft && session.status === 'awaiting_confirmation') return '等待用户确认';
  if (session.waiting_for === 'user_input') return '等待用户补充';
  if (!draft && session.waiting_for === 'host_agenda') {
    const host = session.participants.find((participant) => participant.role === 'host');
    if (session.adaptive_draft?.status === 'blocked') return '已达生成预算';
    if (session.adaptive_draft?.status === 'paused') return '生成暂停';
    if (host?.status === 'failed') return '生成失败';
    if (host?.status === 'running') return '正在生成';
    return session.agent_mode === 'off' ? '等待主持人' : '等待生成';
  }
  if (!draft) return '当前需求暂无草稿';
  if (session.status === 'reviewing') return '候选稿正接受独立评审';
  if (session.status === 'discussing') {
    const failed = session.participants.some((person) => person.role !== 'user' && person.status === 'failed');
    if (failed) return '后续讨论有执行失败，草稿已保留';
    if (['statements', 'challenge', 'responses', 'stances', 'integration'].includes(session.phase ?? '')) return '专业审查中';
  }
  return '';
}
