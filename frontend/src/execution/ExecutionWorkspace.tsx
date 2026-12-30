import { useEffect, useMemo, useRef, useState } from 'react';
import { api } from '../apiClient';
import { useProject } from '../ProjectContext';
import { useWorkspaceMemory, useWorkspaceState } from '../workspaceMemory';
import { RunActivity, runStatus, type RunSnapshot, type RunSummary } from './RunActivity';
import { useRunSelection } from './runSelection';
import { finishRequestIntent, pendingRequestKey } from '../requestIntent';
import { parseRequiredNames, type CheckKind } from './runOptions';
import {
  canonicalProfileProblem, profileBindings, profileTargetProblem, type ProfileSelections,
} from './profileBindings';
import { TemplatePackSelector } from './TemplatePackSelector';
import {
  selectedTemplateBindings, templateCompatibilityProblem, templateSelectionProblem,
  type HostTemplatePack, type TemplatePackSelections,
} from './templatePackages';
import { MAX_WORKFLOW_BYTES, parseWorkflow } from './workflowOptions';
import './execution.css';

type Plan = { id: string; revision: number; plan_hash: string };
type PackageCompatibility = {
  plan_revision_id: string;
  package_hash: string;
  status: 'AWAITING_EXECUTION_BINDING' | 'PREVIEW_ONLY' | 'BLOCKED';
  reasons: string[];
  bound: boolean;
  registered: boolean;
  task_count: number;
  work_package_count: number;
  real_issues: { message: string }[];
  compatibility?: {
    languages: string[];
    capabilities: string[];
    artifact_formats: string[];
  };
};
const handoffReasons: Record<string, string> = {
  TEST_PLAN: '模拟规划仅供预览',
  STALE_SPEC: '签收规格已有新版本',
  SUPERSEDED_PLAN: '冻结计划已有新版本',
  ARCHIVED_PROJECT: '项目已归档',
  VALIDATION_BLOCKED: '交付包有阻断项，请回到规划查看诊断',
};
type RunList = {
  enabled: boolean;
  real_enabled: boolean;
  delivery_enabled?: boolean;
  git_repositories?: string[];
  items: RunSummary[];
};
type GitFile = { node_id: string; output_port: string; path: string };
type RunMode = 'FIXTURE' | 'DEEPSEEK';
type TokenBudgetMode = 'off' | 'soft' | 'hard';
type HostProfile = {
  profile_id: string;
  profile_hash: string;
  language?: string;
  target_hint?: string;
  cases?: unknown[];
  steps?: unknown[];
};
type HostProfileRegistry = { profiles: HostProfile[] };
type HostTemplateRegistry = { packs: HostTemplatePack[] };
const views = [['launch', '新建运行'], ['history', '运行历史']] as const;

function parseGitFiles(text: string): GitFile[] | null {
  try {
    const files: unknown = JSON.parse(text);
    if (!Array.isArray(files) || files.length < 1 || files.length > 16) return null;
    return files.every(item => item && Object.keys(item).length === 3
      && [item.node_id, item.output_port, item.path].every(value => typeof value === 'string' && value.trim()))
      ? files : null;
  } catch {
    return null;
  }
}

