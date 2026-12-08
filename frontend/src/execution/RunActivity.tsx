import { useEffect, useRef, useState } from 'react';
import { api } from '../apiClient';
import { RunControls } from './RunControls';
import { groupAgentSessions, sessionTokens, type AgentSession } from './agentSessions';
import { cancelState, modelUsage, readRunEvent, terminalRunEvent, type RunEvent } from './runEvents';
import { groupWorkflowNodes, workflowOutcomeLabel, type WorkflowNode, type WorkflowStage } from './workflowOptions';

export type RunSummary = {
  id: string; binding_id: string; plan_revision_id: string;
  status: string; created_at: string; updated_at: string; error_code: string | null;
};

export type RunSnapshot = RunSummary & {
  snapshot_seq: number;
  cancel_requested?: boolean;
  control_revision: number;
  retry_available?: boolean;
  reconciliation_required?: boolean;
  accepts_guidance?: boolean;
  approvals?: { id: string; node_id: string; status: string; subject_hash: string; expires_at: string;
    subject: { title: string; action: string; inputs: { id: string; port: string; sha256: string }[] } }[];
  agents?: AgentSession[];
  nodes: WorkflowNode[];
  stages?: WorkflowStage[];
  artifacts: { id: string; node_id: string; deliverable_id: string; path: string; sha256: string; size_bytes: number }[];
};

const states: Record<string, string> = {
  PENDING: '等待', QUEUED: '已排队', READY: '就绪', RUNNING: '运行中', SUCCEEDED: '验证通过',
  FAILED: '失败', BLOCKED: '已阻塞', INTERRUPTED: '已中断', CANCELED: '已取消', CANCELLED: '已取消',
  SKIPPED: '已跳过', PAUSING: '正在等待安全暂停点', PAUSED: '已暂停',
  WAITING_USER: '等待人工审批', WAITING_APPROVAL: '待审批',
};
const nodeKinds: Record<string, string> = {
  start: '开始', end: '结束', agent: 'Agent', review: '评审',
  condition: '分支判断', tool: '校验工具', build: '打包', human: '人工审批', llm: '结构化模型',
};
const names: Record<string, string> = {
  'run.created': '创建运行', 'run.started': '开始运行', 'run.succeeded': '运行验证通过',
  'run.failed': '运行失败', 'run.interrupted': '运行中断', 'run.cancel_requested': '请求取消运行',
  'run.pause_requested': '请求暂停', 'run.paused': '已保存暂停检查点', 'run.resumed': '请求恢复',
  'run.waiting_user': '等待人工审批', 'run.retry_requested': '重新调度未完成任务',
  'run.checkpoint_restored': '已恢复检查点', 'run.reconciled': '已核对未确认的操作',
  'approval.requested': '请求审批', 'approval.resolved': '审批已处理',
  'instruction.received': '收到用户指导', 'instruction.applied': '指导已进入 Agent 上下文',
  'instruction.rejected': '指导未应用',
  'node.ready': '任务就绪', 'node.started': '开始任务', 'node.succeeded': '任务验证通过',
  'node.failed': '任务失败', 'node.blocked': '任务阻塞', 'node.skipped': '已跳过任务',
  'condition.selected': '已选择分支', 'condition.resolved': '已选择分支',
  'workflow.check.completed': '工作流校验完成',
  'workflow.package.completed': '工作流打包完成', 'review.completed': '评审完成',
  'delivery.verification.completed': '软件构建验证通过', 'delivery.manifest.created': '已生成交付清单',
  'delivery.accepted': '用户已验收', 'tool.output': '工具输出', 'tool.output.delta': '工具输出',
  'attempt.started': '开始尝试', 'attempt.completed': '尝试结束',
  'agent.started': '开始 Agent', 'agent.completed': 'Agent 完成', 'agent.failed': 'Agent 失败',
  'agent.model.retrying': '模型输出截断，有限重试', 'agent.repair.requested': '请求修复', 'agent.message': 'Agent 说明',
  'agent.spawned': '创建子会话', 'agent.cancel_requested': '请求取消子会话', 'agent.canceled': '子会话已取消',
  'agent.input.queued': '已排队补充指令', 'agent.joined': '收取子会话结果', 'agent.output.adopted': '采纳子会话产物',
  'agent.context.compacted': '整理会话上下文',
  'model.started': '调用模型', 'model.completed': '收到模型结果',
  'tool.started': '开始工具调用', 'tool.completed': '工具调用结束',
  'verification.completed': '独立校验结束', 'artifact.registered': '登记验证产物',
  'artifact.diff': '候选文件变更',
};

