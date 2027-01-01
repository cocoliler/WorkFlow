import { useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react';
import { api } from '../apiClient';
import { formatTime, statusLabel, statusTone } from '../observation/runModel';
import { useWorkspaceState } from '../workspaceMemory';
import { RunControls } from './RunControls';
import type { AgentSession } from './agentSessions';
import { agentAnchor, AgentSessions, nodeAnchor, TaskInspector } from './TaskInspector';
import { ErrorCode } from './ExecutionErrorCode';
import { acceptSnapshot, activityRows, assemblyChecks, assemblyPhase, cancelState, formatUsd, modelUsage,
  modelUsageCost, optimizationEventDetail, readRunEvent, usageSummaryText, type RunEvent, type RunUsage } from './runEvents';
import { workflowOutcomeLabel, type WorkflowNode, type WorkflowStage } from './workflowOptions';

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
  usage?: RunUsage | null;
  nodes: WorkflowNode[];
  stages?: WorkflowStage[];
  artifacts: { id: string; node_id: string; deliverable_id: string; path: string; sha256: string; size_bytes: number }[];
  template_bindings?: {
    template_id: string; version: string; manifest_hash: string;
    values_digest: string; projection_digest: string;
  }[];
  template?: {
    packs?: { template_id: string; version: string; manifest_hash: string }[];
  };
  delivery?: {
    status: string;
    release?: { id: string; status: string; manifest_hash: string; artifact_count: number; archive_sha256: string } | null;
    entry_path?: string | null;
    runnable_root?: string | null;
    files?: { target_path: string; sha256: string; size_bytes: number }[];
    verification?: { passed: number; failed: number; not_run: number };
    rework_attempts?: number;
  } | null;
};

