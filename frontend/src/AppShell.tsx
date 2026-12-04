import { lazy, Suspense, useEffect, useLayoutEffect, useRef, useState, type FormEvent } from 'react';
import { api } from './apiClient';
import { ProjectProvider, type Project } from './ProjectContext';
import { ThemeProvider, useTheme } from './ThemeProvider';
import { projectPath, WorkspaceHeader, workspaceLabels, type WorkspaceStage } from './WorkspaceHeader';
import { DiscussionWorkspace } from './Workbench';
import './appShell.css';

const PlanningWorkspace = lazy(() => import('./PlanningWorkspace').then(module => ({ default: module.PlanningWorkspace })));
type Navigate = (path: string) => void;
type SpecReference = { sid: string; draftId: string; requirementId?: string };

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
  const [path, setPath] = useState(location.pathname);
  useEffect(() => {
    function onPop() {
      const previous = path.split('/').slice(0, 3).join('/');
      const next = location.pathname.split('/').slice(0, 3).join('/');
      if (previous !== next && document.querySelector('[data-unsaved-plan="true"]')
        && !window.confirm('规划工作区有未保存的修改，离开此项目？')) {
        history.pushState(null, '', path);
        return;
      }
      setPath(location.pathname);
    }
    window.addEventListener('popstate', onPop);
    return () => window.removeEventListener('popstate', onPop);
  }, [path]);
  function navigate(next: string) {
    if (next !== location.pathname) history.pushState(null, '', next);
    setPath(next);
  }
  const match = path.match(/^\/projects\/([0-9a-f-]{36})(?:\/([a-z]+))?\/?$/i);
  const candidate = match?.[2] ?? 'overview';
  const stage = Object.hasOwn(workspaceLabels, candidate) ? candidate as WorkspaceStage : null;
  return <div className="workflow-app" data-workbench-theme={theme}>
    {match && stage ? <ProjectShell key={match[1]} projectId={match[1]} stage={stage} navigate={navigate} openDemo={openDemo} />
      : path === '/settings' ? <Settings navigate={navigate} />
      : path === '/projects/new' ? <CreateProject navigate={navigate} />
      : path === '/' ? <ProjectHome navigate={navigate} />
      : <main className="workflow-home"><h1>找不到页面</h1><button onClick={() => navigate('/')}>返回项目首页</button></main>}
  </div>;
}

