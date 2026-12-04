import { useEffect, useRef, useState } from 'react';
import { api } from '../apiClient';
import { ContextSidebar } from '../ContextSidebar';
import { InspectorPanel } from '../InspectorPanel';
import { paneCss, usePaneSize } from '../PaneResize';
import { useProject } from '../ProjectContext';
import { useWorkspaceState } from '../workspaceMemory';
import './observation.css';

const sections = [
  ['overview', '运行总览', '执行模块接入后，这里将显示实际 Run、绑定的规格与计划版本，以及需要处理的任务。'],
  ['workflow', '实时工作流', '等待已绑定冻结计划的实际 Run。'],
  ['agents', 'Agent 协作', '执行实例开始记录活动后，可以在这里查看任务归属与调用关系。'],
  ['events', '事件时间线', '此列表读取当前项目及规划事件。'],
  ['analysis', '运行分析', '当前尚未采集执行耗时、Token 和工具用量。'],
  ['replay', '历史回放', '等待带有连续执行事件序号的历史 Run。'],
  ['postmortem', '事后复盘', '完成实际执行并生成证据后，可以在这里查看复盘。'],
  ['history', 'Run 历史', '此项目暂时没有接入的执行运行记录。'],
] as const;

type View = typeof sections[number][0];
type Source = 'projects' | 'discussion' | 'specs' | 'planning';
type ProjectEvent = {
  event_id: string; project_id: string; source: string; event_type: string;
  timestamp: string; correlation_id: string; schema_version: string; payload: Record<string, unknown>;
};
type EventPage = { items: ProjectEvent[]; has_more: boolean; next_cursor: number };

const sourceLabels = { projects: '项目', discussion: '讨论', specs: '规格', planning: '规划' };
const eventLabels: Record<string, string> = {
  'project.created': '创建项目', 'projects.renamed': '重命名项目', 'projects.archived': '归档项目',
  'projects.restored': '恢复项目', 'discussion.created': '创建讨论', 'spec.signed': '签收规格',
  'spec.handed_off': '规格交接', 'planning.queued': '规划进入队列', 'planning.started': '开始规划',
  'planning.finished': '规划结束', 'planning.stale': '旧计划待重新确认',
  'planning.candidate_opened': '打开审核草稿', 'planning.tasks_changed': '更新规划任务',
  'planning.validated': '校验规划', 'planning.frozen': '冻结计划', 'planning.applied': '应用计划',
  'plan.registered': '登记计划版本',
  'planning.execution_prepared': '生成执行准备信息',
};

function label(event: ProjectEvent) { return eventLabels[event.event_type] ?? event.event_type; }

function sourceLabel(source: string) {
  return Object.hasOwn(sourceLabels, source) ? sourceLabels[source as Source] : source;
}

function timestamp(value: string) {
  return new Intl.DateTimeFormat('zh-CN', {
    year: 'numeric', month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit', second: '2-digit',
  }).format(new Date(value));
}

export function ObservationWorkspace() {
  const { projectId } = useProject();
  const [view, setView] = useWorkspaceState<View>('observation.view', () => 'overview');
  const [collapsed, setCollapsed] = useWorkspaceState('observation.context.collapsed', () => false);
  const size = usePaneSize('workflow.width.observation', 258, 210, 390, 'right');
  const [, title, description] = sections.find(([key]) => key === view) ?? sections[0];

  return <div className="observation-workspace-root deferred-workspace" data-collapsed={collapsed}
    style={paneCss('--context-width', size.width)}>
    <ContextSidebar label="运行观测导航" collapsed={collapsed} toggle={() => setCollapsed(!collapsed)}
      resize={size.handle('调整观测侧栏宽度')}>
      <nav className="observation-nav" aria-label="观测视图">{sections.map(([key, name]) =>
        <button key={key} type="button" aria-current={view === key ? 'page' : undefined} onClick={() => setView(key)}>
          <span aria-hidden="true" />{name}
        </button>)}</nav>
    </ContextSidebar>
    {view === 'events' ? <ProjectActivity key={projectId} projectId={projectId} /> :
      <main className="deferred-empty observation-empty">
        <h1>{title}</h1><p>{description}</p>
        {view === 'overview' && <button type="button" onClick={() => setView('events')}>查看项目事件</button>}
      </main>}
  </div>;
}