const names: Record<string, string> = {
  'run.created': '创建运行', 'run.started': '开始运行', 'run.succeeded': '运行完成',
  'run.failed': '运行失败', 'run.interrupted': '运行中断', 'run.cancel_requested': '请求取消运行',
  'run.pause_requested': '请求暂停', 'run.paused': '已保存暂停检查点', 'run.resumed': '请求恢复',
  'run.waiting_user': '等待人工审批', 'run.retry_requested': '重新调度未完成任务',
  'run.checkpoint_restored': '已恢复检查点', 'run.reconciled': '已核对未确认的操作',
  'approval.requested': '请求审批', 'approval.resolved': '审批已处理',
  'instruction.received': '收到用户指导', 'instruction.applied': '指导已进入 Agent 上下文',
  'instruction.rejected': '指导未应用',
  'node.ready': '任务就绪', 'node.started': '开始任务', 'node.succeeded': '任务完成',
  'task.reused': '复用已验证工件',
  'node.checkpoint.restored': '恢复节点候选检查点', 'node.checkpoint.invalid': '忽略损坏的节点检查点',
  'node.budget.adapted': '调整节点模型预算',
  'node.budget.soft_exceeded': '节点 Token 软预算已超出',
  'node.failed': '任务失败', 'node.blocked': '任务阻塞', 'node.skipped': '已跳过任务',
  'condition.selected': '已选择分支', 'condition.resolved': '已选择分支',
  'workflow.check.completed': '工作流校验完成',
  'workflow.package.completed': '工作流打包完成', 'review.completed': '评审完成',
  'delivery.verification.completed': '软件构建验证通过', 'delivery.manifest.created': '已生成交付清单',
  'delivery.accepted': '用户已验收', 'tool.output': '工具输出', 'tool.output.delta': '工具输出',
  'delivery.released': '自动创建正式 Release', 'delivery.auto_release.failed': '自动发布未完成',
  'attempt.started': '开始尝试', 'attempt.completed': '尝试结束',
  'agent.started': '开始 Agent', 'agent.completed': 'Agent 完成', 'agent.failed': 'Agent 失败',
  'agent.model.retrying': '模型输出截断，有限重试', 'agent.repair.requested': '请求修复', 'agent.message': 'Agent 说明',
  'agent.spawned': '创建子会话', 'agent.cancel_requested': '请求取消子会话', 'agent.canceled': '子会话已取消',
  'agent.input.queued': '已排队补充指令', 'agent.joined': '收取子会话结果', 'agent.output.adopted': '采纳子会话产物',
  'agent.context.compacted': '整理会话上下文',
  'model.started': '调用模型', 'model.completed': '收到模型结果',
  'tool.started': '开始工具调用', 'tool.completed': '工具调用结束',
  'verification.completed': '独立校验结束', 'artifact.registered': '登记验证产物',
  'verification.manifest.created': '生成文档验证 Manifest',
  'verification.cache.hit': '复用宿主验证缓存', 'verification.cache.miss': '执行宿主验证并写入缓存',
  'budget.recovered': '重试前回收已释放的模型预算',
  'cache.gc.completed': '回收执行缓存对象',
  'template.cache.gc.completed': '回收未引用模板资产',
  'artifact.diff': '候选文件变更',
  'assembly.started': '开始组装产物', 'assembly.host.completed': '宿主检查完成',
  'assembly.agent.started': '开始独立验证', 'assembly.agent.completed': '独立验证结束',
  'assembly.cold.started': '开始交付包复验', 'assembly.cold.completed': '交付包复验结束',
  'artifact.cache.hit': '复用跨 Run 缓存产物', 'artifact.cache.stored': '写入跨 Run 产物缓存',
  'assembly.created': '组装与验证完成', 'assembly.failed': '组装或验证未通过',
  'rework.started': '开始返工', 'rework.completed': '本轮返工结束',
  'rework.stalled': '返工熔断（失败重复）', 'rework.exhausted': '返工轮次用尽',
  'acceptance.completed': '五层验收完成', 'assembly.imports.completed': '模块导入与接口检查完成',
  'assembly.service.completed': '服务启动与 API 集成测试完成',
  'repair.diagnosed': '定位失败责任模块', 'repair.task.created': '生成修复任务',
  'repair.started': '开始执行修复任务', 'repair.resolved': '修复任务已全部解决',
  'regression.started': '开始全量回归测试', 'regression.completed': '全量回归测试完成',
  'run.completeness_failed': '运行完整性校验未通过',
};

export const runStatus = statusLabel;

function terminalStatus(status: string) {
  return status === 'SUCCEEDED' || status === 'FAILED' || status === 'INTERRUPTED';
}

