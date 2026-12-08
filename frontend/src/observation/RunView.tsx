import { useEffect, useRef, useState, type ReactNode } from 'react';
import '@xyflow/react/dist/style.css';
import {
  Background, Controls, MarkerType, MiniMap, ReactFlow, ReactFlowProvider, type Edge, type Node,
} from '@xyflow/react';
import { InspectorPanel } from '../InspectorPanel';
import { ApiError } from '../apiClient';
import { paneCss, usePaneSize } from '../PaneResize';
import { useProject } from '../ProjectContext';
import { useTheme } from '../ThemeProvider';
import { readRunEvent } from '../execution/runEvents';
import {
  completion, formatDuration, formatTime, loadEvents, loadEvidence, loadReport, loadRuns, loadSnapshot,
  runBindingLabel, runLabel, runSourceLabel,
  statusLabel, statusTone, taskLayers, wallClock,
  type RunAttempt, type RunEvent, type RunEventPage, type RunEvidence, type RunPage, type RunReport,
  type RunSnapshot, type RunTask, type RunTool,
} from './runModel';

export type RunViewKey = 'overview' | 'workflow' | 'agents' | 'events' | 'analysis' | 'replay' | 'postmortem' | 'history';

type Selection = { kind: 'task' | 'attempt' | 'tool' | 'approval' | 'artifact' | 'event'; id: string };
type Props = {
  view: RunViewKey; title: string; openEvents: () => void; openView: (view: RunViewKey) => void;
};

const ATTENTION = new Set(['FAILED', 'BLOCKED', 'WAITING_APPROVAL']);
const PENDING_APPROVAL = new Set(['REQUESTED', 'PROPOSED', 'PENDING']);
const TERMINAL_RUN = new Set(['SUCCEEDED', 'FAILED', 'CANCELED']);
const SNAPSHOT_REFRESH_MS = 4000;
const TASK_STATUS_ORDER = ['PENDING', 'READY', 'RUNNING', 'WAITING_APPROVAL', 'SUCCEEDED', 'FAILED', 'BLOCKED', 'SKIPPED', 'CANCELED'];

function message(cause: unknown, fallback: string) {
  return cause instanceof Error ? cause.message : fallback;
}

function Section({ title, children, actions }: { title: string; children: ReactNode; actions?: ReactNode }) {
  return <section className="observation-run-section">
    <header className="observation-section-header"><h2>{title}</h2>{actions}</header>
    {children}
  </section>;
}

function Note({ children }: { children: ReactNode }) {
  return <p className="observation-note">{children}</p>;
}

function Status({ status }: { status?: string | null }) {
  return <span className={`observation-status tone-${statusTone(status)}`}>{statusLabel(status)}</span>;
}

function eventTitle(event: RunEvent) {
  return event.type;
}