export function runStatus(status: string) { return states[status] ?? status; }

const errorLabels: Record<string, string> = {
  REVIEW_CHANGES_REQUIRED: '评审要求修改',
  REVIEW_REPAIR_EVIDENCE_INVALID: '复审需要同类型的有效修订文件',
  REVIEW_REPAIRED_INPUT_STALE: '下游绑定了复审前的旧产物',
};

function ErrorCode({ code }: { code: string }) {
  return errorLabels[code] ? <span title={code}>{errorLabels[code]}</span> : <code>{code}</code>;
}

function terminalStatus(status: string) {
  return status === 'SUCCEEDED' || status === 'FAILED' || status === 'INTERRUPTED';
}

export function RunActivity({ root, projectId, runId }: { root: string; projectId: string; runId: string }) {
  const [snapshot, setSnapshot] = useState<RunSnapshot | null>(null);
  const [events, setEvents] = useState<RunEvent[]>([]);
  const [error, setError] = useState('');
  const [streamError, setStreamError] = useState('');
  const [refresh, setRefresh] = useState(0);
  const [sendingCancel, setSendingCancel] = useState(false);
  const [cancelError, setCancelError] = useState('');
  const cancelRequest = useRef<AbortController | null>(null);

  const path = root + '/execution-runs/' + encodeURIComponent(runId);
  const knownAgents = new Set(snapshot?.agents?.map(agent => agent.id));
  const cancellation = snapshot && cancelState(snapshot.status, snapshot.error_code,
    !!snapshot.cancel_requested || events.some(event => event.type === 'run.cancel_requested'));

  useEffect(() => () => cancelRequest.current?.abort(), [path]);

  async function requestCancel() {
    if (cancellation !== 'available' || cancelRequest.current) return;
    const controller = new AbortController();
    cancelRequest.current = controller;
    setCancelError('');
    setSendingCancel(true);
    try {
      const value = await api<RunSnapshot>(path + '/cancel', {}, undefined, controller.signal);
      if (!controller.signal.aborted) {
        setSnapshot(previous => previous && previous.snapshot_seq > value.snapshot_seq ? previous : value);
      }
    } catch (cause) {
      if (!controller.signal.aborted) setCancelError(cause instanceof Error ? cause.message : '无法请求取消运行。');
    } finally {
      if (cancelRequest.current === controller) cancelRequest.current = null;
      if (!controller.signal.aborted) setSendingCancel(false);
    }
  }

  useEffect(() => {
    const controller = new AbortController();
    let stream: EventSource | null = null;
    let cursor = 0;
    let last = -1;
    let timer: number | undefined;
    let reconnect: number | undefined;
    let retriedGap = false;

    setEvents([]);
    setError('');
    setStreamError('');

    function finish() {
      stream?.close();
      stream = null;
      setStreamError('');
    }

    async function loadSnapshot() {
      try {
        const value = await api<RunSnapshot>(path, undefined, undefined, controller.signal);
        if (controller.signal.aborted) return false;
        setSnapshot(previous => previous && previous.snapshot_seq > value.snapshot_seq ? previous : value);
        setError('');
        if (terminalStatus(value.status)) {
          last = value.snapshot_seq;
          window.clearInterval(timer);
          if (cursor >= last) finish();
        }
        return true;
      } catch (cause) {
        if (!controller.signal.aborted) setError(cause instanceof Error ? cause.message : '读取运行详情失败。');
        return false;
      }
    }

    function subscribe() {
      const source = new EventSource('/api/v1' + path + '/events?after_seq=' + cursor);
      stream = source;
      source.onopen = () => { if (stream === source) setStreamError(''); };
      source.onerror = () => {
        if (stream !== source) return;
        if (source.readyState !== EventSource.CLOSED) setStreamError('活动连接已断开，正在重连。');
        else setStreamError('活动连接已关闭，可手动重新同步。');
      };
      source.onmessage = message => {
        if (stream !== source) return;
        const result = readRunEvent(message.data, projectId, runId, cursor);
        if (result?.gap) {
          source.close();
          stream = null;
          setStreamError('活动记录有缺口，正在补读。');
          if (!retriedGap) reconnect = window.setTimeout(subscribe, 500);
          else setStreamError('活动记录补读失败，可手动重新同步。');
          retriedGap = true;
          return;
        }
        if (!result?.event) return;
        const event = result.event;
        cursor = event.seq;
        retriedGap = false;
        setEvents(previous => [...previous, event]);
        if (terminalRunEvent(event.type)) {
          finish();
          void loadSnapshot();
        } else if (last >= 0 && cursor >= last) {
          finish();
        }
      };
    }

    void loadSnapshot().then(loaded => {
      if (!loaded || controller.signal.aborted) return;
      if (last < 0) timer = window.setInterval(() => void loadSnapshot(), 1500);
      if (cursor < last || last < 0) subscribe();
    });

    return () => {
      controller.abort();
      stream?.close();
      stream = null;
      window.clearInterval(timer);
      window.clearTimeout(reconnect);
    };
  }, [path, projectId, refresh, runId]);

  return <section aria-labelledby="execution-activity-title" className="execution-section">
    <header className="execution-row">
      <h2 id="execution-activity-title">运行详情</h2>
      <div className="execution-actions">
        {(cancellation === 'available' || cancellation === 'requested') && <button type="button"
          disabled={sendingCancel || cancellation === 'requested'} onClick={() => void requestCancel()}>
          {sendingCancel ? '发送取消请求…' : cancellation === 'requested' ? '已请求取消' : '取消运行'}
        </button>}
        <button type="button" onClick={() => setRefresh(value => value + 1)}>重新同步</button>
      </div>
    </header>
    {error && <p role="alert">{error}</p>}
    {cancelError && <p role="alert">{cancelError}</p>}
    {!snapshot && !error && <p role="status">正在读取运行详情…</p>}
    {snapshot && <>
      <p className="execution-status" role="status">
        {cancellation === 'canceled' ? '已取消' : runStatus(snapshot.status)}
        {cancellation === 'requested' && ' · 正在取消'}
        {snapshot.error_code && cancellation !== 'canceled' && <> · <ErrorCode code={snapshot.error_code} /></>}
      </p>
      <dl className="execution-meta">
        <dt>运行 ID</dt><dd><code>{snapshot.id}</code></dd>
        <dt>冻结计划 ID</dt><dd><code>{snapshot.plan_revision_id}</code></dd>
      </dl>
      <RunControls path={path} snapshot={snapshot} refresh={() => setRefresh(value => value + 1)}
      update={value => setSnapshot(previous => previous && previous.snapshot_seq > value.snapshot_seq ? previous : value)} />
    {!!snapshot.nodes.length && <WorkflowNodes nodes={snapshot.nodes} stages={snapshot.stages} />}
      {!!snapshot.agents?.length && <AgentSessions sessions={snapshot.agents} />}
      {!!snapshot.artifacts.length && <><h3>验证产物</h3><ul className="execution-list">
        {snapshot.artifacts.map(artifact => <li key={artifact.id}>
          <strong>{artifact.deliverable_id}</strong> · {artifact.size_bytes.toLocaleString('zh-CN')} B
          <code>{artifact.path}</code>
          <small>SHA-256 <code>{artifact.sha256}</code></small>
        </li>)}
      </ul></>}
    </>}
    <h3>执行活动</h3>
    {streamError && <p role="status">{streamError}</p>}
    {events.length ? <ol className="execution-list execution-events">
      {events.map(event => <ActivityEntry key={event.seq} event={event} knownAgents={knownAgents} />)}
    </ol> : <p>暂无执行活动。</p>}
  </section>;
}