function ProjectActivity({ projectId }: { projectId: string }) {
  const [page, setPage] = useState<EventPage | null>(null);
  const [after, setAfter] = useState(0);
  const [refresh, setRefresh] = useState(0);
  const [source, setSource] = useState<Source | ''>('');
  const [query, setQuery] = useState('');
  const [selected, setSelected] = useState<ProjectEvent | null>(null);
  const [error, setError] = useState('');
  const [loading, setLoading] = useState(true);
  const trigger = useRef<HTMLButtonElement | null>(null);
  const inspectorSize = usePaneSize('workflow.width.observationInspector', 380, 270, 545, 'left');

  useEffect(() => {
    const controller = new AbortController();
    setError(''); setLoading(true);
    const path = '/projects/' + encodeURIComponent(projectId) + '/events?limit=50&after=' + after;
    void api<EventPage>(path, undefined, undefined, controller.signal).then(result => {
      if (controller.signal.aborted) return;
      setPage(result); setLoading(false);
    }).catch(cause => {
      if (controller.signal.aborted) return;
      setError(cause instanceof Error ? cause.message : '读取项目事件失败。');
      setLoading(false);
    });
    return () => controller.abort();
  }, [after, projectId, refresh]);

  const search = query.trim().toLowerCase();
  const visible = page?.items.filter(event => event.project_id === projectId &&
    Object.hasOwn(sourceLabels, event.source) && (!source || event.source === source) &&
    (!search || [label(event), event.event_type, event.event_id, event.correlation_id]
      .some(value => value.toLowerCase().includes(search)))) ?? [];
  function load(cursor: number) {
    setSelected(null);
    trigger.current = null;
    setAfter(cursor);
    setRefresh(value => value + 1);
  }
  return <div className="observation-activity" data-inspector-open={!!selected}
    style={paneCss('--observation-inspector-width', inspectorSize.width)}>
    <main className="observation-stream">
      <header><h1>事件时间线</h1><button type="button" disabled={loading} onClick={() => load(after)}>刷新事件</button></header>
      <p>项目活动记录。执行时间线将在接入 Run 后提供。</p>
      <div className="observation-filters"><label className="observation-filter">事件来源<select value={source} onChange={event => {
        const value = event.target.value;
        setSource(value && Object.hasOwn(sourceLabels, value) ? value as Source : '');
        setSelected(null);
      }}>
        <option value="">全部项目来源</option>
        {Object.entries(sourceLabels).map(([key, value]) => <option key={key} value={key}>{value}</option>)}
      </select></label>
      <input type="search" aria-label="搜索本批项目事件" placeholder="搜索事件或 ID" value={query}
        onChange={event => { setQuery(event.target.value); setSelected(null); }} />
      </div>
      {loading && <p role="status">正在读取项目事件…</p>}
      {error && <p role="alert">{error}</p>}
      {!loading && !error && (visible.length ? <ol className="observation-events">
        {visible.map(event => <li key={event.event_id}>
          <button type="button" aria-pressed={event.event_id === selected?.event_id}
            onClick={click => { trigger.current = click.currentTarget; setSelected(event); }}>
            <time dateTime={event.timestamp}>{timestamp(event.timestamp)}</time>
            <span className="observation-marker" data-source={event.source} aria-hidden="true" />
            <span className="observation-event-title"><strong>{label(event)}</strong><small>{sourceLabel(event.source)} · {event.event_type}</small></span>
          </button>
        </li>)}
      </ol> : <p>{source || search ? '本批没有匹配的项目事件。' : '本批暂无项目事件。'}</p>)}
      <footer>
        {after > 0 && <button type="button" disabled={loading} onClick={() => load(0)}>返回首批</button>}
        {page?.has_more && <button type="button" disabled={loading || !!error}
          onClick={() => load(page.next_cursor)}>加载下一批</button>}
        {(source || search) && <small>筛选仅作用于当前批次。</small>}
      </footer>
    </main>
    {selected && <InspectorPanel title="项目事件" resize={inspectorSize.handle('调整观测检查器宽度')}
      onClose={() => { setSelected(null); trigger.current?.focus(); }}>
      <h3>{label(selected)}</h3>
      <dl>
        <dt>发生时间</dt><dd>{timestamp(selected.timestamp)}</dd>
        <dt>来源</dt><dd>{sourceLabel(selected.source)}</dd>
        <dt>事件 ID</dt><dd><code>{selected.event_id}</code></dd>
        <dt>关联 ID</dt><dd><code>{selected.correlation_id}</code></dd>
      </dl>
      <details><summary>事件 JSON</summary><pre>{JSON.stringify(selected, null, 2)}</pre></details>
    </InspectorPanel>}
  </div>;
}
