import { useEffect, useRef, useState } from 'react';
import { api } from '../apiClient';
import { cancelState, modelUsage, readRunEvent, terminalRunEvent, type RunEvent } from './runEvents';

export type RunSummary = {
  id: string; binding_id: string; plan_revision_id: string;
  status: string; created_at: string; updated_at: string; error_code: string | null;
};

export type RunSnapshot = RunSummary & {
  snapshot_seq: number;
  cancel_requested?: boolean;
  nodes: { node_id: string; title: string; status: string }[];
  artifacts: { id: string; node_id: string; deliverable_id: string; path: string; sha256: string; size_bytes: number }[];
};

const states: Record<string, string> = {
  PENDING: '等待', QUEUED: '已排队', READY: '就绪', RUNNING: '运行中', SUCCEEDED: '验证通过',
  FAILED: '失败', BLOCKED: '已阻塞', INTERRUPTED: '已中断',
};
const names: Record<string, string> = {
  'run.created': '创建运行', 'run.started': '开始运行', 'run.succeeded': '运行验证通过',
  'run.failed': '运行失败', 'run.interrupted': '运行中断', 'run.cancel_requested': '请求取消运行',
  'node.ready': '任务就绪', 'node.started': '开始任务', 'node.succeeded': '任务验证通过',
  'node.failed': '任务失败', 'node.blocked': '任务阻塞',
  'attempt.started': '开始尝试', 'attempt.completed': '尝试结束',
  'agent.started': '开始 Agent', 'agent.completed': 'Agent 完成', 'agent.failed': 'Agent 失败',
  'agent.repair.requested': '请求修复', 'agent.message': 'Agent 说明',
  'model.started': '调用模型', 'model.completed': '收到模型结果',
  'tool.started': '开始工具调用', 'tool.completed': '工具调用结束',
  'verification.completed': '独立校验结束', 'artifact.registered': '登记验证产物',
  'artifact.diff': '候选文件变更',
};

export function runStatus(status: string) { return states[status] ?? status; }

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
        {snapshot.error_code && cancellation !== 'canceled' && <> · <code>{snapshot.error_code}</code></>}
      </p>
      <dl className="execution-meta">
        <dt>运行 ID</dt><dd><code>{snapshot.id}</code></dd>
        <dt>冻结计划 ID</dt><dd><code>{snapshot.plan_revision_id}</code></dd>
      </dl>
      {!!snapshot.nodes.length && <><h3>任务</h3><ul className="execution-list">
        {snapshot.nodes.map(node => <li id={nodeAnchor(node.node_id)} key={node.node_id}>
          <strong>{node.title}</strong> · {runStatus(node.status)}
        </li>)}
      </ul></>}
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
      {events.map(event => <ActivityEntry key={event.seq} event={event} />)}
    </ol> : <p>暂无执行活动。</p>}
  </section>;
}

function nodeAnchor(nodeId: string) {
  return 'execution-node-' + nodeId;
}

function ActivityEntry({ event }: { event: RunEvent }) {
  const { type, timestamp, node_id: nodeId, payload } = event;
  const usage = modelUsage(event);
  const nodeLink = typeof nodeId === 'string' && nodeId ? '#' + encodeURIComponent(nodeAnchor(nodeId)) : null;
  const canceled = type === 'run.interrupted' && payload.code === 'EXECUTION_CANCELED';
  return <li>
    <small><time dateTime={timestamp}>{new Date(timestamp).toLocaleTimeString('zh-CN', { hour12: false })}</time></small>
    <div>
      <strong>{canceled ? '运行已取消' : names[type] ?? type}</strong>
      {nodeLink && <> · <a href={nodeLink}><code>{nodeId}</code></a></>}
      {typeof payload.model === 'string' && <> · <code>{payload.model}</code></>}
      {typeof payload.tool === 'string' && <> · <code>{payload.tool}</code></>}
      {typeof payload.code === 'string' && !canceled && <> · <code>{payload.code}</code></>}
      {usage && <> · {usage.total} token（输入 {usage.input}，输出 {usage.output}）</>}
      {type === 'agent.message' && typeof payload.text === 'string' && <div>{payload.text}</div>}
      {type === 'artifact.diff' && typeof payload.diff === 'string' && <details className="execution-diff">
        <summary>查看变更{typeof payload.deliverable_id === 'string' && <> · <code>{payload.deliverable_id}</code></>}</summary>
        <pre><code>{payload.diff}</code></pre>
        {payload.truncated === true && <small>仅显示部分差异</small>}
      </details>}
    </div>
  </li>;
}
