export type AgentSession = {
  id: string;
  parent_agent_id: string | null;
  node_id: string;
  status: string;
  profile: string;
  budget?: { total_tokens?: number; token_budget_mode?: 'off' | 'soft' | 'hard' } | null;
  usage?: { total_tokens?: number; model_calls?: number; unknown_model_calls?: number } | null;
  error_code?: string | null;
};

type SessionGroup = { parent: AgentSession | null; children: AgentSession[] };

export function groupAgentSessions(sessions: AgentSession[]): SessionGroup[] {
  const groups = new Map<string, SessionGroup>();
  const detached: AgentSession[] = [];
  for (const session of sessions) {
    if (!session.parent_agent_id) groups.set(session.id, { parent: session, children: [] });
  }
  for (const session of sessions) {
    if (!session.parent_agent_id) continue;
    const group = groups.get(session.parent_agent_id);
    // 同一个节点内的已登记父会话才能认领子会话。
    if (group?.parent?.node_id === session.node_id) group.children.push(session);
    else detached.push(session);
  }
  return detached.length ? [...groups.values(), { parent: null, children: detached }] : [...groups.values()];
}

function tokenCount(value: unknown): number | null {
  return typeof value === 'number' && Number.isSafeInteger(value) && value >= 0 ? value : null;
}

export function sessionTokens(session: Pick<AgentSession, 'budget' | 'usage'>) {
  const used = tokenCount(session.usage?.total_tokens);
  const calls = tokenCount(session.usage?.model_calls);
  const unknownCalls = tokenCount(session.usage?.unknown_model_calls);
  return {
    budget: tokenCount(session.budget?.total_tokens),
    used: used === 0 && unknownCalls && (calls === null || unknownCalls >= calls) ? null : used,
    unknownCalls,
  };
}