function nodeAnchor(nodeId: string) {
  return 'execution-node-' + nodeId;
}

function WorkflowNodes({ nodes, stages }: { nodes: WorkflowNode[]; stages?: WorkflowStage[] }) {
  const groups = groupWorkflowNodes(nodes, stages);
  return <>
    <h3>任务</h3>
    {groups.map(group => <div key={group.stageId ? 'stage:' + group.stageId : 'unassigned'}>
      {(group.stageId || groups.length > 1) &&
        <h4 className="execution-stage-title">{group.stageId ? <>阶段 <code>{group.stageId}</code></> : '未分组'}</h4>}
      <ul className="execution-list">
        {group.nodes.map(node => {
          const outcome = node.kind === 'condition' || node.kind === 'review' ? workflowOutcomeLabel(node.outcome) : null;
          return <li id={nodeAnchor(node.node_id)} key={node.node_id}>
            <strong>{node.title}</strong>
            {node.kind && nodeKinds[node.kind] && <> · {nodeKinds[node.kind]}</>}
            {' · '}{node.kind === 'review' && outcome ? '已出具报告' : runStatus(node.status)}
            {outcome && <> · {node.kind === 'condition' ? '分支' : '评审结果'} {outcome}</>}
          </li>;
        })}
      </ul>
    </div>)}
  </>;
}