export function RunActivity({ root, projectId, runId }: { root: string; projectId: string; runId: string }) {
  const [snapshot, setSnapshot] = useState<RunSnapshot | null>(null);
  const latestSnapshot = useRef<RunSnapshot | null>(null);
  const [events, setEvents] = useState<RunEvent[]>([]);
  const [error, setError] = useState('');
  const [streamError, setStreamError] = useState('');
  const [refresh, setRefresh] = useState(0);
  const [sendingCancel, setSendingCancel] = useState(false);
  const [cancelError, setCancelError] = useState('');
  const [preview, setPreview] = useState<{ running: boolean; url?: string; error?: string }>({ running: false });
  const [previewBusy, setPreviewBusy] = useState(false);
  const cancelRequest = useRef<AbortController | null>(null);
  const cursorRef = useRef(0);
  const [tasksOpen, setTasksOpen] = useWorkspaceState('execution.tasks.open', () => true);

  const path = root + '/execution-runs/' + encodeURIComponent(runId);
  const knownAgents = new Set(snapshot?.agents?.map(agent => agent.id));
  const cancellation = snapshot && cancelState(snapshot.status, snapshot.error_code,
    !!snapshot.cancel_requested || events.some(event => event.type === 'run.cancel_requested'));
  const phase = snapshot?.status === 'RUNNING' ? assemblyPhase(events) : null;
  const templateReferences = snapshot?.template_bindings ?? snapshot?.template?.packs ?? [];
  const releaseUrl = snapshot?.delivery?.release
    ? '/api/v1/projects/' + encodeURIComponent(projectId) + '/execution-releases/'
      + encodeURIComponent(snapshot.delivery.release.id) + '/archive'
    : null;

  useEffect(() => () => cancelRequest.current?.abort(), [path]);

  useEffect(() => {
    const controller = new AbortController();
    setPreview({ running: false });
    void api<{ running: boolean; url?: string }>(
      path + '/preview', undefined, undefined, controller.signal,
    ).then(value => {
      if (!controller.signal.aborted) setPreview(value);
    }).catch(() => undefined);
    return () => controller.abort();
  }, [path]);

  function updateSnapshot(value: RunSnapshot) {
    const current = acceptSnapshot(latestSnapshot.current, value);
    latestSnapshot.current = current;
    setSnapshot(current);
    return current;
  }

  async function requestCancel() {
    if (cancellation !== 'available' || cancelRequest.current) return;
    const controller = new AbortController();
    cancelRequest.current = controller;
    setCancelError('');
    setSendingCancel(true);
    try {
      const value = await api<RunSnapshot>(path + '/cancel', {}, undefined, controller.signal);
      if (!controller.signal.aborted) {
        updateSnapshot(value);
      }
    } catch (cause) {
      if (!controller.signal.aborted) setCancelError(cause instanceof Error ? cause.message : '无法请求取消运行。');
    } finally {
      if (cancelRequest.current === controller) cancelRequest.current = null;
      if (!controller.signal.aborted) setSendingCancel(false);
    }
  }

  async function startPreview() {
    if (previewBusy) return;
    setPreviewBusy(true);
    try {
      setPreview(await api<{ running: boolean; url?: string }>(path + '/preview', {}));
    } catch (cause) {
      setPreview({ running: false, error: cause instanceof Error ? cause.message : '本地预览启动失败' });
    } finally {
      setPreviewBusy(false);
    }
  }

  async function stopPreview() {
    if (previewBusy) return;
    setPreviewBusy(true);
    try {
      setPreview(await api<{ running: boolean }>(
        path + '/preview', undefined, undefined, undefined, 'DELETE',
      ));
    } catch (cause) {
      setPreview({ running: false, error: cause instanceof Error ? cause.message : '本地预览停止失败' });
    } finally {
      setPreviewBusy(false);
    }
  }

  useEffect(() => {
    const controller = new AbortController();
    let stream: EventSource | null = null;
    let cursor = cursorRef.current;
    let last = -1;
    let poll: number | undefined;
    let reconnect: number | undefined;
    let flush: number | undefined;
    let snapshotTimer: number | undefined;
    let loading = false;
    let snapshotNeeded = false;
    let retries = 0;
    let buffered: RunEvent[] = [];

    setError('');
    setStreamError('');

    function flushEvents() {
      window.clearTimeout(flush);
      flush = undefined;
      if (!buffered.length) return;
      const batch = buffered;
      buffered = [];
      cursorRef.current = batch[batch.length - 1].seq;
      setEvents(previous => [...previous, ...batch]);
    }

    function finish() {
      stream?.close();
      stream = null;
      window.clearTimeout(reconnect);
      setStreamError('');
    }

    async function loadSnapshot() {
      if (loading || controller.signal.aborted) return;
      loading = true;
      try {
        const value = await api<RunSnapshot>(path, undefined, undefined, controller.signal);
        if (controller.signal.aborted) return;
        const current = updateSnapshot(value);
        setError('');
        if (terminalStatus(current.status)) {
          last = current.snapshot_seq;
          if (cursor >= last) {
            finish();
            window.clearInterval(poll);
          }
        } else last = -1;
      } catch (cause) {
        if (!controller.signal.aborted) setError(cause instanceof Error ? cause.message : '读取运行详情失败。');
      } finally {
        loading = false;
        if (snapshotNeeded && !controller.signal.aborted) scheduleSnapshot();
      }
    }

    function scheduleSnapshot() {
      snapshotNeeded = true;
      if (loading || snapshotTimer !== undefined) return;
      snapshotTimer = window.setTimeout(() => {
        snapshotTimer = undefined;
        snapshotNeeded = false;
        void loadSnapshot();
      }, 160);
    }

    function recover(source: EventSource) {
      if (stream !== source || controller.signal.aborted) return;
      source.close();
      stream = null;
      setStreamError('活动连接已断开，正在补读。');
      reconnect = window.setTimeout(subscribe, Math.min(4000, 500 * 2 ** Math.min(retries++, 3)));
    }

    function subscribe() {
      if (controller.signal.aborted || (last >= 0 && cursor >= last)) return;
      const source = new EventSource('/api/v1' + path + '/events?after_seq=' + cursor);
      stream = source;
      source.onopen = () => { if (stream === source) setStreamError(''); };
      source.onerror = () => recover(source);
      source.onmessage = message => {
        if (stream !== source) return;
        const result = readRunEvent(message.data, projectId, runId, cursor);
        if (result?.gap) return recover(source);
        if (!result?.event) return;
        const event = result.event;
        cursor = event.seq;
        retries = 0;
        buffered.push(event);
        flush ??= window.setTimeout(flushEvents, 45);
        if (/^(run|node|approval|artifact|assembly|rework)\./.test(event.type)) scheduleSnapshot();
        if (last >= 0 && cursor >= last) {
          finish();
          window.clearInterval(poll);
        }
      };
    }

    void loadSnapshot().then(() => {
      if (controller.signal.aborted || (last >= 0 && cursor >= last)) return;
      poll = window.setInterval(() => void loadSnapshot(), 6000);
      subscribe();
    });

    return () => {
      controller.abort();
      stream?.close();
      stream = null;
      window.clearInterval(poll);
      window.clearTimeout(reconnect);
      window.clearTimeout(flush);
      window.clearTimeout(snapshotTimer);
    };
  }, [path, projectId, refresh, runId]);

  return <section aria-labelledby="execution-activity-title" className="execution-run">
    <header className="execution-row execution-run-heading">
      <div>
        <h2 id="execution-activity-title">运行详情</h2>
        {snapshot && <p className="execution-status" data-tone={statusTone(snapshot.status)} role="status">
          {cancellation === 'canceled' ? '已取消' : runStatus(snapshot.status)}
          {cancellation === 'requested' && ' · 正在取消'}
          {phase && cancellation !== 'requested' && <> · {phase}</>}
          {snapshot.delivery && <> · 交付 {snapshot.delivery.status === 'DELIVERED' ? '已发布'
            : snapshot.delivery.status === 'RELEASE_FAILED' ? '发布未完成'
              : snapshot.delivery.status === 'FAILED' ? '验证未通过'
                : snapshot.delivery.status === 'VERIFIED' ? '已验证' : snapshot.delivery.status}</>}
          {snapshot.error_code && cancellation !== 'canceled' && <> · <ErrorCode code={snapshot.error_code} /></>}
        </p>}
        {snapshot?.usage && snapshot.usage.model_calls > 0 && <p className="execution-usage" role="status">
          {usageSummaryText(snapshot.usage)}
        </p>}
      </div>
      <div className="execution-actions">
        {snapshot && <button type="button" aria-expanded={tasksOpen} aria-controls="execution-task-panel"
          onClick={() => setTasksOpen(!tasksOpen)}>{tasksOpen ? '收起任务' : '展开任务'}</button>}
        {(cancellation === 'available' || cancellation === 'requested') && <button type="button"
          disabled={sendingCancel || cancellation === 'requested'} onClick={() => void requestCancel()}>
          {sendingCancel ? '发送取消请求…' : cancellation === 'requested' ? '已请求取消' : '取消运行'}
        </button>}
        {releaseUrl && <a className="execution-download" href={releaseUrl}>下载最终交付包</a>}
        {snapshot?.delivery?.status === 'DELIVERED' && (preview.running
          ? <>
            <a href={preview.url} target="_blank" rel="noreferrer">打开本地预览</a>
            <button type="button" disabled={previewBusy} onClick={() => void stopPreview()}>停止预览</button>
          </>
          : <button type="button" disabled={previewBusy} onClick={() => void startPreview()}>
            {previewBusy ? '正在启动预览…' : '启动本地预览'}</button>)}
        <button type="button" onClick={() => setRefresh(value => value + 1)}>重新同步</button>
      </div>
    </header>
    {error && <p role="alert">{error}</p>}
    {cancelError && <p role="alert">{cancelError}</p>}
    {preview.error && <p role="alert">{preview.error}</p>}
    {!snapshot && !error && <p role="status">正在读取运行详情…</p>}
    {snapshot && <>
      <details className="execution-run-source"><summary>运行来源</summary>
        <dl className="execution-meta">
          <dt>运行</dt><dd><code>{snapshot.id}</code></dd>
          <dt>冻结计划</dt><dd><code>{snapshot.plan_revision_id}</code></dd>
          <dt>创建于</dt><dd>{formatTime(snapshot.created_at)}</dd>
          <dt>模板版本</dt><dd>{templateReferences.length
            ? templateReferences.map(item => <div key={item.template_id + item.version}>
              <code>{item.template_id}@{item.version}</code> · <code>{item.manifest_hash}</code>
            </div>)
            : '未使用版本化模板'}</dd>
        </dl>
      </details>
      {snapshot.delivery && <section className="execution-section" aria-labelledby="run-delivery-title">
        <h3 id="run-delivery-title">交付结果</h3>
        <dl className="execution-meta">
          <dt>交付状态</dt><dd data-tone={snapshot.delivery.status === 'DELIVERED' ? 'ok' : undefined}>
            {snapshot.delivery.status}</dd>
          <dt>入口</dt><dd><code>{snapshot.delivery.entry_path ?? '未生成'}</code></dd>
          <dt>验证</dt><dd>{snapshot.delivery.verification?.passed ?? 0} 通过 ·
            {snapshot.delivery.verification?.failed ?? 0} 失败 ·
            {snapshot.delivery.verification?.not_run ?? 0} 未执行</dd>
          <dt>返工</dt><dd>{snapshot.delivery.rework_attempts ?? 0} 轮</dd>
        </dl>
        {!!snapshot.delivery.files?.length && <details><summary>可运行文件树 · {snapshot.delivery.files.length} 个</summary>
          <ul className="execution-list">{snapshot.delivery.files.map(file => <li key={file.target_path}>
            <code>{file.target_path}</code>
            <small>{file.size_bytes.toLocaleString('zh-CN')} B · <code>{file.sha256.slice(0, 12)}</code></small>
          </li>)}</ul>
        </details>}
      </section>}
      <RunControls path={path} snapshot={snapshot} refresh={() => setRefresh(value => value + 1)}
        update={updateSnapshot} />
    </>}
    <div className="execution-run-grid" data-tasks={!!snapshot && tasksOpen}>
      <ActivityFeed events={events} snapshot={snapshot} error={streamError} knownAgents={knownAgents}
        openTasks={() => setTasksOpen(true)} />
      {snapshot && <aside id="execution-task-panel" hidden={!tasksOpen} className="execution-task-panel" aria-label="工程任务">
        <TaskInspector snapshot={snapshot} events={events} />
        {!!snapshot.agents?.length && <details><summary>Agent 会话与资源</summary>
          <AgentSessions sessions={snapshot.agents} /></details>}
      </aside>}
    </div>
  </section>;
}

