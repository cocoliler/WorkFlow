import { useEffect, useRef, useState, type FormEvent } from 'react';
import { api } from './apiClient';
import { ProjectProvider, type Project } from './ProjectContext';
import { ThemeProvider, useTheme } from './ThemeProvider';
import { projectPath, WorkspaceHeader, workspaceLabels, type WorkspaceStage } from './WorkspaceHeader';
import { ContextSidebarProvider } from './ContextSidebar';
import { GlobalNavigation } from './GlobalNavigation';
import { GlobalSettings } from './GlobalSettings';
import { WorkspaceOutlet } from './WorkspaceOutlet';
import { hasUnsavedPlan, useWorkspaceMemory } from './workspaceMemory';
import { finishRequestIntent, pendingRequestKey } from './requestIntent';
import './appShell.css';

type Navigate = (path: string) => void;

function browserPath() {
  return location.pathname + location.search;
}

function readPreference(key: string) {
  try { return localStorage.getItem(key); } catch { return null; }
}
function remember(key: string, value: string) {
  try { localStorage.setItem(key, value); } catch { /* Preferences remain optional. */ }
}
function readRecent(): string[] {
  try {
    const value: unknown = JSON.parse(readPreference('workflow.recent') ?? '[]');
    return Array.isArray(value) ? value.filter((id): id is string => typeof id === 'string') : [];
  } catch { return []; }
}
function recordedPath(project: Project) {
  const previous = readPreference('workflow.workspace.' + project.id) as WorkspaceStage | null;
  return projectPath(project.id, previous && Object.hasOwn(workspaceLabels, previous) ? previous : project.stage);
}
function installDiscardGuard(active: boolean) {
  if (!active) return;
  const beforeUnload = (event: BeforeUnloadEvent) => event.preventDefault();
  window.addEventListener('beforeunload', beforeUnload);
  return () => window.removeEventListener('beforeunload', beforeUnload);
}

export function AppShell({ openDemo }: { openDemo: () => void }) {
  return <ThemeProvider><Application openDemo={openDemo} /></ThemeProvider>;
}

function Application({ openDemo }: { openDemo: () => void }) {
  const { theme } = useTheme();
  const memory = useWorkspaceMemory();
  const [locationPath, setLocationPath] = useState(browserPath);
  const path = locationPath.split('?')[0];
  const [expanded, setExpanded] = useState(() => readPreference('workflow.nav.expanded') === 'true');
  const [intent, chooseProject] = useState<WorkspaceStage | null>(null);
  function toggle() {
    const next = !expanded;
    setExpanded(next); remember('workflow.nav.expanded', String(next));
  }
  useEffect(() => {
    const onPop = () => setLocationPath(browserPath());
    function beforeUnload(event: BeforeUnloadEvent) {
      if (hasUnsavedPlan(memory)) event.preventDefault();
    }
    window.addEventListener('popstate', onPop);
    window.addEventListener('beforeunload', beforeUnload);
    return () => {
      window.removeEventListener('popstate', onPop);
      window.removeEventListener('beforeunload', beforeUnload);
    };
  }, [memory]);
  function navigate(next: string) {
    if (next !== browserPath()) history.pushState(null, '', next);
    if (next === '/') chooseProject(null);
    setLocationPath(browserPath());
  }
  const match = path.match(/^\/projects\/([0-9a-f-]{36})(?:\/([a-z]+))?\/?$/i);
  const candidate = match?.[2] ?? 'overview';
  const stage = Object.hasOwn(workspaceLabels, candidate) ? candidate as WorkspaceStage : null;
  return <div className="workflow-app" data-workbench-theme={theme} data-nav-expanded={expanded}>
    <GlobalNavigation projectId={match?.[1]} active={match && stage ? stage : path === '/settings' ? 'settings' : 'home'}
      expanded={expanded} toggle={toggle} navigate={navigate} chooseProject={next => { navigate('/'); chooseProject(next); }} />
    <div className="workflow-outlet">
      {match && stage ? <ProjectShell key={match[1]} projectId={match[1]} stage={stage} navigate={navigate} openDemo={openDemo} />
        : path === '/settings' ? <GlobalSettings expanded={expanded} toggle={toggle} />
        : path === '/projects/new' ? <CreateProject navigate={navigate} />
        : path === '/' ? <ProjectHome navigate={navigate} intent={intent} />
        : <main className="workflow-home"><h1>找不到页面</h1><button onClick={() => navigate('/')}>返回项目首页</button></main>}
    </div>
  </div>;
}

