import { statusLabel as runStatus, statusTone } from '../observation/runModel';
import { groupAgentSessions, sessionTokens, type AgentSession } from './agentSessions';
import { ErrorCode } from './ExecutionErrorCode';
import type { RunSnapshot } from './RunActivity';
import type { RunEvent } from './runEvents';
import { workflowOutcomeLabel, type WorkflowNode } from './workflowOptions';

const nodeKinds: Record<string, string> = {
  start: '开始', end: '结束', agent: 'Agent', review: '评审',
  condition: '分支判断', tool: '校验工具', build: '打包', human: '人工审批', llm: '结构化模型',
};

export function nodeAnchor(nodeId: string) {
  return 'execution-node-' + nodeId;
}

export function TaskInspector({ snapshot, events }: { snapshot: RunSnapshot; events: RunEvent[] }) {
  const { nodes, artifacts, stages } = snapshot;
  const groups = new Map<string, { name: string; nodes: WorkflowNode[] }>();
  const stageOrder = new Map(stages?.flatMap(stage => stage.node_ids).map((id, index) => [id, index]));
  const attemptCounts = new Map<string, number>();
  const checkpointRestores = new Map<string, number>();
  const budgetAdaptations = new Map<string, { reason: string; sample: number }>();
  for (const event of events) {
    if (event.node_id && event.type === 'attempt.started') {
      attemptCounts.set(event.node_id, (attemptCounts.get(event.node_id) ?? 0) + 1);
    }
    if (event.node_id && event.type === 'node.checkpoint.restored') {
      checkpointRestores.set(event.node_id, (checkpointRestores.get(event.node_id) ?? 0) + 1);
    }
    if (event.node_id && event.type === 'node.budget.adapted') {
      budgetAdaptations.set(event.node_id, {
        reason: event.payload.reason === 'RECOVERABLE_HISTORY' ? '历史可恢复失败'
          : event.payload.reason === 'STABLE_SIMPLE_TASK' ? '连续稳定成功' : '静态预算',
        sample: typeof event.payload.sample_size === 'number' ? event.payload.sample_size : 0,
      });
    }
  }
  const ordered = [...nodes].sort((a, b) => (stageOrder.get(a.node_id) ?? Infinity) - (stageOrder.get(b.node_id) ?? Infinity));
  for (const node of ordered) {
    const pack = node.details?.work_packages[0];
    const gate = ['start', 'end', 'human', 'tool', 'build', 'review', 'condition'].includes(node.kind ?? '');
    const key = pack ? 'package:' + pack.id : gate ? 'gates' : 'stage:' + (node.stage_id ?? '');
    const group = groups.get(key) ?? { name: pack?.title ?? (gate ? '运行门禁' : node.stage_id ?? '工程任务'), nodes: [] };
    group.nodes.push(node);
    groups.set(key, group);
  }
  const active = nodes.filter(node => node.status === 'RUNNING');
  const completed = nodes.filter(node => node.status === 'SUCCEEDED').length;
  return <>
    <h3>工程任务</h3>
    <p className="execution-task-summary">{completed} / {nodes.length} 已完成
      {active.length > 0 && <> · {active.length} 项执行中</>}{active.length > 1 && '（并行）'}</p>
    {[...groups].map(([id, group]) => {
      const done = group.nodes.filter(node => node.status === 'SUCCEEDED').length;
      const skipped = group.nodes.filter(node => node.status === 'SKIPPED').length;
      const waiting = group.nodes.some(node => node.status.startsWith('WAITING'));
      const failed = group.nodes.some(node => ['FAILED', 'BLOCKED', 'INTERRUPTED'].includes(node.status));
      return <section key={id} className="execution-task-group">
        <h4>{group.name}<small>{done}/{group.nodes.length} · {failed ? '有阻断' : waiting ? '等待门禁'
          : group.nodes.some(node => node.status === 'RUNNING') ? '执行中'
            : skipped === group.nodes.length ? '已跳过' : done + skipped === group.nodes.length ? '完成' : '待处理'}</small></h4>
        {group.nodes.map(node => {
          const outcome = node.kind === 'condition' || node.kind === 'review' || node.outcome === 'reused'
            ? workflowOutcomeLabel(node.outcome) : null;
          const details = node.details;
          const outputs = artifacts.filter(item => item.node_id === node.node_id);
          return <details id={nodeAnchor(node.node_id)} key={node.node_id} className="execution-task">
            <summary><strong>{node.title}</strong><small data-tone={statusTone(node.status)}>
              {node.kind === 'review' && outcome ? '已出具报告' : node.status === 'SUCCEEDED' ? '已完成' : runStatus(node.status)}
            </small></summary>
            <div className="execution-task-detail">
              {(node.kind || outcome) && <p>{nodeKinds[node.kind ?? ''] ?? node.kind}{outcome ? ' · ' + outcome : ''}</p>}
              {details?.objective && <p>{details.objective}</p>}
              {node.error_code && <p><ErrorCode code={node.error_code} /></p>}
              <dl className="execution-meta">
                {details?.source_task_id && <><dt>冻结任务</dt><dd><code>{details.source_task_id}</code></dd></>}
                {details?.requirement_refs.length ? <><dt>需求</dt><dd><code>{details.requirement_refs.join('、')}</code></dd></> : null}
                <dt>尝试</dt><dd>{attemptCounts.get(node.node_id) ?? '未记录'}</dd>
                {node.outcome === 'reused' && <><dt>节点来源</dt><dd>已验证节点缓存复用</dd></>}
                {node.status === 'SUCCEEDED' && node.outcome !== 'reused' && <>
                  <dt>节点来源</dt><dd>本轮重新计算并通过验证</dd>
                </>}
                {!!checkpointRestores.get(node.node_id) && <>
                  <dt>检查点恢复</dt><dd>{checkpointRestores.get(node.node_id)} 次候选/流式缓冲恢复</dd>
                </>}
                {budgetAdaptations.get(node.node_id) && (() => {
                  const adaptation = budgetAdaptations.get(node.node_id)!;
                  return <><dt>预算调整</dt><dd>{adaptation.reason} · {adaptation.sample} 条历史</dd></>;
                })()}
                {details?.input_artifacts.length ? <><dt>输入</dt><dd>{details.input_artifacts.map(input =>
                  <div key={input.port}><code>{input.node_id}/{input.deliverable_id}</code>{artifacts.some(item =>
                    item.node_id === input.node_id && item.deliverable_id === input.deliverable_id) && ' · 已登记'}</div>)}</dd></> : null}
                {details?.acceptance_criteria.length ? <><dt>验收</dt><dd>{details.acceptance_criteria.map((item, index) =>
                  <div key={index}>{item}</div>)}</dd></> : null}
              </dl>
              {outputs.length > 0 && <details><summary>已验证产物（{outputs.length}）</summary>
                <ul className="execution-list">{outputs.map(item => <li key={item.id}><strong>{item.deliverable_id}</strong>
                  <code>{item.path}</code><small>SHA-256 <code>{item.sha256}</code></small></li>)}</ul></details>}
            </div>
          </details>;
        })}
      </section>;
    })}
  </>;
}