function ActivityFeed({ events, snapshot, error, knownAgents, openTasks }: {
  events: RunEvent[]; snapshot: RunSnapshot | null; error: string; knownAgents: Set<string>; openTasks: () => void;
}) {
  const [technical, setTechnical] = useState(false);
  const [older, setOlder] = useState(0);
  const [atBottom, setAtBottom] = useState(true);
  const [readerStart, setReaderStart] = useState<number | null>(null);
  const pane = useRef<HTMLDivElement>(null);
  const prepend = useRef<number | null>(null);
  const rows = useMemo(() => activityRows(events, technical), [events, technical]);
  const titles = useMemo(() => new Map(snapshot?.nodes.map(node => [node.node_id, node.title])), [snapshot?.nodes]);
  const start = Math.min(Math.max(0, rows.length - 70 - older), readerStart ?? Infinity);
  useLayoutEffect(() => {
    if (!pane.current) return;
    if (prepend.current !== null) {
      pane.current.scrollTop += pane.current.scrollHeight - prepend.current;
      prepend.current = null;
    } else if (atBottom) pane.current.scrollTop = pane.current.scrollHeight;
  }, [atBottom, rows.length, start]);
  function scrolled() {
    const area = pane.current;
    if (!area) return;
    const bottom = area.scrollHeight - area.clientHeight - area.scrollTop < 36;
    setAtBottom(bottom);
    setReaderStart(previous => bottom ? null : previous ?? start);
  }
  return <section className="execution-feed" aria-labelledby="execution-feed-heading">
    <header className="execution-row">
      <h3 id="execution-feed-heading">Agent 活动</h3>
      <label className="execution-feed-toggle"><input type="checkbox" checked={technical}
        onChange={event => { setTechnical(event.target.checked); setOlder(0); setAtBottom(true); setReaderStart(null); }} /> 技术事件</label>
    </header>
    {error && <p role="status">{error}</p>}
    <div className="execution-feed-scroll" ref={pane} onScroll={scrolled} aria-label="Agent 活动记录" tabIndex={0}>
      {start > 0 && <button type="button" onClick={() => {
        prepend.current = pane.current?.scrollHeight ?? null;
        setOlder(count => count + 70);
        setReaderStart(value => value === null ? null : Math.max(0, value - 70));
      }}>加载较早活动</button>}
      {rows.length ? <ol className="execution-list execution-events">
        {rows.slice(start).map(row => <ActivityEntry key={row.start?.seq ?? row.main.seq}
          event={row.main} paired={row.start} knownAgents={knownAgents} titleFor={id => titles.get(id) ?? id}
          openTasks={openTasks} />)}
      </ol> : <p>暂无执行活动。</p>}
    </div>
    {!atBottom && <button className="execution-feed-latest" type="button" onClick={() => {
      setReaderStart(null); setAtBottom(true);
    }}>回到最新活动</button>}
  </section>;
}