export function ExecutionWorkspace({ openPlanning }: { openPlanning: () => void }) {
  const { project, projectId } = useProject();
  const memory = useWorkspaceMemory();
  const root = '/projects/' + encodeURIComponent(projectId);
  const [runId, setRunId] = useRunSelection();
  const [view, setView] = useWorkspaceState<'launch' | 'history'>('execution.view', () => 'history');

  const [runs, setRuns] = useState<RunList | null>(null);
  const [plans, setPlans] = useState<Plan[]>([]);
  const [canonicalProfiles, setCanonicalProfiles] = useState<HostProfile[]>([]);
  const [browserProfiles, setBrowserProfiles] = useState<HostProfile[]>([]);
  const [templatePacks, setTemplatePacks] = useState<HostTemplatePack[]>([]);
  const [canonicalSelections, setCanonicalSelections] = useState<ProfileSelections>({});
  const [browserSelections, setBrowserSelections] = useState<ProfileSelections>({});
  const [templateSelections, setTemplateSelections] = useState<TemplatePackSelections>({});
  const [requestedPlan] = useState(() => new URLSearchParams(location.search).get('plan') ?? '');
  const [planId, setPlanId] = useState(requestedPlan);
  const [compatibility, setCompatibility] = useState<PackageCompatibility | null>(null);
  const [compatibilityError, setCompatibilityError] = useState('');
  const [mode, setMode] = useState<RunMode>('FIXTURE');
  const [checkKind, setCheckKind] = useState<CheckKind>('python');
  const [names, setNames] = useState('');
  const [allowOnline, setAllowOnline] = useState(false);
  const [allowDelegation, setAllowDelegation] = useState(false);
  const [tokenBudgetMode, setTokenBudgetMode] = useState<TokenBudgetMode>('soft');
  const [workflowText, setWorkflowText] = useState('');
  const [workflowConfirmed, setWorkflowConfirmed] = useState(false);
  const [workflowLoading, setWorkflowLoading] = useState(false);
  const [workflowFileError, setWorkflowFileError] = useState('');
  const [gitRepository, setGitRepository] = useState('');
  const [gitFilesText, setGitFilesText] = useState('');
  const [refresh, setRefresh] = useState(0);
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [startError, setStartError] = useState('');
  const launch = useRef<AbortController | null>(null);
  const fileReadVersion = useRef(0);

  useEffect(() => {
    if (requestedPlan) setView('launch');
  }, [requestedPlan, setView]);

  useEffect(() => () => {
    launch.current?.abort();
    fileReadVersion.current += 1;
  }, []);
  useEffect(() => {
    const controller = new AbortController();
    setError('');
    setLoading(true);
    void Promise.all([
      api<RunList>(root + '/execution-runs', undefined, undefined, controller.signal),
      api<Plan[]>(root + '/planning-plans?mode=REAL', undefined, undefined, controller.signal),
      api<HostProfileRegistry>(root + '/canonical-vectors', undefined, undefined, controller.signal),
      api<HostProfileRegistry>(root + '/browser-profiles', undefined, undefined, controller.signal),
      api<HostTemplateRegistry>(root + '/template-packs', undefined, undefined, controller.signal),
    ]).then(([list, versions, canonical, browsers, templates]) => {
      if (controller.signal.aborted) return;
      setRuns(list);
      setPlans(versions);
      setCanonicalProfiles(canonical.profiles);
      setBrowserProfiles(browsers.profiles);
      setTemplatePacks(templates.packs);
      setPlanId(selected => selected || versions[0]?.id || '');
      setAllowOnline(false);
      setWorkflowConfirmed(false);
      setLoading(false);
    }).catch(cause => {
      if (controller.signal.aborted) return;
      setError(cause instanceof Error ? cause.message : '读取执行工作区失败。');
      setLoading(false);
    });
    return () => controller.abort();
  }, [refresh, root]);

  const plan = plans.find(item => item.id === planId);
  const compatible = compatibility?.plan_revision_id === plan?.id ? compatibility : null;
  useEffect(() => {
    setCompatibility(null);
    setCompatibilityError('');
    if (!plan) return;
    const controller = new AbortController();
    void api<PackageCompatibility>(root + '/planning-plans/' + plan.id + '/execution-compatibility',
      undefined, undefined, controller.signal).then(result => {
        if (!controller.signal.aborted) setCompatibility(result);
      }).catch(cause => {
        if (!controller.signal.aborted) setCompatibilityError(cause instanceof Error ? cause.message : '读取执行兼容性失败。');
      });
    return () => controller.abort();
  }, [plan, refresh, root]);
  const online = mode === 'DEEPSEEK';
  const enabled = online ? runs?.real_enabled : runs?.enabled;
  const requiredNames = parseRequiredNames(names, checkKind);
  const workflow = useMemo(() => parseWorkflow(workflowText), [workflowText]);
  const buildProfile = workflow.status === 'ready' ? workflow.workflow.delivery?.profile : undefined;
  const workflowError = workflowFileError || (workflow.status === 'invalid' ? workflow.message : '')
    || (buildProfile && !runs?.delivery_enabled ? '本机尚未启用受控构建。' : '')
    || (buildProfile && (!online || checkKind !== 'python') ? '此构建配置需要 DeepSeek 和 Python 源码校验。' : '');
  const gitFiles = useMemo(() => parseGitFiles(gitFilesText), [gitFilesText]);
  const gitRepositories = runs?.git_repositories ?? [];
  let gitError = '';
  if (gitRepository && !gitRepositories.includes(gitRepository)) gitError = '本机已撤销这个 Git 仓库的登记。';
  else if (gitRepository && (!online || workflow.status !== 'ready' || buildProfile)) {
    gitError = 'Git 源码修改需要 DeepSeek、显式工作流和静态校验。';
  } else if (gitRepository && !gitFiles) gitError = '请填写 1 至 16 条有效的 Agent 输出路径绑定。';
  const canonicalProfileError = online ? canonicalProfiles.flatMap(profile => {
    if (!(profile.profile_id in canonicalSelections)) return [];
    const problem = canonicalProfileProblem(profile.language, checkKind)
      ?? profileTargetProblem(canonicalSelections[profile.profile_id], 'canonical');
    return problem ? [profile.profile_id + '：' + problem] : [];
  })[0] ?? '' : '';
  const browserProfileError = online ? browserProfiles.flatMap(profile => {
    if (!(profile.profile_id in browserSelections)) return [];
    const problem = profileTargetProblem(browserSelections[profile.profile_id], 'browser');
    return problem ? [profile.profile_id + '：' + problem] : [];
  })[0] ?? '' : '';
  const profileError = canonicalProfileError || browserProfileError;
  const templateSelectionIssue = templateSelectionProblem(templatePacks, templateSelections);
  const templateCompatibilityIssue = compatible?.compatibility
    ? templatePacks.flatMap(pack => {
      const selected = templateSelections[pack.template_id + '@' + pack.version]?.selected;
      const problem = selected
        ? templateCompatibilityProblem(pack, compatible.compatibility!) : '';
      return problem ? [pack.template_id + '@' + pack.version + '：' + problem] : [];
    })[0] ?? ''
    : '';
  const templateError = templateSelectionIssue || templateCompatibilityIssue;
  const availableTemplatePacks = useMemo(() => templatePacks.filter(pack => (
    !compatible?.compatibility
    || !templateCompatibilityProblem(pack, compatible.compatibility)
  )), [compatible?.compatibility, templatePacks]);
  const canStart = enabled && !project.archived_at && compatible?.status === 'AWAITING_EXECUTION_BINDING'
    && (!online || (allowOnline && requiredNames !== null && !compatible.real_issues.length))
    && !workflowLoading && !workflowError && !gitError && !profileError && !templateError
    && (workflow.status === 'empty' || workflowConfirmed);

  function toggleProfile(
    profile: HostProfile, enabled: boolean, kind: 'canonical' | 'browser',
  ) {
    const update = kind === 'canonical' ? setCanonicalSelections : setBrowserSelections;
    update(current => {
      const next = { ...current };
      if (enabled) {
        next[profile.profile_id] = kind === 'canonical'
          ? profile.target_hint ?? '' : 'index.html';
      } else delete next[profile.profile_id];
      return next;
    });
    setAllowOnline(false);
    setStartError('');
  }

  function editProfileTarget(
    profileId: string, target: string, kind: 'canonical' | 'browser',
  ) {
    const update = kind === 'canonical' ? setCanonicalSelections : setBrowserSelections;
    update(current => ({ ...current, [profileId]: target }));
    setAllowOnline(false);
    setStartError('');
  }

  function resetWorkflowConfirmation() {
    setWorkflowConfirmed(false);
    setAllowOnline(false);
    setStartError('');
  }

  function editWorkflow(text: string) {
    fileReadVersion.current += 1;
    resetWorkflowConfirmation();
    setWorkflowLoading(false);
    setWorkflowFileError('');
    setWorkflowText(text);
  }

  async function loadWorkflow(file: File) {
    const version = ++fileReadVersion.current;
    resetWorkflowConfirmation();
    setWorkflowFileError('');
    if (file.size > MAX_WORKFLOW_BYTES) {
      setWorkflowLoading(false);
      setWorkflowFileError('工作流 JSON 不能超过 128 KiB。');
      return;
    }
    setWorkflowLoading(true);
    try {
      const text = await file.text();
      if (version !== fileReadVersion.current) return;
      if (text.trim()) setWorkflowText(text);
      else setWorkflowFileError('所选文件没有工作流 JSON。');
    } catch {
      if (version === fileReadVersion.current) setWorkflowFileError('无法读取所选的工作流文件。');
    } finally {
      if (version === fileReadVersion.current) setWorkflowLoading(false);
    }
  }

  async function start() {
    if (!plan || !compatible || !canStart || launch.current) return;
    const controller = new AbortController();
    launch.current = controller;
    setBusy(true); setStartError('');
    try {
      const binding = await api<{ id: string }>(root + '/execution-bindings', {
        plan_revision_id: plan.id,
        expected_package_hash: compatible.package_hash,
        executor: 'engineering.native',
        ...(workflow.status === 'ready' && { workflow: workflow.workflow }),
        ...(gitRepository && gitFiles && { git_base: { repository_id: gitRepository, files: gitFiles } }),
        ...(selectedTemplateBindings(templatePacks, templateSelections).length && {
          template_packs: selectedTemplateBindings(templatePacks, templateSelections),
        }),
        ...(online && {
          mode: 'DEEPSEEK', check: { kind: checkKind, required_names: requiredNames },
          token_budget_mode: tokenBudgetMode,
          ...(allowDelegation && { allow_delegation: true }),
          ...(Object.keys(canonicalSelections).length && {
            canonical_vectors: profileBindings(canonicalSelections, 'canonical'),
          }),
          ...(Object.keys(browserSelections).length && {
            browser_profiles: profileBindings(browserSelections, 'browser'),
          }),
        }),
      }, undefined, controller.signal);
      if (controller.signal.aborted) return;
      const intent = projectId + ':execution.pending.' + binding.id;
      const key = pendingRequestKey(memory, intent);
      const run = await api<RunSnapshot>(root + '/execution-runs', { binding_id: binding.id }, key, controller.signal);
      if (controller.signal.aborted) return;
      finishRequestIntent(memory, intent);
      setRuns(current => current && {
        ...current,
        items: [run, ...current.items.filter(item => item.id !== run.id)],
      });
      setRunId(run.id);
      setAllowOnline(false);
      setWorkflowConfirmed(false);
      setView('history');
    } catch (cause) {
      if (!controller.signal.aborted) setStartError(cause instanceof Error ? cause.message : '启动验证运行失败。');
    } finally {
      launch.current = null;
      if (!controller.signal.aborted) setBusy(false);
    }
  }

  const selected = runs?.items.find(run => run.id === runId) ?? runs?.items[0];
  useEffect(() => {
    if (!runId && selected) setRunId(selected.id);
  }, [runId, selected, setRunId]);
  return <main className="execution-workspace execution-main">
      <header className="execution-row execution-page-heading">
        <h1>{view === 'launch' ? '新建验证运行' : '开发执行'}</h1>
        <nav className="execution-actions" aria-label="执行视图">{views.map(([key, label]) =>
          <button type="button" key={key} aria-current={key === view ? 'page' : undefined}
            onClick={() => setView(key)}>{label}</button>)}
          <button type="button" disabled={loading || busy} onClick={() => setRefresh(value => value + 1)}>刷新列表</button>
        </nav>
      </header>
      {loading && <p role="status">正在读取冻结计划和运行历史…</p>}
      {error && <p role="alert">{error}</p>}
      {view === 'launch' && runs && <>
        {project.archived_at && <p>项目已归档，仍可查看运行历史。</p>}
        {plans.length ? <section className="execution-section">
          <label className="execution-field">冻结计划
            <select disabled={busy} value={plan?.id ?? ''} onChange={event => {
              setPlanId(event.target.value); resetWorkflowConfirmation();
            }}>
              {!plan && <option value="" disabled>请选择项目内冻结计划</option>}
              {plans.map(item => <option key={item.id} value={item.id}>版本 {item.revision} · {item.id.slice(0, 8)}</option>)}
            </select>
          </label>
          {plan && <p>计划摘要 <code>{plan.plan_hash}</code></p>}
          {plan && !compatible && !compatibilityError && <p role="status">正在检查工程规划交付包…</p>}
          {compatibilityError && <p role="alert">{compatibilityError}</p>}
          {compatible && <>
            <p>工作包 {compatible.work_package_count} · 任务 {compatible.task_count} ·
              {compatible.bound ? '已有执行绑定' : compatible.registered ? '已登记交接，等待绑定' : '尚未绑定'}</p>
            {compatible.reasons.map(reason => <p role="alert" key={reason}>{handoffReasons[reason] ?? reason}</p>)}
            {compatible.real_issues.length ? <ul aria-label="真实执行能力阻断">
              {compatible.real_issues.map(issue => <li key={issue.message}>{issue.message}</li>)}
            </ul> : compatible.status === 'AWAITING_EXECUTION_BINDING' &&
              <p>冻结任务可映射到原生执行能力，启动时校验本机配置。</p>}
          </>}
          <details className="execution-workflow-input">
            <summary>多阶段工作流兼容配置（可选）</summary>
            <p id="execution-workflow-help">留空即使用交付包的冻结编排。兼容 JSON 只配置阶段、关卡与资源连接，必须覆盖交付包的全部任务并保留冻结依赖。</p>
            <label className="execution-field">导入工作流 JSON
              <input type="file" accept=".json,application/json" disabled={busy} onChange={event => {
                const file = event.target.files?.[0];
                event.target.value = '';
                if (file) void loadWorkflow(file);
              }} />
            </label>
            <label className="execution-field">工作流定义
              <textarea rows={6} value={workflowText} disabled={busy} spellCheck={false}
                placeholder="粘贴 workflow-definition/v1 JSON" aria-invalid={!!workflowError}
                aria-describedby="execution-workflow-help"
                onChange={event => editWorkflow(event.target.value)} />
            </label>
            {workflowLoading && <p role="status">正在读取工作流文件…</p>}
            {workflowError && <p role="alert">{workflowError}</p>}
            {workflow.status === 'ready' && !workflowError && !workflowLoading &&
              <label className="execution-check">
                <input type="checkbox" checked={workflowConfirmed} disabled={busy}
                  onChange={event => setWorkflowConfirmed(event.target.checked)} />
                使用此工作流运行当前冻结计划（{workflow.workflow.stages.length} 个阶段，{workflow.workflow.nodes.length} 个节点）
              </label>}
            {(workflowText || workflowFileError || workflowLoading) &&
              <button type="button" disabled={busy} onClick={() => editWorkflow('')}>清除工作流定义</button>}
          </details>
          {(gitRepositories.length > 0 || gitRepository) && <details className="execution-workflow-input">
            <summary>现有 Git 源项目（可选）</summary>
            <label className="execution-field">Git 源项目
              <select value={gitRepository} disabled={busy} onChange={event => {
                setGitRepository(event.target.value); setAllowOnline(false); setStartError('');
              }}>
                <option value="">空工作区</option>
                {gitRepository && !gitRepositories.includes(gitRepository) &&
                  <option value={gitRepository} disabled>{gitRepository}（已撤销）</option>}
                {gitRepositories.map(repository => <option key={repository} value={repository}>{repository}</option>)}
              </select>
            </label>
            {gitRepository && <>
              <label className="execution-field">Agent 输出路径绑定
                <textarea value={gitFilesText} rows={5} disabled={busy} maxLength={8192} spellCheck={false}
                  placeholder={'[{"node_id":"dev","output_port":"patch","path":"src/app.py"}]'}
                  aria-describedby="execution-git-help" aria-invalid={!!gitError}
                  onChange={event => { setGitFilesText(event.target.value); setAllowOnline(false); setStartError(''); }} />
              </label>
              <p id="execution-git-help">
                填写 JSON 数组，将工作流的 Agent 节点和输出端口对应到已提交的仓库相对路径。系统会从干净的 HEAD 读取源码。
              </p>
              {gitError && <p role="alert">{gitError}</p>}
            </>}
          </details>}
          <label className="execution-field">执行模式
            <select disabled={busy} value={mode} onChange={event => {
              setMode(event.target.value as RunMode); setAllowOnline(false); setStartError('');
            }}>
              <option value="FIXTURE">本地测试模型{!runs.enabled && '（未开启）'}</option>
              <option value="DEEPSEEK" disabled={!runs.real_enabled}>DeepSeek{!runs.real_enabled && '（未开启）'}</option>
            </select>
          </label>
          <TemplatePackSelector packs={availableTemplatePacks} selections={templateSelections}
            busy={busy} error={templateError} onChange={value => {
              setTemplateSelections(value); setAllowOnline(false); setStartError('');
            }} />
          {online ? <>
            <label className="execution-field">静态校验
              <select disabled={busy} value={checkKind} onChange={event => {
                setCheckKind(event.target.value as CheckKind); setAllowOnline(false);
              }}>
                <option value="python">Python 源码</option>
                <option value="javascript">JavaScript 源码</option>
                <option value="json">JSON 对象</option>
              </select>
            </label>
            <label className="execution-field">{checkKind === 'json' ? '必需的顶层字段' : '必需的函数或类名'}
              <input type="text" maxLength={1040} disabled={busy} value={names}
                placeholder="可选，多个名称用逗号分隔" aria-invalid={requiredNames === null}
                onChange={event => { setNames(event.target.value); setAllowOnline(false); }} />
            </label>
            {requiredNames === null && <p role="alert">请填写至多 16 个不同名称，每个名称以字母或下划线开头，最长 64 字符。</p>}
            <label className="execution-field">节点累计 Token 策略
              <select disabled={busy} value={tokenBudgetMode} onChange={event => {
                setTokenBudgetMode(event.target.value as TokenBudgetMode);
                setAllowOnline(false); setStartError('');
              }}>
                <option value="soft">软预算（默认，超限提示但继续）</option>
                <option value="off">不设节点 Token 目标</option>
                <option value="hard">硬预算（旧行为，立即停止）</option>
              </select>
            </label>
            <p>上下文窗口、单次输出、模型调用、工具调用和时长始终受限；Run 级总 Token 安全上限始终生效。</p>
            <details className="execution-workflow-input">
              <summary>宿主验收 Profile（可选）</summary>
              <p>Profile 和断言由宿主冻结，模型不能修改。目标必须与冻结任务的最终产物路径一致。</p>
              {!!canonicalProfiles.length && <fieldset className="execution-profile-group">
                <legend>Canonical vectors</legend>
                {canonicalProfiles.map(profile => {
                  const selected = profile.profile_id in canonicalSelections;
                  const incompatible = canonicalProfileProblem(profile.language, checkKind);
                  return <div className="execution-profile-row" key={profile.profile_id}>
                    <label className="execution-check">
                      <input type="checkbox" checked={selected} disabled={busy || !!incompatible}
                        onChange={event => toggleProfile(profile, event.target.checked, 'canonical')} />
                      <span><code>{profile.profile_id}</code> · {profile.cases?.length ?? 0} 项宿主用例
                        {incompatible && <small>{incompatible}</small>}</span>
                    </label>
                    {selected && <label className="execution-field">目标 JavaScript 产物
                      <input type="text" maxLength={200} disabled={busy}
                        value={canonicalSelections[profile.profile_id]}
                        aria-invalid={!!profileTargetProblem(canonicalSelections[profile.profile_id], 'canonical')}
                        onChange={event => editProfileTarget(profile.profile_id, event.target.value, 'canonical')} />
                    </label>}
                  </div>;
                })}
              </fieldset>}
              {!!browserProfiles.length && <fieldset className="execution-profile-group">
                <legend>浏览器宿主验证</legend>
                {browserProfiles.map(profile => {
                  const selected = profile.profile_id in browserSelections;
                  return <div className="execution-profile-row" key={profile.profile_id}>
                    <label className="execution-check">
                      <input type="checkbox" checked={selected} disabled={busy}
                        onChange={event => toggleProfile(profile, event.target.checked, 'browser')} />
                      <span><code>{profile.profile_id}</code> · {profile.steps?.length ?? 0} 个交互步骤</span>
                    </label>
                    {selected && <label className="execution-field">HTML 入口产物
                      <input type="text" maxLength={200} disabled={busy}
                        value={browserSelections[profile.profile_id]}
                        aria-invalid={!!profileTargetProblem(browserSelections[profile.profile_id], 'browser')}
                        onChange={event => editProfileTarget(profile.profile_id, event.target.value, 'browser')} />
                    </label>}
                  </div>;
                })}
              </fieldset>}
              {profileError && <p role="alert">{profileError}</p>}
            </details>
            <p>每次最多使用 4 个模型节点。{buildProfile
              ? '启动后会在受控工作区运行冻结用例。正式构建还需审批实际源码与测试证据。'
              : '系统按所选规则进行静态校验。'}</p>
            <label className="execution-check">
              <input type="checkbox" checked={allowDelegation} disabled={busy} aria-describedby="execution-delegation-help"
                onChange={event => {
                  setAllowDelegation(event.target.checked); setAllowOnline(false); setStartError('');
                }} />
              允许按需委派给子 Agent
            </label>
            <p id="execution-delegation-help">
              主 Agent 可把适合独立处理的工作交给子 Agent。子 Agent 只接收分配给它的任务上下文，并使用单独预留的预算。
            </p>
            <label className="execution-check">
              <input type="checkbox" checked={allowOnline} disabled={busy} onChange={event => setAllowOnline(event.target.checked)} />
              同意将冻结任务、相关证据{gitRepository ? '及所选 Git 源码' : ''}发送给 DeepSeek。本次调用会消耗 API 额度。
            </label>
          </> : <p>{runs.enabled ? '验证模式通过本地测试模型读写文件和检查产物。' : '当前服务未开启本地文件验证。'}</p>}
          <button type="button" className="primary" disabled={!canStart || loading || busy || !!error}
            onClick={() => void start()}>{busy ? '正在绑定并启动…' : online ? '使用 DeepSeek 验证' : '开始验证运行'}</button>
        </section> : <p>暂无正式冻结计划。<button type="button" onClick={openPlanning}>前往任务规划</button></p>}
      </>}
      {startError && <p role="alert">{startError}</p>}
      {view === 'history' && runs && (selected ? <>
        <label className="execution-run-picker">选择运行
          <select value={runId || selected.id} onChange={event => setRunId(event.target.value)}>
            {runId && selected.id !== runId && <option value={runId} disabled>当前选择不在原生运行列表</option>}
            {runs.items.map((run, index) => <option key={run.id} value={run.id}>
              {index === 0 ? '最近一次' : '历史'} · {runStatus(run.status)} · {new Date(run.created_at).toLocaleString('zh-CN', { hour12: false })}
            </option>)}
          </select>
        </label>
        {runId && runId !== selected.id ? <p role="status">所选运行不在本页的原生运行列表中。
          <button type="button" onClick={() => setRunId(selected.id)}>查看最近一次原生运行</button></p> :
          <RunActivity key={selected.id} root={root} projectId={projectId} runId={selected.id} />}
      </> : <div className="execution-empty"><h2>暂无工程运行</h2>
        <p>选择已冻结的计划，开始一次工程验证。</p>
        <button className="primary" type="button" onClick={() => setView('launch')}>新建运行</button></div>)}
    </main>;
}