function ProjectHome({ navigate }: { navigate: Navigate }) {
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
      <div className="home-actions"><button onClick={() => navigate('/settings')}>全局设置</button>
        <button className="primary" onClick={() => navigate('/projects/new')}>新建项目</button></div></header>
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
        </form> : <button className="project-title" onClick={() => navigate(recordedPath(project))}><strong>{project.name}</strong>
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
  const [name, setName] = useState('');
  const [idea, setIdea] = useState('');
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const created = useRef<Project | null>(null);
  const projectKey = useRef<{ signature: string; key: string } | null>(null);
  const requestKey = useRef<string | null>(null);
  useEffect(() => installDiscardGuard(!busy && !!(name.trim() || idea.trim())), [name, idea, busy]);
  async function create(event: FormEvent) {
    event.preventDefault();
    if (busy || !name.trim()) return;
    const body = { name: name.trim(), description: idea.trim() };
    const signature = JSON.stringify(body);
    if (projectKey.current?.signature !== signature) projectKey.current = { signature, key: crypto.randomUUID() };
    requestKey.current ??= crypto.randomUUID();
    setBusy(true); setError('');
    try {
      const project = created.current ?? await api<Project>('/projects', body, projectKey.current.key);
      created.current = project;
      if (body.description) {
        const discussion = await api<{ id: string }>('/projects/' + project.id + '/discussions', { idea: body.description }, requestKey.current);
        remember('design-room.discussion.' + project.id, discussion.id);
      }
      navigate(projectPath(project.id, 'discussion'));
    } catch (cause) { setError(cause instanceof Error ? cause.message : '创建项目失败'); }
    finally { setBusy(false); }
  }
  return <main className="workflow-home narrow">
    <button onClick={() => {
      if (created.current) navigate(projectPath(created.current.id, 'discussion'));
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

function Settings({ navigate }: { navigate: Navigate }) {
  const { theme, changeTheme } = useTheme();
  return <main className="workflow-home narrow">
    <button onClick={() => navigate('/')}>返回项目首页</button><h1>全局设置</h1>
    <label>界面主题<select value={theme} onChange={event => changeTheme(event.target.value === 'light' ? 'light' : 'dark')}>
      <option value="dark">深色</option><option value="light">浅色</option>
    </select></label>
    <p>讨论与规划共用服务端模型配置。修改环境配置后重启本地服务。</p>
  </main>;
}

function ProjectShell({ projectId, stage, navigate, openDemo }: {
  projectId: string; stage: WorkspaceStage; navigate: Navigate; openDemo: () => void;
}) {
  const { theme } = useTheme();
  const [project, setProject] = useState<Project | null>(null);
  const [projects, setProjects] = useState<Project[]>([]);
  const [error, setError] = useState('');
  const [spec, selectSpec] = useState<SpecReference | null>(null);
  const [preferredDraft, setPreferredDraft] = useState<string | null>(null);
  const [visitedPlanning, setVisitedPlanning] = useState(stage === 'planning');
  const discussion = useRef<HTMLDivElement>(null);
  const offset = useRef<{ id?: string; top: number } | undefined>(undefined);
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
  useEffect(() => { if (stage === 'planning') setVisitedPlanning(true); }, [stage]);
  useLayoutEffect(() => {
    if (stage !== 'discussion' || !offset.current) return;
    const thread = discussion.current?.querySelector<HTMLElement>('#discussion-thread');
    if (thread && thread.dataset.sessionId === offset.current.id) thread.scrollTop = offset.current.top;
    offset.current = undefined;
  }, [stage]);
  function go(path: string) {
    const thread = discussion.current?.querySelector<HTMLElement>('#discussion-thread');
    if (stage === 'discussion' && thread) offset.current = { id: thread.dataset.sessionId, top: thread.scrollTop };
    if (!path.startsWith(projectPath(projectId) + '/') && path !== projectPath(projectId) &&
      document.querySelector('[data-unsaved-plan="true"]') && !window.confirm('规划工作区有未保存的更改，离开此项目？')) return;
    navigate(path);
  }
  if (!project) return <main className="workflow-home">
    <button onClick={() => navigate('/')}>返回项目首页</button><p role={error ? 'alert' : 'status'}>{error || '正在打开项目…'}</p>
  </main>;
  if (project.archived_at) return <main className="workflow-home narrow"><button onClick={() => navigate('/')}>返回项目首页</button>
    <h1>{project.name}</h1><p>此项目已归档。在首页的「已归档」中恢复后可继续工作。</p></main>;
  return <ProjectProvider project={project}>
    <div className="project-shell flowstudio-shell" data-workbench-theme={theme}>
      <WorkspaceHeader project={project} stage={stage} projects={projects} navigate={go} open={row => go(recordedPath(row))} />
      <div ref={discussion} className="shell workbench-shell discussion-workspace-root" data-workbench-theme={theme}
        hidden={stage !== 'discussion'}>
        <DiscussionWorkspace active={stage === 'discussion'} reference={spec} clearReference={() => selectSpec(null)}
          openDemo={openDemo} openPlanning={draft => { setPreferredDraft(draft); go(projectPath(projectId, 'planning')); }} />
      </div>
      {(visitedPlanning || stage === 'planning') && <div className="project-view" hidden={stage !== 'planning'}>
        <Suspense fallback={<p role="status">正在加载规划工作区…</p>}>
          <PlanningWorkspace active={stage === 'planning'} preferredDraft={preferredDraft} openSpec={(sid, draftId, requirementId) => {
            selectSpec({ sid, draftId, requirementId }); go(projectPath(projectId, 'discussion'));
          }} />
        </Suspense>
      </div>}
      {stage !== 'discussion' && stage !== 'planning' && <main className={stage + '-workspace-root project-overview'}>
        <h1>{stage === 'overview' ? project.name : workspaceLabels[stage]}</h1>
        {stage === 'overview' ? <>
          {project.description && <p>{project.description}</p>}
          <p>当前阶段 · {workspaceLabels[project.stage]}</p>
          <button className="primary" onClick={() => go(projectPath(projectId, project.stage))}>继续开发</button>
        </> : <p>{stage === 'execution' ? '执行模块尚未接入。可在任务规划中为冻结版本生成执行准备信息。'
          : stage === 'observation' ? '接入执行模块并产生真实运行后，将在这里查看运行记录。'
          : '可验收的产物和测试证据将在交付阶段显示。'}</p>}
      </main>}
    </div>
  </ProjectProvider>;
}