function ActivityEntry({ event, paired, knownAgents, titleFor, openTasks }: {
  event: RunEvent; paired?: RunEvent; knownAgents: Set<string>; titleFor: (id: string) => string; openTasks: () => void;
}) {
  const { type, timestamp, node_id: nodeId, agent_id: agentId, parent_agent_id: parentAgentId,
    activity_id: activityId, payload } = event;
  const usage = modelUsage(event);
  const optimizationDetail = optimizationEventDetail(event);
  const usageCost = modelUsageCost(event);
  const checks = assemblyChecks(event);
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
  if (gitPath) title = 'Git 补丁已验证 · ' + gitPath;
  if (type === 'tool.completed' && payload.status === 'SUCCEEDED') {
    const toolLabels: Record<string, string> = {
      read_content: '读取授权文件或产物', list_workspace: '检查工作区',
      write_candidate: '保存候选文件', write_and_submit: '写入并提交验证', submit: '提交产物验证',
      begin_artifact: '开始多文件工件', write_file: '写入包内文件', commit_artifact: '提交多文件工件',
      begin_stream: '开始流式文档', append_stream: '追加流式文档', finish_stream: '提交流式文档',
    };
    if (typeof payload.tool === 'string') title = toolLabels[payload.tool] ?? title;
  }
  if (type === 'verification.completed') {
    if (payload.status === 'FAILED') title = '验证发现问题';
    if (payload.status === 'SUCCEEDED') title = '独立验证通过';
  }
  if (payload.status === 'FAILED' && type === 'tool.completed') title = '工具调用失败';
  if (event.type === 'artifact.registered' && typeof payload.deliverable_id === 'string') title += ' · ' + payload.deliverable_id;
  return <li id={type === 'tool.started' || paired?.type === 'tool.started' ? toolAnchor : undefined}
    data-event-seq={event.seq} data-tone={payload.status === 'FAILED' || type.endsWith('.failed') ? 'bad' : undefined}>
    <small><time dateTime={timestamp}>{new Date(timestamp).toLocaleTimeString('zh-CN', { hour12: false })}</time></small>
    <div>
      <strong>{canceled ? '运行已取消' : title}</strong>
      {nodeLink && nodeId && <> · <a href={nodeLink} onClick={click => {
        click.preventDefault();
        openTasks();
        requestAnimationFrame(() => {
          const task = document.getElementById(nodeAnchor(nodeId));
          if (task instanceof HTMLDetailsElement) {
            task.open = true;
            task.scrollIntoView({ block: 'nearest' });
            task.querySelector('summary')?.focus({ preventScroll: true });
          }
        });
      }}>{titleFor(nodeId)}</a></>}
      {outcome && <> · {outcome}</>}
      {agentId && <> · {knownAgents.has(agentId)
        ? <a href={'#' + encodeURIComponent(agentAnchor(agentId))}>
          {parentAgentId ? '子 Agent' : '主 Agent'} <code>{agentId.slice(0, 8)}</code>
        </a>
        : <span>{parentAgentId ? '子 Agent' : 'Agent'} <code>{agentId.slice(0, 8)}</code></span>}</>}
      {toolOutput && toolAnchor && <> · <a href={'#' + encodeURIComponent(toolAnchor)}>查看工具调用</a></>}
      {typeof payload.code === 'string' && !canceled && <> · <ErrorCode code={payload.code} /></>}
      {typeof payload.exit_code === 'number' && <> · 退出码 {payload.exit_code}</>}
      {typeof payload.summary === 'string' && <div>{payload.summary}</div>}
      {optimizationDetail && <div>{optimizationDetail}</div>}
      {usage && <> · {usage.total} token（输入 {usage.input}，输出 {usage.output}）{usageCost !== null && <> · 估算 {formatUsd(usageCost)}</>}</>}
      {!!checks.length && <div>{checks.map((check, index) => <span key={check.caseId}>
        {index > 0 && ' · '}
        <small data-tone={check.status === 'PASS' ? 'ok' : 'bad'}>{check.caseId} {check.status}</small>
      </span>)}</div>}
      {(toolOutput || type === 'agent.message' || type === 'instruction.received')
        && typeof payload.text === 'string' && <div>{payload.text}</div>}
      {type === 'artifact.diff' && typeof payload.diff === 'string' && <details className="execution-diff">
        <summary>查看变更{gitPath ? <> · <code>{gitPath}</code></> :
          typeof payload.deliverable_id === 'string' && <> · <code>{payload.deliverable_id}</code></>}</summary>
        <pre><code>{payload.diff}</code></pre>
        {payload.truncated === true && <small>仅显示部分差异</small>}
      </details>}
      <details className="execution-event-detail"><summary>执行证据</summary>
        <pre>{JSON.stringify(paired ? [paired, event] : event, null, 2)}</pre>
      </details>
    </div>
  </li>;
}