function ProjectHome({ navigate, intent }: { navigate: Navigate; intent: WorkspaceStage | null }) {
  const [projects, setProjects] = useState<Project[]>([]);
  const [view, setView] = useState<'recent' | 'all' | 'archived'>(readRecent().length ? 'recent' : 'all');
  const [query, setQuery] = useState('');
  const [error, setError] = useState('');
  const [loading, setLoading] = useState(true);
  const [more, setMore] = useState(false);
  const [offset, setOffset] = useState(0);
  const [rename, setRename] = useState<{ id: string; name: string } | null>(null);
  const [busy, setBusy] = useState(false);
  const [revision, reload] = useState(0);
  useEffect(() => {
    const controller = new AbortController();
    setLoading(true); setError('');
    const search = new URLSearchParams({ limit: '50', search: query.trim(), archived: String(view === 'archived'), offset: String(offset) });
    void api<Project[]>('/projects?' + search, undefined, undefined, controller.signal).then(async rows => {
      const recent = view === 'recent' && !query
        ? await Promise.all(readRecent().slice(0, 12).map(id => api<Project>('/projects/' + encodeURIComponent(id), undefined, undefined, controller.signal)
          .catch(() => null))) : [];
      if (!controller.signal.aborted) {
        setProjects(view === 'recent' && !query ? recent.filter((row): row is Project => !!row && !row.archived_at) : rows);
        setMore(rows.length === 50 && (view !== 'recent' || !!query)); setLoading(false);
      }
    }).catch(cause => { if (!controller.signal.aborted) { setError(cause.message); setLoading(false); } });
    return () => controller.abort();
  }, [view, query, revision, offset]);
  async function update(id: string, body: object) {
    if (busy) return;
    setBusy(true); setError('');
    try { await api('/projects/' + id, body, undefined, undefined, 'PATCH'); setRename(null); reload(value => value + 1); }
    catch (cause) { setError(cause instanceof Error ? cause.message : '项目更新失败'); }
    finally { setBusy(false); }
  }
  return <main className="workflow-home">
    <header><div><h1>WorkFlow</h1><p>从需求讨论继续到任务规划。</p></div>
      <div className="home-actions">
        <button className="primary" onClick={() => navigate('/projects/new')}>新建项目</button></div></header>
    {intent && <p role="status">请先选择或创建项目，再进入{workspaceLabels[intent]}。</p>}
    <div className="home-tools">
      <nav aria-label="筛选项目">{([['recent', '最近项目'], ['all', '全部项目'], ['archived', '已归档']] as const).map(([key, label]) =>
        <button key={key} aria-pressed={key === view} onClick={() => { setOffset(0); setView(key); }}>{label}</button>)}</nav>
      <label>搜索项目<input type="search" maxLength={120} value={query}
        onChange={event => { setOffset(0); setQuery(event.target.value); }} /></label>
    </div>
    {error && <p role="alert">{error}</p>}
    {loading ? <p role="status">读取项目…</p> : !projects.length && <p>此处暂无项目。</p>}
    {!loading && <ul className="project-list">{projects.map(project =>
      <li key={project.id}>
        {rename?.id === project.id ? <form onSubmit={event => { event.preventDefault(); void update(project.id, { name: rename.name }); }}>
          <label>项目名称<input required maxLength={120} value={rename.name} onChange={event => setRename({ id: project.id, name: event.target.value })} /></label>
          <button disabled={busy || !rename.name.trim()}>保存</button><button type="button" onClick={() => setRename(null)}>取消</button>
        </form> : <button className="project-title" title={project.name}
          onClick={() => navigate(intent ? projectPath(project.id, intent) : recordedPath(project))}><strong>{project.name}</strong>
          {project.description && <span>{project.description}</span>}</button>}
        <p className="home-meta">{workspaceLabels[project.stage]} · <time dateTime={project.updated_at}>{new Date(project.updated_at).toLocaleString('zh-CN')}</time></p>
        <div className="home-actions">
          <button disabled={busy} onClick={() => setRename({ id: project.id, name: project.name })}>重命名</button>
          <button disabled={busy} onClick={() => void update(project.id, { archived: !project.archived_at })}>{project.archived_at ? '恢复' : '归档'}</button>
        </div>
      </li>
    )}</ul>}
    {(offset > 0 || more) && <div className="home-actions">
      <button disabled={offset === 0 || loading} onClick={() => setOffset(value => value - 50)}>上一页</button>
      <button disabled={!more || loading} onClick={() => setOffset(value => value + 50)}>下一页</button>
    </div>}
  </main>;
}