function agentAnchor(agentId: string) {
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
      {used !== null && <span>{hasUnknownUsage ? '已确认用量' : '实际用量'} {used.toLocaleString('zh-CN')} token</span>}
      {hasUnknownUsage && <span>{unknownCalls.toLocaleString('zh-CN')} 次模型调用的用量未知</span>}
    </small>}
  </div>;
}

function AgentSessions({ sessions }: { sessions: AgentSession[] }) {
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

function ActivityEntry({ event, knownAgents }: { event: RunEvent; knownAgents: Set<string> }) {
  const { type, timestamp, node_id: nodeId, agent_id: agentId, parent_agent_id: parentAgentId,
    activity_id: activityId, payload } = event;
  const usage = modelUsage(event);
  const toolAnchor = typeof activityId === 'string' && activityId ? 'execution-tool-' + activityId : undefined;
  const toolOutput = type === 'tool.output.delta';
  const nodeLink = typeof nodeId === 'string' && nodeId ? '#' + encodeURIComponent(nodeAnchor(nodeId)) : null;
  const canceled = type === 'run.interrupted' && payload.code === 'EXECUTION_CANCELED';
  const outcome = ['review.completed', 'condition.selected', 'condition.resolved', 'node.succeeded'].includes(type)
    ? workflowOutcomeLabel(payload.outcome ?? payload.selected) : null;
  let title = type === 'node.succeeded' && outcome ? '节点完成' : names[type] ?? type;
  const change = payload.git_change;
  const gitPath = type === 'artifact.diff' && typeof change === 'object' && change !== null
    && 'path' in change && typeof change.path === 'string' ? change.path : null;
  if (gitPath) title = 'Git 补丁已验证';
  return <li id={type === 'tool.started' ? toolAnchor : undefined}>
    <small><time dateTime={timestamp}>{new Date(timestamp).toLocaleTimeString('zh-CN', { hour12: false })}</time></small>
    <div>
      <strong>{canceled ? '运行已取消' : title}</strong>
      {nodeLink && <> · <a href={nodeLink}><code>{nodeId}</code></a></>}
      {outcome && <> · {outcome}</>}
      {agentId && <> · {knownAgents.has(agentId)
        ? <a href={'#' + encodeURIComponent(agentAnchor(agentId))}>
          {parentAgentId ? '子 Agent' : '主 Agent'} <code>{agentId.slice(0, 8)}</code>
        </a>
        : <span>{parentAgentId ? '子 Agent' : 'Agent'} <code>{agentId.slice(0, 8)}</code></span>}</>}
      {typeof payload.model === 'string' && <> · <code>{payload.model}</code></>}
      {typeof payload.tool === 'string' && <> · <code>{payload.tool}</code></>}
      {toolOutput && toolAnchor && <> · <a href={'#' + encodeURIComponent(toolAnchor)}>查看工具调用</a></>}
      {typeof payload.code === 'string' && !canceled && <> · <ErrorCode code={payload.code} /></>}
      {typeof payload.exit_code === 'number' && <> · 退出码 {payload.exit_code}</>}
      {typeof payload.summary === 'string' && <div>{payload.summary}</div>}
      {usage && <> · {usage.total} token（输入 {usage.input}，输出 {usage.output}）</>}
      {(toolOutput || type === 'agent.message' || type === 'instruction.received')
        && typeof payload.text === 'string' && <div>{payload.text}</div>}
      {type === 'artifact.diff' && typeof payload.diff === 'string' && <details className="execution-diff">
        <summary>查看变更{gitPath ? <> · <code>{gitPath}</code></> :
          typeof payload.deliverable_id === 'string' && <> · <code>{payload.deliverable_id}</code></>}</summary>
        <pre><code>{payload.diff}</code></pre>
        {payload.truncated === true && <small>仅显示部分差异</small>}
      </details>}
    </div>
  </li>;
}