export function agentAnchor(agentId: string) {
  return 'execution-agent-' + agentId;
}

function agentRole(agent: AgentSession) {
  if (!agent.parent_agent_id) return '主 Agent';
  if (agent.profile === 'implementation') return '实施子 Agent';
  if (agent.profile === 'review') return '评审子 Agent';
  return '子 Agent';
}

function AgentSessionSummary({ session }: { session: AgentSession }) {
  const { budget, used, unknownCalls } = sessionTokens(session);
  const hasUnknownUsage = unknownCalls !== null && unknownCalls > 0;
  const nodeLink = '#' + encodeURIComponent(nodeAnchor(session.node_id));
  return <div id={agentAnchor(session.id)} className="execution-agent">
    <div>
      <strong>{agentRole(session)}</strong> · <code title={session.id}>{session.id.slice(0, 8)}</code>
      {' · '}<a href={nodeLink}><code>{session.node_id}</code></a> · {runStatus(session.status)}
      {session.error_code && <> · <code>{session.error_code}</code></>}
    </div>
    {(budget !== null || used !== null || hasUnknownUsage) && <small className="execution-agent-tokens">
      {budget !== null && <span>{session.parent_agent_id ? '预留' : '总额度'} {budget.toLocaleString('zh-CN')} token</span>}
      {session.budget?.token_budget_mode && <span>策略 {session.budget.token_budget_mode === 'soft'
        ? '软预算' : session.budget.token_budget_mode === 'off' ? '不设目标' : '硬预算'}</span>}
      {used !== null && <span>{hasUnknownUsage ? '已确认用量' : '实际用量'} {used.toLocaleString('zh-CN')} token</span>}
      {hasUnknownUsage && <span>{unknownCalls.toLocaleString('zh-CN')} 次模型调用的用量未知</span>}
    </small>}
  </div>;
}

export function AgentSessions({ sessions }: { sessions: AgentSession[] }) {
  const groups = groupAgentSessions(sessions);
  return <section aria-labelledby="execution-agents-title">
    <h3 id="execution-agents-title">Agent 会话</h3>
    <ul className="execution-agents">
      {groups.map(({ parent, children }) => <li key={parent?.id ?? 'detached-sessions'}>
        {parent && <AgentSessionSummary session={parent} />}
        {children.length > 0 && <ul className="execution-agent-children" aria-label={parent ? '子会话' : '未关联主会话的子会话'}>
          {children.map(child => <li key={child.id}><AgentSessionSummary session={child} /></li>)}
        </ul>}
      </li>)}
    </ul>
  </section>;
}