function CreateProject({ navigate }: { navigate: Navigate }) {
  const memory = useWorkspaceMemory();
  const [name, setName] = useState('');
  const [idea, setIdea] = useState('');
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const created = useRef<{ project: Project; intent: string } | null>(null);
  const submission = useRef<AbortController | null>(null);
  useEffect(() => installDiscardGuard(!busy && !!(name.trim() || idea.trim())), [name, idea, busy]);
  useEffect(() => () => submission.current?.abort(), []);
  async function create(event: FormEvent) {
    event.preventDefault();
    if (submission.current || !name.trim()) return;
    const controller = new AbortController();
    submission.current = controller;
    const body = { name: name.trim(), description: idea.trim() };
    setBusy(true); setError('');
    try {
      const digest = await crypto.subtle.digest('SHA-256', new TextEncoder().encode(JSON.stringify(body)));
      if (controller.signal.aborted) return;
      const fingerprint = Array.from(new Uint8Array(digest), byte => byte.toString(16).padStart(2, '0')).join('');
      const projectIntent = 'workflow:create-project:' + fingerprint;
      const project = created.current?.project ?? await api<Project>('/projects', body,
        pendingRequestKey(memory, projectIntent), controller.signal);
      if (controller.signal.aborted) return;
      created.current = { project, intent: projectIntent };
      if (body.description) {
        const discussionIntent = 'workflow:create-initial-discussion:' + project.id;
        const discussion = await api<{ id: string }>('/projects/' + project.id + '/discussions',
          { idea: body.description }, pendingRequestKey(memory, discussionIntent), controller.signal);
        if (controller.signal.aborted) return;
        remember('design-room.discussion.' + project.id, discussion.id);
        finishRequestIntent(memory, discussionIntent);
      }
      finishRequestIntent(memory, projectIntent);
      navigate(projectPath(project.id, 'discussion'));
    } catch (cause) {
      if (!controller.signal.aborted) setError(cause instanceof Error ? cause.message : '创建项目失败');
    } finally {
      submission.current = null;
      if (!controller.signal.aborted) setBusy(false);
    }
  }
  return <main className="workflow-home narrow">
    <button onClick={() => {
      if (created.current) {
        finishRequestIntent(memory, created.current.intent);
        navigate(projectPath(created.current.project.id, 'discussion'));
      }
      else if ((!name.trim() && !idea.trim()) || window.confirm('放弃未提交的项目信息？')) navigate('/');
    }}>{created.current ? '打开已创建项目' : '返回项目首页'}</button>
    <h1>新建项目</h1>
    <form className="home-form" onSubmit={create}>
      <label>项目名称<input required maxLength={120} readOnly={!!created.current} value={name} onChange={event => setName(event.target.value)} /></label>
      <label>初始需求<textarea rows={5} maxLength={4000} readOnly={!!created.current} value={idea} onChange={event => setIdea(event.target.value)} /></label>
      {error && <p role="alert">{error}</p>}
      <button className="primary" disabled={busy || !name.trim()}>{busy ? '正在创建…' : created.current ? '重试创建讨论' : '创建项目'}</button>
    </form>
  </main>;
}

function ProjectShell({ projectId, stage, navigate, openDemo }: {
  projectId: string; stage: WorkspaceStage; navigate: Navigate; openDemo: () => void;
}) {
  const [project, setProject] = useState<Project | null>(null);
  const [projects, setProjects] = useState<Project[]>([]);
  const [error, setError] = useState('');

  useEffect(() => {
    const controller = new AbortController();
    void api<Project>('/projects/' + projectId, undefined, undefined, controller.signal)
      .then(row => { if (!controller.signal.aborted) { setProject(row); setError(''); } })
      .catch(cause => { if (!controller.signal.aborted) setError(cause.message); });
    return () => controller.abort();
  }, [projectId, stage]);
  useEffect(() => {
    const controller = new AbortController();
    void api<Project[]>('/projects?limit=100', undefined, undefined, controller.signal)
      .then(rows => { if (!controller.signal.aborted) setProjects(rows); }).catch(() => {});
    return () => controller.abort();
  }, [projectId]);
  useEffect(() => {
    if (!project || project.archived_at) return;
    remember('workflow.workspace.' + projectId, stage);
    remember('workflow.recent', JSON.stringify([projectId, ...readRecent().filter(id => id !== projectId)].slice(0, 12)));
  }, [project, projectId, stage]);
  if (!project) return <main className="workflow-home">
    <button onClick={() => navigate('/')}>返回项目首页</button><p role={error ? 'alert' : 'status'}>{error || '正在打开项目…'}</p>
  </main>;
  if (project.archived_at) return <main className="workflow-home narrow"><button onClick={() => navigate('/')}>返回项目首页</button>
    <h1>{project.name}</h1><p>此项目已归档。在首页的「已归档」中恢复后可继续工作。</p></main>;
  return <ProjectProvider project={project}>
    <ContextSidebarProvider projects={projects} open={row => navigate(recordedPath(row))}>
      <div className="project-shell">
        <WorkspaceHeader project={project} stage={stage} overview={() => navigate(projectPath(projectId))} />
        <WorkspaceOutlet stage={stage} navigate={navigate} openDemo={openDemo} />
      </div>
    </ContextSidebarProvider>
  </ProjectProvider>;
}