export function RunView({ view, title, openEvents, openView }: Props) {
  const { projectId } = useProject();
  const { theme } = useTheme();
  const [page, setPage] = useState<RunPage | null>(null);
  const [listError, setListError] = useState('');
  const [listBusy, setListBusy] = useState(true);
  const [refresh, setRefresh] = useState(0);
  const [runId, setRunId] = useState<string | null>(null);
  const [snapshot, setSnapshot] = useState<RunSnapshot | null>(null);
  const [livePosition, setLivePosition] = useState<{ projectId: string; runId: string; seq: number } | null>(null);
  const [snapshotError, setSnapshotError] = useState('');
  const [snapshotBusy, setSnapshotBusy] = useState(false);
  const [events, setEvents] = useState<RunEventPage | null>(null);
  const [recentEvents, setRecentEvents] = useState<RunEventPage | null>(null);
  const [recentError, setRecentError] = useState('');
  const [eventsError, setEventsError] = useState('');
  const [eventsBusy, setEventsBusy] = useState(false);
  const [eventTypeFilter, setEventTypeFilter] = useState('');
  const [eventFrom, setEventFrom] = useState('');
  const [eventTo, setEventTo] = useState('');
  const [report, setReport] = useState<RunReport | null>(null);
  const [reportError, setReportError] = useState('');
  const [evidence, setEvidence] = useState<RunEvidence | null>(null);
  const [evidenceError, setEvidenceError] = useState('');
  const [replaySeq, setReplaySeq] = useState<number | null>(null);
  const [replayInput, setReplayInput] = useState('');
  const [selection, setSelection] = useState<Selection | null>(null);
  const [taskFilter, setTaskFilter] = useState('');
  const [actorFilter, setActorFilter] = useState('');
  const [severityFilter, setSeverityFilter] = useState('');
  const [eventQuery, setEventQuery] = useState('');
  const runAppendController = useRef<AbortController | null>(null);
  const eventAppendController = useRef<AbortController | null>(null);
  const inspectorSize = usePaneSize('workflow.width.observationInspector', 380, 270, 545, 'left');
  const atSeq = view === 'replay' ? replaySeq : null;
  const nativeRun = page?.project_id === projectId && page.items.some(item => item.run_id === runId && item.native);
  const nativeLive = nativeRun && view !== 'replay';

  // 切换项目：清空所有 Run 相关状态，避免旧请求晚到后显示上一个项目的运行。
  useEffect(() => {
    runAppendController.current?.abort(); eventAppendController.current?.abort();
    setPage(null); setRunId(null); setSnapshot(null); setEvents(null); setReport(null); setEvidence(null);
    setSelection(null); setReplaySeq(null); setListError(''); setSnapshotError(''); setEventsError('');
    setReportError(''); setEvidenceError('');
  }, [projectId]);

  useEffect(() => {
    const controller = new AbortController();
    setListBusy(true); setListError('');
    loadRuns(projectId, controller.signal).then(result => {
      if (controller.signal.aborted) return;
      setPage(result); setListBusy(false);
    }).catch(cause => {
      if (controller.signal.aborted) return;
      setListError(message(cause, '读取项目运行失败。')); setListBusy(false);
    });
    return () => { controller.abort(); runAppendController.current?.abort(); };
  }, [projectId, refresh]);

  useEffect(() => {
    if (!page) return;
    if (!page.items.length) { setRunId(null); return; }
    if (runId && page.items.some(item => item.run_id === runId)) return;
    setRunId(page.items[0].run_id); setSelection(null); setReplaySeq(null);
  }, [page, runId]);

  useEffect(() => {
    if (!runId) { setSnapshot(null); return; }
    if (nativeLive) return;
    const id = runId;
    const controller = new AbortController();
    let timer: ReturnType<typeof setTimeout>;
    setSnapshotBusy(true); setSnapshotError('');
    async function readSnapshot() {
      let keepPolling = false;
      try {
        const result = await loadSnapshot(projectId, id, atSeq, controller.signal);
        if (controller.signal.aborted) return;
        setSnapshot(result); setSnapshotError('');
        if (atSeq === null) setLivePosition({ projectId, runId: result.link.run_id, seq: result.run.snapshot_seq });
        keepPolling = atSeq === null && !TERMINAL_RUN.has(result.run.status);
      } catch (cause) {
        if (controller.signal.aborted) return;
        if (cause instanceof ApiError && cause.status === 409) setSnapshot(null);
        setSnapshotError(message(cause, '读取运行快照失败。'));
        keepPolling = atSeq === null && !(cause instanceof ApiError && cause.status === 409);
      } finally {
        if (!controller.signal.aborted) setSnapshotBusy(false);
      }
      if (keepPolling) timer = setTimeout(readSnapshot, SNAPSHOT_REFRESH_MS);
    }
    void readSnapshot();
    return () => { controller.abort(); clearTimeout(timer); };
  }, [projectId, runId, atSeq, refresh, nativeLive]);

  useEffect(() => {
    if (!runId) { setEvents(null); setEventsBusy(false); return; }
    if (view !== 'events' || nativeLive) { setEventsBusy(false); return; }
    const controller = new AbortController();
    setEvents(null); setEventsBusy(true); setEventsError('');
    loadEvents(projectId, runId, 0, controller.signal).then(result => {
      if (controller.signal.aborted) return;
      setEvents(result); setEventsBusy(false);
    }).catch(cause => {
      if (controller.signal.aborted) return;
      setEventsError(message(cause, '读取运行事件失败。')); setEventsBusy(false);
    });
    return () => { controller.abort(); eventAppendController.current?.abort(); };
  }, [projectId, runId, refresh, nativeLive, view]);

  useEffect(() => {
    if (!runId || !nativeLive) return;
    const controller = new AbortController();
    const selectedRun = runId;
    let pageCursor = 0;
    let sseCursor = 0;
    let busy = false;
    let needsSync = true;
    setSnapshotBusy(true); setSnapshotError('');
    setReportError(''); setEvidenceError('');
    setEvents(null);
    setEventsBusy(false);
    setEventsError('');

    async function sync() {
      if (busy || controller.signal.aborted || !needsSync) return;
      busy = true;
      needsSync = false;
      try {
        const value = await loadSnapshot(projectId, selectedRun, null, controller.signal);
        if (controller.signal.aborted) return;
        setSnapshot(value); setSnapshotBusy(false); setSnapshotError('');
        setLivePosition({ projectId, runId: selectedRun, seq: value.run.snapshot_seq });
        let more;
        do {
          const page = await loadEvents(projectId, selectedRun, pageCursor, controller.signal);
          if (controller.signal.aborted) return;
          const before = pageCursor;
          pageCursor = page.next_cursor;
          setEvents(previous => {
            const items = previous?.run_id === selectedRun ? previous.items.filter(event => event.seq <= before) : [];
            return { ...page, items: [...items, ...page.items] };
          });
          more = page.has_more;
        } while (more);
        if (view === 'analysis' || view === 'postmortem') {
          const [report, evidence] = await Promise.all([
            loadReport(projectId, selectedRun, controller.signal), loadEvidence(projectId, selectedRun, controller.signal),
          ]);
          if (!controller.signal.aborted) { setReport(report); setEvidence(evidence); }
        }
        setEventsError('');
      } catch (cause) {
        if (!controller.signal.aborted) {
          const error = message(cause, '读取实时运行失败。');
          setSnapshotBusy(false); setSnapshotError(error); setEventsError(error);
          needsSync = true;
        }
      } finally {
        busy = false;
      }
    }

    const base = '/api/v1/projects/' + encodeURIComponent(projectId) + '/execution-runs/' + encodeURIComponent(selectedRun);
    const source = new EventSource(base + '/events');
    source.onmessage = message => {
      const received = readRunEvent(message.data, projectId, selectedRun, sseCursor);
      if (received?.event) { sseCursor = received.event.seq; needsSync = true; }
      if (received?.gap) { sseCursor = 0; needsSync = true; }
    };
    // 定期增量读取也是断线补读路径，切换项目时一起终止。
    let ticks = 0;
    const timer = window.setInterval(() => {
      if (++ticks % 5 === 0) needsSync = true;
      void sync();
    }, 750);
    void sync();
    return () => { controller.abort(); source.close(); window.clearInterval(timer); };
  }, [projectId, runId, nativeLive, view, refresh]);

  useEffect(() => {
    if (!runId || nativeLive || (view !== 'postmortem' && view !== 'analysis')) return;
    const controller = new AbortController();
    setReportError('');
    loadReport(projectId, runId, controller.signal).then(result => {
      if (controller.signal.aborted) return;
      setReport(result);
    }).catch(cause => {
      if (controller.signal.aborted) return;
      setReportError(message(cause, '读取复盘报告失败。'));
    });
    setEvidenceError('');
    loadEvidence(projectId, runId, controller.signal).then(result => {
      if (controller.signal.aborted) return;
      setEvidence(result);
    }).catch(cause => {
      if (controller.signal.aborted) return;
      setEvidenceError(message(cause, '读取运行证据失败。'));
    });
    return () => controller.abort();
  }, [projectId, runId, view, refresh, nativeLive]);

  const activeSnapshot = snapshot && snapshot.link?.run_id === runId && snapshot.link?.project_id === projectId
    && snapshot.at_seq === atSeq ? snapshot : null;
  const activeReport = report && report.run_id === runId && report.link?.project_id === projectId ? report : null;
  const activeEvidence = evidence && evidence.run_id === runId && evidence.link.project_id === projectId ? evidence : null;
  const activeEvents = events && events.project_id === projectId && events.run_id === runId ? events : null;
  const selectedItem = page?.items.find(item => item.run_id === runId) ?? null;
  const tasks = activeSnapshot?.tasks ?? [];
  const attempts = activeSnapshot?.attempts ?? [];
  const tools = activeSnapshot?.tools ?? [];
  const approvals = activeSnapshot?.approvals ?? [];
  const artifacts = activeSnapshot?.artifacts ?? [];
  const counters = activeSnapshot?.counters ?? selectedItem?.counters ?? null;
  const liveSeq = livePosition?.projectId === projectId && livePosition.runId === runId ? livePosition.seq : 0;
  const latestSeq = Math.max(liveSeq, selectedItem?.snapshot_seq ?? 0, atSeq ?? 0);
  const position = atSeq ?? latestSeq;

  useEffect(() => {
    if (nativeLive || view !== 'overview' || !runId || !liveSeq) return;
    const controller = new AbortController();
    setRecentError('');
    void loadEvents(projectId, runId, Math.max(0, liveSeq - 5), controller.signal).then(result => {
      if (!controller.signal.aborted) setRecentEvents(result);
    }).catch(cause => {
      if (!controller.signal.aborted) setRecentError(message(cause, '读取最近活动失败。'));
    });
    return () => controller.abort();
  }, [view, projectId, runId, liveSeq, refresh, nativeLive]);

  const tailCursor = !nativeLive && view === 'events' && activeEvents && !activeEvents.has_more ? activeEvents.next_cursor : null;
  useEffect(() => {
    if (!runId || tailCursor === null || tailCursor >= liveSeq || eventAppendController.current) return;
    const controller = new AbortController();
    setEventsError('');
    void loadEvents(projectId, runId, tailCursor, controller.signal).then(result => {
      if (controller.signal.aborted || result.next_cursor <= tailCursor) return;
      setEvents(current => current?.run_id === result.run_id && current.project_id === result.project_id
        && current.next_cursor === tailCursor ? { ...result, items: [...current.items, ...result.items] } : current);
    }).catch(cause => {
      if (!controller.signal.aborted) setEventsError(message(cause, '读取最新运行事件失败。'));
    });
    return () => controller.abort();
  }, [projectId, runId, liveSeq, tailCursor, refresh]);

  function refreshAll() {
    runAppendController.current?.abort(); eventAppendController.current?.abort();
    setRefresh(value => value + 1);
  }

  function selectRun(next: string | null) {
    eventAppendController.current?.abort();
    setRunId(next); setSelection(null); setReplaySeq(null); setReplayInput('');
    setTaskFilter(''); setActorFilter(''); setSeverityFilter(''); setEventTypeFilter('');
    setEventFrom(''); setEventTo(''); setEventQuery('');
  }

  function selectTask(taskId: string) {
    setSelection({ kind: 'task', id: taskId });
  }

  async function loadMoreEvents() {
    if (nativeLive || !runId || !activeEvents?.has_more) return;
    setEventsBusy(true); setEventsError('');
    const controller = new AbortController();
    eventAppendController.current?.abort(); eventAppendController.current = controller;
    try {
      const next = await loadEvents(projectId, runId, activeEvents.next_cursor, controller.signal);
      if (controller.signal.aborted) return;
      setEvents(current => {
        if (!current || current.project_id !== projectId || current.run_id !== next.run_id) return current;
        const merged = new Map(current.items.map(event => [event.event_id, event]));
        next.items.forEach(event => merged.set(event.event_id, event));
        return { ...next, items: [...merged.values()].sort((left, right) => left.seq - right.seq) };
      });
    } catch (cause) {
      if (!controller.signal.aborted) setEventsError(message(cause, '读取更多运行事件失败。'));
    } finally {
      if (!controller.signal.aborted) setEventsBusy(false);
      if (eventAppendController.current === controller) eventAppendController.current = null;
    }
  }

  async function loadMoreRuns() {
    if (!page?.has_more || runAppendController.current) return;
    const controller = new AbortController();
    runAppendController.current = controller;
    setListBusy(true); setListError('');
    try {
      const next = await loadRuns(projectId, controller.signal, page.next_cursor);
      if (controller.signal.aborted) return;
      setPage(current => {
        if (!current || current.project_id !== projectId || controller.signal.aborted) return current;
        const merged = new Map(current.items.map(item => [item.run_id, item]));
        next.items.forEach(item => merged.set(item.run_id, item));
        return { ...next, project_id: current.project_id, items: [...merged.values()] };
      });
    } catch (cause) {
      if (!controller.signal.aborted) setListError(message(cause, '读取更多运行失败。'));
    } finally {
      if (!controller.signal.aborted) setListBusy(false);
      if (runAppendController.current === controller) runAppendController.current = null;
    }
  }

  function matches(event: RunEvent) {
    const search = eventQuery.trim().toLowerCase();
    if (taskFilter && event.task_id !== taskFilter) return false;
    if (actorFilter && (event.actor ? JSON.stringify([event.actor.kind, event.actor.id]) : '') !== actorFilter) return false;
    if (severityFilter && event.severity !== severityFilter) return false;
    if (eventTypeFilter && event.type !== eventTypeFilter) return false;
    const timestamp = new Date(event.occurred_at).getTime();
    if (eventFrom && timestamp < new Date(eventFrom).getTime()) return false;
    if (eventTo && timestamp > new Date(eventTo).getTime()) return false;
    if (!search) return true;
    return [event.type, event.event_id, event.task_id ?? '', event.correlation_id ?? '']
      .some(value => value.toLowerCase().includes(search));
  }

  function taskDuration(taskId: string): number | null {
    const durations = attempts.filter(attempt => attempt.task_id === taskId)
      .map(attempt => attempt.duration_ms)
      .filter((duration): duration is number => duration !== null && duration !== undefined
        && Number.isFinite(duration) && duration >= 0);
    return durations.length ? durations.reduce((total, duration) => total + duration, 0) : null;
  }

  // ---------------------------------------------------------------- 视图

  function renderEmpty() {
    return <div className="observation-run-empty">
      <h2>暂无执行 Run</h2>
      <p>冻结计划与执行运行建立引用后，这里显示实际任务、Agent 活动和证据。当前项目只有规划与规格记录。</p>
      <ul>
        <li>先在工作流里冻结计划版本；</li>
        <li>执行模块创建运行后，用 <code>POST /api/v1/projects/&lt;project&gt;/runs</code> 登记引用；</li>
        <li>观测服务返回快照后，总览、工作流、分析与复盘依次可用。</li>
      </ul>
      <div className="observation-run-links">
        <button type="button" onClick={openEvents}>查看项目事件</button>
        <button type="button" onClick={() => openView('history')}>查看 Run 历史</button>
      </div>
    </div>;
  }

  function renderOverview() {
    if (!activeSnapshot) return <RunPlaceholder />;
    const attention = tasks.filter(task => ATTENTION.has(task.status));
    const waiting = approvals.filter(approval => PENDING_APPROVAL.has(approval.status));
    const recentPage = nativeLive ? activeEvents : recentEvents;
    const recent = recentPage?.project_id === projectId && recentPage.run_id === runId
      ? recentPage.items.filter(event => event.seq <= activeSnapshot.run.snapshot_seq).slice(-5).reverse() : [];
    const activityError = nativeLive ? eventsError : recentError;
    const spec = activeSnapshot.link?.spec_revision;
    return <>
      <section className="observation-run-summary" aria-label="运行摘要">
        <header className="observation-section-header">
          <h2>运行总览</h2>
          <Status status={activeSnapshot.run.status} />
        </header>
        <dl>
          <div><dt>完成任务</dt><dd>{completion(counters)}</dd></div>
          <div><dt>运行耗时</dt><dd>{formatDuration(wallClock(activeSnapshot))}</dd></div>
          <div><dt>执行中</dt><dd>{counters?.running ?? 0}</dd></div>
          <div><dt>待审批</dt><dd>{counters?.waiting_approval ?? 0}</dd></div>
        </dl>
        <dl className="observation-run-binding">
          <div><dt>签收规格</dt><dd>{spec === null || spec === undefined ? '未关联' : `v${spec}`}</dd></div>
          <div><dt>计划版本</dt><dd><code>{activeSnapshot.link?.plan_revision_id ?? activeSnapshot.run.plan_revision_id ?? '—'}</code></dd></div>
          <div><dt>Profile</dt><dd>{activeSnapshot.run.profile_id ?? '未采集'}</dd></div>
          <div><dt>最新序号</dt><dd>{activeSnapshot.run.snapshot_seq}</dd></div>
        </dl>
        {activeSnapshot.run.error && <p role="alert">运行错误：{activeSnapshot.run.error.message ?? activeSnapshot.run.error.code}</p>}
      </section>
      <Section title="任务状态分布">
        <ul className="observation-distribution">{TASK_STATUS_ORDER.map(status => {
          const count = tasks.filter(task => task.status === status).length;
          return <li key={status}><Status status={status} /><strong>{count}</strong></li>;
        })}</ul>
      </Section>
      <Section title="需要关注" actions={<span className="observation-muted">{attention.length + waiting.length} 项</span>}>
        {!attention.length && !waiting.length && <Note>没有失败、阻塞或等待审批的任务。</Note>}
        {!!attention.length && <ul className="observation-issues">{attention.map(task => <li key={task.task_id}>
          <button type="button" onClick={() => selectTask(task.task_id)}>
            <Status status={task.status} /><span>{task.name || task.task_id}</span>
            <small>{task.error?.message ?? `${task.attempt_count} 次尝试`}</small>
          </button>
        </li>)}</ul>}
        {!!waiting.length && <ul className="observation-issues">{waiting.map(approval => <li key={approval.approval_id}>
          <button type="button" onClick={() => setSelection({ kind: 'approval', id: approval.approval_id })}>
            <Status status={approval.status} /><span>审批 · {approval.task_id}</span>
            <small>请求于 {formatTime(approval.requested_at)}</small>
          </button>
        </li>)}</ul>}
      </Section>
      <Section title="近期关键活动" actions={<button type="button" onClick={() => openView('events')}>查看运行事件</button>}>
        {activityError && <p role="alert">{activityError}</p>}
        {!recent.length && !activityError && <Note>{activeSnapshot.run.snapshot_seq ? '正在读取近期活动…' : '还没有记录运行事件。'}</Note>}
        {!!recent.length && <ol className="observation-mini-events">{recent.map(event => <li key={event.event_id}>
          <button type="button" onClick={() => setSelection({ kind: 'event', id: event.event_id })}>
            <time dateTime={event.occurred_at}>{formatTime(event.occurred_at)}</time>
            <span>{eventTitle(event)}</span>
            <small>#{event.seq} · {event.actor?.id ?? '未知来源'}</small>
          </button>
        </li>)}</ol>}
      </Section>
      <Section title="项目活动" actions={<button type="button" onClick={openEvents}>查看项目事件</button>}>
        <Note>规格、规划与运行登记按项目记录在项目事件流中；运行内事件保留在上面的运行事件视图。</Note>
      </Section>
    </>;
  }

  function renderWorkflow(readonlyTasks: RunTask[], label: string) {
    const depth = taskLayers(readonlyTasks);
    const columns = new Map<number, number>();
    const nodes: Node[] = readonlyTasks.map(task => {
      const layer = depth.get(task.task_id) ?? 0;
      const index = columns.get(layer) ?? 0;
      columns.set(layer, index + 1);
      const selected = selection?.kind === 'task' && selection.id === task.task_id;
      return {
        id: task.task_id,
        position: { x: layer * 236, y: index * 96 },
        data: { label: `${task.name || task.task_id}｜${statusLabel(task.status)}` },
        className: `run-node tone-${statusTone(task.status)}${selected ? ' is-selected' : ''}`,
        style: { width: 196 },
        draggable: false,
      };
    });
    const edges: Edge[] = readonlyTasks.flatMap(task => task.dependencies
      .filter(dependency => readonlyTasks.some(item => item.task_id === dependency))
      .map(dependency => ({
        id: `${dependency}->${task.task_id}`, source: dependency, target: task.task_id,
        animated: task.status === 'RUNNING',
        markerEnd: { type: MarkerType.ArrowClosed, width: 14, height: 14 },
      })));
    if (!readonlyTasks.length) return <Section title={label}><Note>此快照还没有任务记录。</Note></Section>;
    return <Section title={label}>
      <div className="observation-topology">
        <ReactFlowProvider>
          <ReactFlow nodes={nodes} edges={edges}
            colorMode={theme} fitView fitViewOptions={{ padding: 0.25, maxZoom: 1 }}
            minZoom={0.3} maxZoom={1.6} nodesDraggable={false} nodesConnectable={false} elementsSelectable={false}
            onNodeClick={(_, node) => selectTask(node.id)}>
            <Background gap={22} size={1} />
            <Controls showInteractive={false} />
            {nodes.length > 0 && <MiniMap pannable zoomable style={{ width: 120, height: 74 }} />}
          </ReactFlow>
        </ReactFlowProvider>
      </div>
      <Note>只读拓扑：节点状态、依赖与并行分层取自运行快照，不写回规划版本。</Note>
    </Section>;
  }

  function renderAgents() {
    if (!activeSnapshot) return <RunPlaceholder />;
    if (!tasks.length) return <Section title="Agent 工作状态"><Note>此快照还没有任务记录。</Note></Section>;
    return <Section title="Agent 工作状态">
      <div className="observation-agents">{tasks.map(task => {
        const taskAttempts = attempts.filter(attempt => attempt.task_id === task.task_id);
        const taskTools = tools.filter(tool => tool.task_id === task.task_id);
        return <article key={task.task_id} className="observation-agent" data-tone={statusTone(task.status)}>
          <header>
            <button type="button" onClick={() => selectTask(task.task_id)}>{task.name || task.task_id}</button>
            <Status status={task.status} />
          </header>
          <dl>
            <div><dt>执行实例</dt><dd>{task.attempt_count}</dd></div>
            <div><dt>执行耗时</dt><dd>{formatDuration(taskDuration(task.task_id))}</dd></div>
            <div><dt>工具</dt><dd>{taskTools.length}</dd></div>
          </dl>
          {task.error && <p role="alert">{task.error.message ?? task.error.code}</p>}
          {!!activeSnapshot.agents?.some(agent => agent.node_id === task.task_id) && <ul className="observation-list">
            {activeSnapshot.agents.filter(agent => agent.node_id === task.task_id && !agent.parent_agent_id).map(parent =>
              <li key={parent.id}>
                主 Agent <code>{parent.id.slice(0, 8)}</code> <Status status={parent.status} />
                <ul>{activeSnapshot.agents?.filter(agent => agent.parent_agent_id === parent.id).map(child =>
                  <li key={child.id}>
                    子 Agent · {child.profile} <Status status={child.status} />
                    {!!child.artifacts.length && <details><summary>子会话成果</summary>
                      {child.artifacts.map(item => <p key={item.id}>{item.deliverable_id} <code>{item.sha256}</code></p>)}
                    </details>}
                  </li>)}
                </ul>
              </li>)}
          </ul>}
          {!!taskAttempts.length && <ul className="observation-attempts">{taskAttempts.map(attempt => <li key={attempt.attempt_id}>
            <button type="button" onClick={() => setSelection({ kind: 'attempt', id: attempt.attempt_id })}>
              <span>第 {attempt.attempt_no} 次</span><Status status={attempt.status} />
              <small>{formatDuration(attempt.duration_ms ?? null)}</small>
            </button>
          </li>)}</ul>}
          {!!taskTools.length && <ul className="observation-tools">{taskTools.map(tool => <li key={tool.tool_call_id}>
            <button type="button" onClick={() => setSelection({ kind: 'tool', id: tool.tool_call_id })}>
              <span>{tool.tool_name}</span><Status status={tool.status} />
              <small>{formatDuration(tool.duration_ms ?? null)}</small>
            </button>
          </li>)}</ul>}
        </article>;
      })}</div>
    </Section>;
  }

  function renderEvents() {
    if (!activeSnapshot) return <RunPlaceholder />;
    const visible = (activeEvents?.items ?? []).filter(matches);
    const actors = new Map<string, string>();
    for (const event of activeEvents?.items ?? []) {
      if (event.actor) actors.set(JSON.stringify([event.actor.kind, event.actor.id]), `${event.actor.kind} · ${event.actor.id}`);
    }
    const severities = [...new Set((activeEvents?.items ?? []).map(event => event.severity).filter(Boolean))] as string[];
    const eventTypes = [...new Set((activeEvents?.items ?? []).map(event => event.type))];
    return <Section title="运行事件时间线" actions={<span className="observation-muted">#{position} · 共 {activeEvents?.items.length ?? 0} 条</span>}>
      <div className="observation-event-filters">
        <label>任务<select value={taskFilter} onChange={event => setTaskFilter(event.target.value)}>
          <option value="">全部任务</option>
          {tasks.map(task => <option key={task.task_id} value={task.task_id}>{task.name || task.task_id}</option>)}
        </select></label>
        <label>发起者<select value={actorFilter} onChange={event => setActorFilter(event.target.value)}>
          <option value="">全部来源</option>
          {[...actors].map(([id, name]) => <option key={id} value={id}>{name}</option>)}
        </select></label>
        <label>级别<select value={severityFilter} onChange={event => setSeverityFilter(event.target.value)}>
          <option value="">全部级别</option>
          {severities.map(severity => <option key={severity} value={severity}>{severity}</option>)}
        </select></label>
        <label>事件类型<select value={eventTypeFilter} onChange={event => setEventTypeFilter(event.target.value)}>
          <option value="">全部类型</option>
          {eventTypes.map(type => <option key={type} value={type}>{type}</option>)}
        </select></label>
        <label>开始时间<input type="datetime-local" value={eventFrom} onChange={event => setEventFrom(event.target.value)} /></label>
        <label>结束时间<input type="datetime-local" value={eventTo} onChange={event => setEventTo(event.target.value)} /></label>
        <input type="search" aria-label="搜索运行事件" placeholder="搜索类型、事件 ID 或关联 ID"
          value={eventQuery} onChange={event => setEventQuery(event.target.value)} />
      </div>
      {eventsBusy && !activeEvents && <p role="status">正在读取运行事件…</p>}
      {eventsError && <p role="alert">{eventsError}</p>}
      {activeEvents && !visible.length && <Note>{activeEvents.items.length ? '当前筛选没有匹配的事件。' : '这个运行还没有记录事件。'}</Note>}
      {!!visible.length && <ol className="observation-run-events">{visible.map(event => <li key={event.event_id}>
        <button type="button" aria-pressed={selection?.kind === 'event' && selection.id === event.event_id}
          onClick={() => setSelection({ kind: 'event', id: event.event_id })}>
          <span className="observation-event-seq">#{event.seq}</span>
          <time dateTime={event.occurred_at}>{formatTime(event.occurred_at)}</time>
          <strong>{event.type}</strong>
          <small>{event.actor?.kind}:{event.actor?.id}{event.task_id ? ` · ${event.task_id}` : ''}</small>
        </button>
      </li>)}</ol>}
      <footer className="observation-run-links">
        {activeEvents?.has_more && <small>筛选范围为已加载事件。</small>}
        {!nativeLive && activeEvents?.has_more && <button type="button" disabled={eventsBusy} onClick={() => void loadMoreEvents()}>加载更多事件</button>}
        <button type="button" onClick={openEvents}>查看项目事件</button>
      </footer>
    </Section>;
  }

  function renderAnalysis() {
    if (!activeSnapshot) return <RunPlaceholder />;
    const evidenceView = activeEvidence?.evidence;
    const maxDuration = Math.max(1, ...tasks.map(task => taskDuration(task.task_id) ?? 0));
    const toolStatuses = tools.reduce<Record<string, number>>((totals, tool) => {
      totals[tool.status] = (totals[tool.status] ?? 0) + 1; return totals;
    }, {});
    const retried = attempts.filter(attempt => attempt.attempt_no > 1).length;
    const metrics = activeReport?.metrics;
    return <>
      <Section title="状态分布">
        <ul className="observation-distribution">{TASK_STATUS_ORDER.map(status => <li key={status}>
          <Status status={status} /><strong>{tasks.filter(task => task.status === status).length}</strong>
        </li>)}</ul>
        <Note>分母为冻结计划任务数 {counters?.total ?? tasks.length}。</Note>
      </Section>
      <Section title="任务耗时分布">
        {!tasks.length && <Note>没有任务记录。</Note>}
        {!!tasks.length && <ul className="observation-bars">{tasks.map(task => {
          const value = taskDuration(task.task_id);
          return <li key={task.task_id}>
            <button type="button" onClick={() => selectTask(task.task_id)}>{task.name || task.task_id}</button>
            <span className="observation-bar" aria-hidden="true"><i style={{ width: `${Math.max(2, 100 * (value ?? 0) / maxDuration)}%` }} /></span>
            <small>{formatDuration(value)}</small>
          </li>;
        })}</ul>}
        <Note>任务耗时为该任务全部 Attempt 的时长之和；墙钟耗时见总览。</Note>
      </Section>
      <Section title="工具结果">
        {!tools.length && <Note>未采集工具调用。</Note>}
        {!!tools.length && <ul className="observation-distribution">{Object.entries(toolStatuses).map(([status, count]) =>
          <li key={status}><Status status={status} /><strong>{count}</strong></li>)}</ul>}
      </Section>
      <Section title="重试与人工等待">
        <dl className="observation-run-binding">
          <div><dt>重试实例</dt><dd>{counters?.retrying ?? 0} 个任务 · {retried} 次重试</dd></div>
          <div><dt>审批等待</dt><dd>{metrics ? formatDuration(metrics.approval_wait_ms) : '未采集'}</dd></div>
          <div><dt>队列等待</dt><dd>{metrics ? formatDuration(metrics.queue_wait_ms) : '未采集'}</dd></div>
        </dl>
      </Section>
      <Section title="Token 使用构成">
        {!metrics ? <Note>{reportError || '尚未读取到用量记录。'}</Note> : <dl className="observation-run-binding">
          <div><dt>输入 Token</dt><dd>{metrics.token_input === null ? '未采集' : metrics.token_input.toLocaleString('zh-CN')}</dd></div>
          <div><dt>输出 Token</dt><dd>{metrics.token_output === null ? '未采集' : metrics.token_output.toLocaleString('zh-CN')}</dd></div>
          <div><dt>估算成本</dt><dd>{metrics.estimated_cost === null ? '未采集' : metrics.estimated_cost}</dd></div>
        </dl>}
        {metrics?.usage_coverage && <Note>采集覆盖：{metrics.usage_coverage.usage_events} 条用量事件；输入 Token {metrics.usage_coverage.input_token_events} 条，输出 Token {metrics.usage_coverage.output_token_events} 条。</Note>}
        {metrics && !metrics.usage_coverage && <Note>Token 仅统计已记录用量的调用；缺失时保留空值，不做推算。</Note>}
      </Section>
      <Section title="瓶颈与账本核验">
        {evidenceError && <p role="alert">{evidenceError}</p>}
        {!evidenceView && !evidenceError && <p role="status">正在读取执行证据…</p>}
        {evidenceView && <dl className="observation-run-binding">
          <div><dt>事件重放</dt><dd>{evidenceView.summary.replay_matches_snapshot === null ? '未核验' : evidenceView.summary.replay_matches_snapshot ? '与快照一致' : '与快照不一致'}</dd></div>
          <div><dt>未知事件</dt><dd>{evidenceView.summary.unknown_event_types}</dd></div>
          <div><dt>产物校验失败</dt><dd>{evidenceView.summary.artifacts.validation_failures}</dd></div>
          <div><dt>最长排队等待</dt><dd>{evidenceView.bottlenecks.longest_wait ? `${evidenceView.bottlenecks.longest_wait.name} · ${formatDuration(evidenceView.bottlenecks.longest_wait.wait_ms)}` : '未采集'}</dd></div>
          <div><dt>最长执行尝试</dt><dd>{evidenceView.bottlenecks.longest_execution ? `${evidenceView.bottlenecks.longest_execution.task_id} · ${formatDuration(evidenceView.bottlenecks.longest_execution.duration_ms)}` : '未采集'}</dd></div>
          <div><dt>最多重试</dt><dd>{evidenceView.bottlenecks.most_retries ? `${evidenceView.bottlenecks.most_retries.name} · ${evidenceView.bottlenecks.most_retries.retries} 次` : '无重试记录'}</dd></div>
          <div><dt>最高 Token</dt><dd>{evidenceView.bottlenecks.highest_cost ? `${evidenceView.bottlenecks.highest_cost.name} · ${evidenceView.bottlenecks.highest_cost.tokens.toLocaleString('zh-CN')}` : '未采集'}</dd></div>
          <div><dt>最长审批等待</dt><dd>{evidenceView.bottlenecks.longest_approval ? `${evidenceView.bottlenecks.longest_approval.task_id} · ${formatDuration(evidenceView.bottlenecks.longest_approval.waited_ms)}` : '无已完成审批'}</dd></div>
        </dl>}
      </Section>
    </>;
  }

  function renderReplay() {
    if (!activeSnapshot) return <RunPlaceholder />;
    const previous = position > 1 ? position - 1 : null;
    const next = position < latestSeq ? position + 1 : null;
    return <>
      <Section title="历史位置" actions={<span className="observation-muted">{atSeq === null ? '最新状态' : `历史快照 #${atSeq}`}</span>}>
        <div className="observation-replay-controls">
          <button type="button" disabled={previous === null} onClick={() => setReplaySeq(previous)}>上一个事件</button>
          <button type="button" disabled={next === null} onClick={() => setReplaySeq(next)}>下一个事件</button>
          <button type="button" disabled={atSeq === null} onClick={() => { setReplaySeq(null); setReplayInput(''); }}>回到最新</button>
          <form onSubmit={event => {
            event.preventDefault();
            const value = Number(replayInput);
            if (Number.isInteger(value) && value >= 1 && value <= latestSeq) setReplaySeq(value);
          }}>
            <input aria-label="跳转到事件序号" type="number" min="1" max={latestSeq} placeholder={`1-${latestSeq}`}
              value={replayInput} onChange={event => setReplayInput(event.target.value)} />
            <button type="submit" disabled={!replayInput}>跳转</button>
          </form>
        </div>
        <Note>当前显示序号 {position} 为止的状态；后续事件不会进入历史快照，跳转只读取数据。</Note>
        {snapshotBusy && <p role="status">正在读取历史快照…</p>}
      </Section>
      {renderWorkflow(tasks, '历史快照工作流')}
    </>;
  }

  function renderPostmortem() {
    if (!activeSnapshot) return <RunPlaceholder />;
    if (reportError) return <Section title="事后复盘"><p role="alert">{reportError}</p></Section>;
    if (!activeReport) return <Section title="事后复盘"><p role="status">正在读取复盘报告…</p></Section>;
    const fact = activeReport.actual;
    const evidenceView = activeEvidence?.evidence;
    return <>
      <Section title="执行事实" actions={<Status status={fact.status} />}>
        <dl className="observation-run-binding">
          <div><dt>开始</dt><dd>{formatTime(fact.started_at)}</dd></div>
          <div><dt>结束</dt><dd>{formatTime(fact.ended_at)}</dd></div>
          <div><dt>耗时</dt><dd>{formatDuration(fact.duration_ms)}</dd></div>
          <div><dt>任务数</dt><dd>{fact.task_count}</dd></div>
          <div><dt>完成 / 失败</dt><dd>{fact.completed} / {fact.failed}</dd></div>
          <div><dt>重试</dt><dd>{fact.retried}</dd></div>
          <div><dt>人工介入</dt><dd>{fact.human_interventions}</dd></div>
          <div><dt>执行模式</dt><dd>{activeReport.mode ?? '未采集'}</dd></div>
        </dl>
        <Note>报告生成于 {formatTime(activeReport.generated_at)}，事件范围 #{activeReport.event_range.first_seq}–#{activeReport.event_range.last_seq}。</Note>
      </Section>
      <Section title="计划差异与阻断">
        {!activeReport.blocks.length && <Note>没有失败或阻塞记录。</Note>}
        {!!activeReport.blocks.length && <ul className="observation-findings">{activeReport.blocks.map((block, index) =>
          <li key={`${block.code}-${block.task_id ?? 'run'}-${index}`}>
            <header><strong>{block.code}</strong><small>{block.scope === 'run' ? '运行级' : block.task_id} · {block.count} 次</small></header>
            <p>{block.message}</p>
            <p className="observation-muted">证据事件 {block.evidence_event_ids.slice(0, 4).map(id => <code key={id}>{id.slice(0, 8)}</code>)}</p>
          </li>)}</ul>}
      </Section>
      <Section title="失败树与账本核验">
        {evidenceError && <p role="alert">{evidenceError}</p>}
        {!evidenceView && !evidenceError && <p role="status">正在读取执行证据…</p>}
        {evidenceView && !evidenceView.failure_tree.length && <Note>账本中没有失败或阻塞节点。</Note>}
        {!!evidenceView?.failure_tree.length && <ul className="observation-findings">{evidenceView.failure_tree.map(node =>
          <li key={node.task_id}>
            <header><strong>{node.name || node.task_id}</strong><Status status={node.status} /></header>
            <p>{node.code ?? node.category} · {node.message ?? node.disposition}</p>
            <p className="observation-muted">Attempt {node.root_cause_attempt_id ?? '—'} · 根因事件 {node.root_cause_event_id ?? '—'}</p>
          </li>)}</ul>}
        {evidenceView && <Note>事件 {evidenceView.summary.events} 条；重放核验：{evidenceView.summary.replay_matches_snapshot === null ? '未核验' : evidenceView.summary.replay_matches_snapshot ? '一致' : '不一致'}。</Note>}
      </Section>
      <Section title="人工决策">
        {!activeReport.decisions.length && <Note>没有审批记录。</Note>}
        {!!activeReport.decisions.length && <ul className="observation-findings">{activeReport.decisions.map(decision =>
          <li key={decision.approval_id}>
            <header><strong>{decision.task_id}</strong><Status status={decision.status} /></header>
            <p>{decision.reason ?? '未记录原因'}</p>
            <p className="observation-muted">等待 {formatDuration(decision.waited_ms)} · {decision.resolved_by ?? '未记录处理人'}</p>
          </li>)}</ul>}
      </Section>
      <Section title="改进建议">
        {!activeReport.findings.length && <Note>报告没有给出可区分事实的结论；建议需人工补充并单独标识。</Note>}
        {!!activeReport.findings.length && <ul className="observation-findings">{activeReport.findings.map((finding, index) =>
          <li key={finding.id ?? index}>
            <header><strong>{finding.title ?? finding.kind ?? '发现'}</strong>{finding.id && <small>{finding.id}</small>}</header>
            <p>{finding.detail ?? ''}</p>
          </li>)}</ul>}
      </Section>
      <Section title="产物与证据">
        {!activeReport.artifact_lineage.length && <Note>没有登记产物。</Note>}
        {!!activeReport.artifact_lineage.length && <ul className="observation-findings">{activeReport.artifact_lineage.map(item =>
          <li key={item.artifact_id}>
            <header><button type="button" onClick={() => setSelection({ kind: 'artifact', id: item.artifact_id })}>
              <code>{item.artifact_id}</code></button><small>{item.producer_task_id}</small></header>
            <p className="observation-muted"><code>{item.content_hash.slice(0, 16)}</code></p>
          </li>)}</ul>}
      </Section>
    </>;
  }

  function renderHistory() {
    const items = page?.items ?? [];
    return <Section title="项目运行记录" actions={<>
      <button type="button" disabled={listBusy} onClick={refreshAll}>刷新列表</button>
      {page?.has_more && <button type="button" disabled={listBusy} onClick={() => void loadMoreRuns()}>加载更多运行</button>}
    </>}>
      {!items.length && <Note>当前项目还没有登记任何运行。冻结计划后由执行模块登记引用。</Note>}
      {!!items.length && <table className="observation-runs">
        <thead><tr><th>运行</th><th>来源</th><th>状态</th><th>签收规格</th><th>计划版本</th><th>开始</th><th>结束</th><th>进度</th></tr></thead>
        <tbody>{items.map(item => <tr key={item.run_id} data-current={item.run_id === runId}>
          <td><button type="button" onClick={() => selectRun(item.run_id)}><code>{item.run_id}</code></button></td>
          <td>{runSourceLabel(item)}</td>
          <td>{item.observed ? <Status status={item.status} /> : <span className="observation-muted">{runBindingLabel(item)}</span>}</td>
          <td>{item.spec_revision === null ? '—' : `v${item.spec_revision}`}</td>
          <td><code>{(item.plan_revision_id ?? '').slice(0, 8)}</code></td>
          <td>{formatTime(item.started_at)}</td>
          <td>{formatTime(item.ended_at)}</td>
          <td>{item.progress === null ? '—' : `${item.progress}%`}</td>
        </tr>)}</tbody>
      </table>}
    </Section>;
  }

  function renderInspector() {
    if (!selection) return null;
    const close = () => setSelection(null);
    if (selection.kind === 'event') {
      const recent = recentEvents?.project_id === projectId && recentEvents.run_id === runId ? recentEvents.items : [];
      const event = activeEvents?.items.find(item => item.event_id === selection.id)
        ?? recent.find(item => item.event_id === selection.id);
      if (!event || (atSeq !== null && event.seq > atSeq)) return null;
      return <InspectorPanel title="运行事件" onClose={close} resize={inspectorSize.handle('调整观测检查器宽度')}>
        <h3>{event.type}</h3>
        <dl>
          <dt>序号</dt><dd>#{event.seq}</dd>
          <dt>发生时间</dt><dd>{formatTime(event.occurred_at)}</dd>
          <dt>来源</dt><dd>{event.actor?.kind}:{event.actor?.id}</dd>
          <dt>级别</dt><dd>{event.severity ?? '—'}</dd>
          <dt>关联 ID</dt><dd><code>{event.correlation_id ?? '—'}</code></dd>
          <dt>任务</dt><dd>{event.task_id ?? '—'}</dd>
          <dt>事件 ID</dt><dd><code>{event.event_id}</code></dd>
        </dl>
        <details><summary>事件 JSON</summary><pre>{JSON.stringify(event, null, 2)}</pre></details>
      </InspectorPanel>;
    }
    if (selection.kind === 'task') {
      const task = tasks.find(item => item.task_id === selection.id);
      if (!task) return <InspectorPanel title="任务" onClose={close}><Note>任务不在当前快照中。</Note></InspectorPanel>;
      const taskAttempts = attempts.filter(attempt => attempt.task_id === task.task_id);
      const taskArtifacts = artifacts.filter(artifact => artifact.producer_task_id === task.task_id);
      return <InspectorPanel title="运行任务" onClose={close} resize={inspectorSize.handle('调整观测检查器宽度')}>
        <h3>{task.name || task.task_id}</h3>
        <dl>
          <dt>状态</dt><dd><Status status={task.status} /></dd>
          <dt>阶段</dt><dd>{task.stage_id || '—'}</dd>
          <dt>依赖</dt><dd>{task.dependencies.length ? task.dependencies.join('、') : '无'}</dd>
          <dt>执行实例</dt><dd>{task.attempt_count}</dd>
          <dt>耗时</dt><dd>{formatDuration(taskDuration(task.task_id))}</dd>
          <dt>产物</dt><dd>{taskArtifacts.length ? '见下方' : '无'}</dd>
        </dl>
        {task.error && <p role="alert">{task.error.code} · {task.error.message}</p>}
        {!!taskArtifacts.length && <ul className="observation-attempts">{taskArtifacts.map(artifact => <li key={artifact.artifact_id}>
          <button type="button" onClick={() => setSelection({ kind: 'artifact', id: artifact.artifact_id })}>
            <span>{artifact.deliverable_id || artifact.artifact_id}</span><Status status={artifact.validation_status} />
          </button>
        </li>)}</ul>}
        {!!taskAttempts.length && <ul className="observation-attempts">{taskAttempts.map(attempt => <li key={attempt.attempt_id}>
          <button type="button" onClick={() => setSelection({ kind: 'attempt', id: attempt.attempt_id })}>
            <span>第 {attempt.attempt_no} 次</span><Status status={attempt.status} />
          </button>
        </li>)}</ul>}
      </InspectorPanel>;
    }
    if (selection.kind === 'attempt') {
      const attempt: RunAttempt | undefined = attempts.find(item => item.attempt_id === selection.id);
      if (!attempt) return <InspectorPanel title="执行实例" onClose={close}><Note>实例不在当前快照中。</Note></InspectorPanel>;
      return <InspectorPanel title="执行实例" onClose={close} resize={inspectorSize.handle('调整观测检查器宽度')}>
        <dl>
          <dt>任务</dt><dd>{attempt.task_id}</dd>
          <dt>第几次</dt><dd>{attempt.attempt_no}</dd>
          <dt>状态</dt><dd><Status status={attempt.status} /></dd>
          <dt>开始</dt><dd>{formatTime(attempt.started_at)}</dd>
          <dt>结束</dt><dd>{formatTime(attempt.ended_at)}</dd>
          <dt>耗时</dt><dd>{formatDuration(attempt.duration_ms ?? null)}</dd>
          <dt>实例 ID</dt><dd><code>{attempt.attempt_id}</code></dd>
        </dl>
        {attempt.error && <p role="alert">{attempt.error.code} · {attempt.error.message}</p>}
        <details><summary>实例 JSON</summary><pre>{JSON.stringify(attempt, null, 2)}</pre></details>
      </InspectorPanel>;
    }
    if (selection.kind === 'tool') {
      const tool: RunTool | undefined = tools.find(item => item.tool_call_id === selection.id);
      if (!tool) return <InspectorPanel title="工具调用" onClose={close}><Note>调用不在当前快照中。</Note></InspectorPanel>;
      return <InspectorPanel title="工具调用" onClose={close} resize={inspectorSize.handle('调整观测检查器宽度')}>
        <dl>
          <dt>工具</dt><dd>{tool.tool_name}</dd>
          <dt>任务</dt><dd>{tool.task_id}</dd>
          <dt>状态</dt><dd><Status status={tool.status} /></dd>
          <dt>开始</dt><dd>{formatTime(tool.started_at)}</dd>
          <dt>耗时</dt><dd>{formatDuration(tool.duration_ms ?? null)}</dd>
          <dt>调用 ID</dt><dd><code>{tool.tool_call_id}</code></dd>
        </dl>
        {tool.error && <p role="alert">{tool.error.code} · {tool.error.message}</p>}
      </InspectorPanel>;
    }
    if (selection.kind === 'approval') {
      const approval = approvals.find(item => item.approval_id === selection.id);
      if (!approval) return <InspectorPanel title="审批" onClose={close}><Note>审批不在当前快照中。</Note></InspectorPanel>;
      return <InspectorPanel title="审批" onClose={close} resize={inspectorSize.handle('调整观测检查器宽度')}>
        <dl>
          <dt>任务</dt><dd>{approval.task_id}</dd>
          <dt>状态</dt><dd><Status status={approval.status} /></dd>
          <dt>请求时间</dt><dd>{formatTime(approval.requested_at)}</dd>
          <dt>处理时间</dt><dd>{formatTime(approval.resolved_at)}</dd>
          <dt>处理人</dt><dd>{approval.resolved_by ?? '—'}</dd>
          <dt>原因</dt><dd>{approval.reason ?? '—'}</dd>
        </dl>
        <Note>审批动作由执行模块校验，观测工作区只读。</Note>
      </InspectorPanel>;
    }
    const artifact = artifacts.find(item => item.artifact_id === selection.id);
    if (!artifact) return <InspectorPanel title="产物" onClose={close}><Note>产物不在当前快照中。</Note></InspectorPanel>;
    return <InspectorPanel title="产物" onClose={close} resize={inspectorSize.handle('调整观测检查器宽度')}>
      <dl>
        <dt>产物</dt><dd><code>{artifact.artifact_id}</code></dd>
        <dt>任务</dt><dd>{artifact.producer_task_id}</dd>
        <dt>交付项</dt><dd>{artifact.deliverable_id}</dd>
        <dt>Schema</dt><dd>{artifact.schema_id}</dd>
        <dt>校验</dt><dd><Status status={artifact.validation_status} /></dd>
        <dt>摘要</dt><dd><code>{artifact.content_hash}</code></dd>
      </dl>
      {activeSnapshot?.native && <a href={artifact.uri}>下载此版本的产物</a>}
    </InspectorPanel>;
  }

  function RunPlaceholder() {
    if (snapshotError) return <div className="observation-run-empty">
      <h2>读取运行快照失败</h2><p role="alert">{snapshotError}</p>
      <button type="button" onClick={refreshAll}>重试</button>
    </div>;
    return <p role="status">{snapshotBusy ? '正在读取运行快照…' : '等待运行快照…'}</p>;
  }

  const content = view === 'overview' ? renderOverview()
    : view === 'workflow' ? renderWorkflow(tasks, '冻结计划工作流')
    : view === 'agents' ? renderAgents()
    : view === 'events' ? renderEvents()
    : view === 'analysis' ? renderAnalysis()
    : view === 'replay' ? renderReplay()
    : view === 'postmortem' ? renderPostmortem()
    : renderHistory();

  return <main className="observation-run">
    <header className="observation-view-header">
      <div className="observation-run-heading">
        <h1>{title}</h1>
        {selectedItem && <span>{runSourceLabel(selectedItem)} · {activeSnapshot ? statusLabel(activeSnapshot.run.status)
          : selectedItem.observed ? statusLabel(selectedItem.status) : runBindingLabel(selectedItem)}
          {' · '}序号 {activeSnapshot?.run.snapshot_seq ?? (atSeq === null ? selectedItem.snapshot_seq : null) ?? '—'}</span>}
      </div>
      <div className="observation-run-actions">
        {!!page?.items.length && <label className="observation-run-picker">运行
          <select value={runId ?? ''} onChange={event => selectRun(event.target.value || null)}>
            {page.items.map(item => <option key={item.run_id} value={item.run_id}>{runLabel(item)}</option>)}
          </select>
        </label>}
        <button type="button" disabled={listBusy} onClick={refreshAll}>刷新</button>
      </div>
    </header>
    {page?.observatory === 'unavailable' && <p className="observation-banner" role="status">
      观测服务不可用，已登记的运行仍会列出，但状态与快照无法读取。
    </p>}
    {listError && <p className="observation-banner" role="alert">{listError}</p>}
    {activeSnapshot && snapshotError && <p className="observation-banner" role="status">当前显示上次读取的快照。{snapshotError}</p>}
    <div className="observation-run-layout" data-inspector-open={!!selection}
      style={paneCss('--observation-inspector-width', inspectorSize.width)}>
      <div className="observation-run-body">
        {!page && listBusy && <p role="status">正在读取项目运行…</p>}
        {page && (page.items.length || view === 'history' ? content : renderEmpty())}
      </div>
      {renderInspector()}
    </div>
  </main>;
}
