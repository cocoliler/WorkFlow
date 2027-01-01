import { useEffect, useRef, useState } from 'react';
import { api } from '../apiClient';
import { useProject } from '../ProjectContext';
import { formatTime, statusTone } from '../observation/runModel';
import { runStatus, type RunSummary } from './RunActivity';
import { useRunSelection } from './runSelection';
import { acceptanceHeadline, acceptanceTone, layerFailureText, layerStatusText, layerTone,
  repairTaskTarget, repairTaskTone, type AcceptanceReport, type RepairTask } from './acceptanceView';
import './execution.css';

type TemplateRef = { template_id: string; version: string; manifest_hash: string };
type Artifact = {
  id?: string; node_id?: string | null; deliverable_id?: string | null;
  path?: string; sha256: string; size_bytes: number;
  source_artifact_id?: string;
  asset_origin?: 'MODEL_ARTIFACT' | 'HOST_TEMPLATE' | 'HOST_GENERATED';
  template_refs?: TemplateRef[];
};
type Manifest = {
  build_profile: string; build_environment: string; generated_at: string; artifacts: Artifact[];
  source?: { plan_revision_id: string }; package_contents?: Record<string, { sha256: string; size_bytes: number }>;
  source_snapshot?: { id: string; name: string }[];
  source_runs?: { run_id: string; binding_id: string; plan_revision_id: string; verified_cases: string[] }[];
  tests?: { passed: number; failed: number; not_run: number; cold_passed: number; cold_failed: number };
  rendered_artifacts?: {
    path: string; source_sha256: string; rendered_sha256: string; manifest_hash: string;
    render_rule_version: string; source_kind: 'WORKFLOW_RENDERED';
  }[];
  rendered_documents?: {
    path: string; source_sha256: string; rendered_sha256: string; manifest_hash: string;
    render_rule_version: string; template_refs: TemplateRef[];
  }[];
  generated_files?: {
    path: string; sha256: string; size_bytes: number;
    asset_origin: 'HOST_GENERATED'; kind: string; manifest_hash: string;
    render_rule_version: string;
  }[];
  delivery?: {
    profile_id: string; entry_path: string; runnable_root: string;
    preview?: { profile_id: string; protocol: string; bind_host: string; port_policy: string };
  };
  template_refs?: TemplateRef[];
  document_binding?: { render_rule_version: string; template_render_rule_version?: string };
  known_limitations?: string[];
  checks: { case_id: string; status: string; node_id: string; evidence_id: string }[];
  coverage: { requirement_id: string; status: string; checks: string[] }[];
  reproduction_commands: string[];
};
type DeliveryRelease = {
  id: string;
  status: 'DELIVERED';
  manifest_hash: string;
  created_at: string;
  archive_sha256: string;
  artifact_count: number;
  generated_files: NonNullable<Manifest['generated_files']>;
  delivery?: Manifest['delivery'];
  tests?: Manifest['tests'];
};
type Delivery = {
  status: 'NOT_DELIVERED' | 'AWAITING_ACCEPTANCE' | 'ACCEPTED'; reason?: string | null;
  manifest: Manifest | null; manifest_hash: string | null; accepted_at: string | null;
  delivery_status?: 'DELIVERED' | 'VERIFIED' | 'RELEASE_FAILED' | 'FAILED' | 'RUNNING'
    | 'QUEUED' | 'PAUSING' | 'PAUSED' | 'WAITING_USER' | 'EXECUTION_SUCCEEDED' | 'VERIFYING';
  release?: DeliveryRelease | null;
  acceptance_block?: { code: string; message: string };
  artifacts?: Artifact[];
  assembly?: Assembly | null;
  verification?: VerificationCase[];
  verification_agent?: AgentVerification | null;
  acceptance?: AcceptanceReport | null;
  repair_tasks?: RepairTask[];
  delivery_stages?: { stage: 'EXECUTION_SUCCEEDED' | 'ARTIFACTS_MATERIALIZED' | 'VERIFICATION_PASSED' | 'DELIVERED'; passed: boolean }[];
};
type Quality = {
  planning: { revisions: number; incremental_revisions: number };
  execution: {
    runs: number; succeeded: number; failed: number; fixture_runs: number; real_runs: number;
    automatic_repairs: number; tokens: number; model_calls: number; tool_calls: number;
    budget_recovered_tokens: number; budget_released_calls: number; unknown_reserved_tokens: number;
    budget_soft_exceeded: number;
  };
  reuse: {
    computed_nodes: number; reused_nodes: number; cache_entries: number; cache_hit_rate: number;
    cache_objects: number; cache_bytes: number;
  };
  verification: {
    assemblies: number; assemblies_passed: number; first_pass_rate: number; cases: Record<string, number>;
    cache: { entries: number; hits: number; misses: number; hit_rate: number };
  };
  delivery: { releases: number; delivered: number };
  templates: {
    bindings: number;
    host_files: number;
    baseline_files: number;
    model_artifacts: number;
    rendered_documents: number;
    references: { template_id: string; version: string; manifest_hash: string; bindings: number }[];
  };
  tags: { fixture: boolean; real_model: boolean; verified: boolean; delivered: boolean };
};
type ReleaseSummary = {
  id: string; status: 'DELIVERED'; manifest_hash: string; created_at: string; artifact_count: number; name: string | null;
  delivery?: Manifest['delivery'];
};
type ReleaseDetail = {
  id: string; status: 'DELIVERED'; manifest_hash: string; manifest: Manifest & {
    release_id: string; status: 'DELIVERED'; created_at: string;
  };
  archive_sha256: string;
};
type AssemblyFile = {
  node_id: string | null; deliverable_id: string | null; target_path: string; sha256: string; size_bytes: number; inferred?: boolean;
  role?: 'CODE' | 'TEST' | 'DOC' | 'DATA'; self_authored?: boolean;
  asset_origin?: 'MODEL_ARTIFACT' | 'HOST_TEMPLATE'; template_ref?: string;
};
type Assembly = {
  status: 'PASSED' | 'FAILED'; files: AssemblyFile[]; archive: string | null; archive_sha256: string | null;
  issues: { code: string; message?: string; node_id?: string; deliverable_id?: string; target_path?: string }[];
};
type VerificationCase = {
  case_id: string; status: 'PASS' | 'FAIL' | 'NOT_RUN'; exit_code: number | null; duration_ms: number | null;
  stdout_tail: string; stderr_tail: string; origin?: 'HOST' | 'AGENT' | 'COLD';
  evidence?: {
    browser_version?: string;
    affected_paths?: string[];
    failure?: {
      code?: string; message?: string; index?: number; action?: string; selector?: string;
      expected?: unknown; actual?: unknown; duplicate_ids?: { id: string; count: number }[];
    };
    console_errors?: string[];
    external_requests?: string[];
  };
};
type Preview = {
  running: boolean; url?: string; entry_path?: string; profile_id?: string; read_only?: boolean;
};
type AgentVerification = {
  status: 'PASSED' | 'FAILED' | 'ERROR'; route: string | null; attempts: number;
  input_tokens: number; output_tokens: number; message: string;
  files: { path: string; sha256: string; size_bytes: number }[];
};

export function DeliveryWorkspace({ openExecution }: { openExecution: () => void }) {
  const { projectId, project } = useProject();
  const base = '/projects/' + encodeURIComponent(projectId) + '/execution-runs';
  const releaseBase = '/projects/' + encodeURIComponent(projectId) + '/execution-releases';
  const qualityBase = '/projects/' + encodeURIComponent(projectId) + '/execution-quality';
  const cacheBase = '/projects/' + encodeURIComponent(projectId) + '/execution-cache/gc';
  const [runId, setRunId] = useRunSelection();
  const [runs, setRuns] = useState<RunSummary[] | null>(null);
  const [delivery, setDelivery] = useState<{ runId: string; revision: number; record: Delivery } | null>(null);
  const [listError, setListError] = useState('');
  const [deliveryError, setDeliveryError] = useState('');
  const [acceptError, setAcceptError] = useState('');
  const [viewRevision, setViewRevision] = useState(0);
  const [accepting, setAccepting] = useState(false);
  const [quality, setQuality] = useState<Quality | null>(null);
  const [releases, setReleases] = useState<ReleaseSummary[]>([]);
  const [selectedRuns, setSelectedRuns] = useState<string[]>([]);
  const [releaseError, setReleaseError] = useState('');
  const [releaseDetail, setReleaseDetail] = useState<ReleaseDetail | null>(null);
  const [releaseDetailError, setReleaseDetailError] = useState('');
  const [creatingRelease, setCreatingRelease] = useState(false);
  const [collectingCache, setCollectingCache] = useState(false);
  const [cacheError, setCacheError] = useState('');
  const [preview, setPreview] = useState<Preview>({ running: false });
  const [previewBusy, setPreviewBusy] = useState(false);
  const [previewError, setPreviewError] = useState('');
  const acceptance = useRef<AbortController | null>(null);

  useEffect(() => {
    const controller = new AbortController();
    setListError('');
    void api<{ items: RunSummary[] }>(base, undefined, undefined, controller.signal).then(page => {
      if (controller.signal.aborted) return;
      setRuns(page.items);
    }).catch(cause => { if (!controller.signal.aborted) setListError(cause.message); });
    return () => controller.abort();
  }, [base, viewRevision]);

  useEffect(() => {
    const controller = new AbortController();
    void Promise.all([
      api<Quality>(qualityBase, undefined, undefined, controller.signal),
      api<{ items: ReleaseSummary[] }>(releaseBase, undefined, undefined, controller.signal),
    ]).then(([nextQuality, page]) => {
      if (controller.signal.aborted) return;
      setQuality(nextQuality);
      setReleases(page.items);
    }).catch(cause => {
      if (!controller.signal.aborted) setReleaseError(cause instanceof Error ? cause.message : '读取发布质量失败。');
    });
    return () => controller.abort();
  }, [qualityBase, releaseBase, viewRevision]);

  useEffect(() => {
    if (!runId && runs?.[0]) setRunId(runs[0].id);
  }, [runId, runs, setRunId]);

  useEffect(() => {
    if (!runId) return;
    const currentSucceeded = runs?.find(row => row.id === runId && row.status === 'SUCCEEDED');
    const candidate = currentSucceeded?.id ?? runs?.find(row => row.status === 'SUCCEEDED')?.id;
    if (candidate) setSelectedRuns(current => current.length ? current : [candidate]);
  }, [runId, runs]);

  const run = runs?.find(item => item.id === runId);
  const available = !!run;
  useEffect(() => {
    if (!available) return;
    const controller = new AbortController();
    setDeliveryError('');
    void api<Delivery>(base + '/' + encodeURIComponent(runId) + '/delivery',
      undefined, undefined, controller.signal).then(record => {
      if (controller.signal.aborted) return;
      setDelivery({ runId, revision: viewRevision, record });
      if (record.status === 'ACCEPTED') setAcceptError('');
    }).catch(cause => { if (!controller.signal.aborted) setDeliveryError(cause.message); });
    return () => {
      controller.abort();
      acceptance.current?.abort(); acceptance.current = null;
    };
  }, [base, runId, available, viewRevision]);

  useEffect(() => {
    if (!runId) return;
    const controller = new AbortController();
    setPreview({ running: false });
    setPreviewError('');
    void api<Preview>(
      base + '/' + encodeURIComponent(runId) + '/preview',
      undefined, undefined, controller.signal,
    ).then(value => {
      if (!controller.signal.aborted) setPreview(value);
    }).catch(() => undefined);
    return () => controller.abort();
  }, [base, runId]);

  const record = run && delivery?.runId === runId && delivery.revision === viewRevision ? delivery.record : null;
  const manifest = record?.manifest;
  const path = base + '/' + encodeURIComponent(runId);
  const canAccept = record?.status === 'AWAITING_ACCEPTANCE' && !project.archived_at && !record.acceptance_block;
  const error = deliveryError || acceptError || listError;
  const packageFile = manifest?.artifacts.find(item => item.deliverable_id === 'package');
  const download = (artifact: Artifact) => {
    const id = artifact.id ?? artifact.source_artifact_id;
    return id ? '/api/v1' + path + '/artifacts/' + encodeURIComponent(id) + '?download=true' : '#';
  };
  const archiveDownload = '/api/v1' + path + '/delivery/archive';
  const releaseArchiveDownload = record?.release
    ? '/api/v1' + releaseBase + '/' + encodeURIComponent(record.release.id) + '/archive'
    : '';
  const agentLabel = (status: AgentVerification['status']) =>
    status === 'PASSED' ? '通过' : status === 'FAILED' ? '未通过' : '执行失败';
  const routeLabel = (route: string) => ({
    PASSED: '两套测试一致通过',
    SELF_TEST_DEFECT: '自带测试有缺陷，独立测试通过',
    TEST_DEFECT: '独立测试有缺陷，自带测试通过',
    IMPLEMENTATION_DEFECT: '两套测试均失败，疑似实现缺陷',
    AGENT_ERROR: '独立验证未完成',
  } as Record<string, string>)[route] ?? route;
  const originLabel = (origin?: VerificationCase['origin']) =>
    origin === 'AGENT' ? '独立验证代理' : origin === 'COLD' ? '交付包冷复验'
      : origin === 'HOST' ? '主验证（宿主）' : '自带测试';
  const verification = record?.verification ?? [];
  const primaryVerification = verification.filter(item => item.origin !== 'COLD');
  const coldVerification = verification.filter(item => item.origin === 'COLD');
  function verificationList(items: VerificationCase[]) {
    return <ul className="execution-list">{items.map(item =>
      <li key={(item.origin ?? 'HOST') + ':' + item.case_id}>
        <span><small data-tone={item.status === 'PASS' ? 'ok' : 'bad'}>
          {item.status === 'PASS' ? 'PASS' : item.status === 'NOT_RUN' ? '未执行' : 'FAIL'}</small> · <code>{item.case_id}</code></span>
        <small>{originLabel(item.origin)} · {item.exit_code === null ? '无退出码' : '退出码 ' + item.exit_code}
          {item.duration_ms !== null ? ' · ' + item.duration_ms + ' ms' : ''}</small>
        {!!(item.stdout_tail || item.stderr_tail) && <details><summary>{item.status === 'PASS' ? '输出尾部' : '失败输出'}</summary>
          {item.stderr_tail && <pre><code>{item.stderr_tail}</code></pre>}
          {item.stdout_tail && <pre><code>{item.stdout_tail}</code></pre>}
        </details>}
        {item.evidence?.browser_version && <small>浏览器版本 <code>{item.evidence.browser_version}</code></small>}
        {item.evidence?.failure && <details><summary>结构化浏览器失败证据</summary>
          <pre><code>{JSON.stringify(item.evidence.failure, null, 2)}</code></pre>
          {!!item.evidence.affected_paths?.length && <small>影响路径：
            {item.evidence.affected_paths.map(path => <code key={path}>{path}</code>)}</small>}
          {!!item.evidence.console_errors?.length && <pre><code>{item.evidence.console_errors.join('\n')}</code></pre>}
          {!!item.evidence.external_requests?.length && <pre><code>{item.evidence.external_requests.join('\n')}</code></pre>}
        </details>}
      </li>)}</ul>;
  }
  function artifactLabel(artifact: Artifact) {
    if (artifact.id === packageFile?.id) return artifact.path?.endsWith('.zip') ? '软件包（ZIP）' : '软件包';
    if (manifest?.checks.some(check => check.evidence_id === artifact.id)) return '验证报告';
    return manifest?.source_snapshot?.find(source => source.id === artifact.id)?.name ?? artifact.deliverable_id;
  }

  function resetAcceptance() {
    acceptance.current?.abort();
    acceptance.current = null;
    setAccepting(false);
    setAcceptError('');
  }

  async function accept() {
    if (!canAccept || !record?.manifest_hash || acceptance.current) return;
    const controller = new AbortController();
    acceptance.current = controller;
    setAccepting(true); setAcceptError('');
    try {
      const result = await api<Delivery>(path + '/delivery/accept', { manifest_hash: record.manifest_hash },
        undefined, controller.signal);
      if (!controller.signal.aborted) setDelivery({ runId, revision: viewRevision, record: result });
    } catch (cause) {
      if (!controller.signal.aborted) {
        setAcceptError(cause instanceof Error ? cause.message : '验收未完成');
        setViewRevision(value => value + 1);
      }
    } finally {
      if (acceptance.current === controller) acceptance.current = null;
      if (!controller.signal.aborted) setAccepting(false);
    }
  }

  async function createRelease() {
    const succeeded = selectedRuns.filter(id => runs?.find(run => run.id === id)?.status === 'SUCCEEDED');
    if (!succeeded.length || creatingRelease) return;
    setCreatingRelease(true); setReleaseError('');
    try {
      await api(releaseBase, { name: project.name, source_run_ids: succeeded }, crypto.randomUUID());
      setViewRevision(value => value + 1);
    } catch (cause) {
      setReleaseError(cause instanceof Error ? cause.message : '正式发布未完成');
    } finally {
      setCreatingRelease(false);
    }
  }

  async function collectCache() {
    if (collectingCache) return;
    setCollectingCache(true);
    setCacheError('');
    try {
      await api(cacheBase, {});
      setViewRevision(value => value + 1);
    } catch (cause) {
      setCacheError(cause instanceof Error ? cause.message : '执行缓存回收失败');
    } finally {
      setCollectingCache(false);
    }
  }

  async function startPreview() {
    if (!runId || previewBusy) return;
    setPreviewBusy(true);
    setPreviewError('');
    try {
      setPreview(await api<Preview>(
        path + '/preview', {},
      ));
    } catch (cause) {
      setPreviewError(cause instanceof Error ? cause.message : '本地预览启动失败');
    } finally {
      setPreviewBusy(false);
    }
  }

  async function stopPreview() {
    if (!runId || previewBusy) return;
    setPreviewBusy(true);
    setPreviewError('');
    try {
      setPreview(await api<Preview>(
        path + '/preview', undefined, undefined, undefined, 'DELETE',
      ));
    } catch (cause) {
      setPreviewError(cause instanceof Error ? cause.message : '本地预览停止失败');
    } finally {
      setPreviewBusy(false);
    }
  }

  async function showRelease(id: string) {
    setReleaseDetailError('');
    try {
      setReleaseDetail(await api<ReleaseDetail>(
        releaseBase + '/' + encodeURIComponent(id),
      ));
    } catch (cause) {
      setReleaseDetailError(cause instanceof Error ? cause.message : '读取发布来源失败');
    }
  }

  function toggleReleaseRun(id: string) {
    setSelectedRuns(current => current.includes(id) ? current.filter(item => item !== id) : [...current, id]);
  }
  const releasableSelection = selectedRuns.filter(
    id => runs?.find(run => run.id === id)?.status === 'SUCCEEDED',
  );

  const acceptanceSections = record?.acceptance || record?.repair_tasks?.length ? <>
    {record.acceptance && <section className="execution-section"><h2>五层验收</h2>
      <p role="status" data-tone={acceptanceTone(record.acceptance)}>{acceptanceHeadline(record.acceptance)}</p>
      <ul className="execution-list">{record.acceptance.layers.map(layer => <li key={layer.id}>
        <span><code>{layer.id}</code> {layer.title ?? ''}</span>
        <small data-tone={layerTone(layer.status)}>{layerStatusText(layer.status)}{layerFailureText(layer)}</small>
      </li>)}</ul>
    </section>}
    {!!record.repair_tasks?.length && <section className="execution-section"><h2>自动修复任务</h2>
      <ul className="execution-list">{record.repair_tasks.map(task => <li key={task.task_id}>
        <span><code>{task.task_id}</code> · {task.layer} · {repairTaskTarget(task)}</span>
        <small data-tone={repairTaskTone(task.status)}>{task.status}{task.code ? ' · ' + task.code : ''}</small>
        <small>{task.reason}</small>
      </li>)}</ul>
    </section>}
  </> : null;

  return <main className="execution-workspace execution-main execution-delivery" aria-labelledby="delivery-title">
    <header className="execution-row execution-page-heading">
      <h1 id="delivery-title">软件交付</h1>
      <div className="execution-actions">
        <button type="button" onClick={() => { resetAcceptance(); setViewRevision(value => value + 1); }}>刷新结果</button>
        <button type="button" onClick={openExecution}>查看工程执行</button>
      </div>
    </header>
    {error && <p role="alert">{error}</p>}
    {quality && <section className="execution-section" aria-labelledby="release-quality-title">
      <h2 id="release-quality-title">发布质量</h2>
      <dl className="execution-delivery-stages">
        <div><dt>规划修订</dt><dd>{quality.planning.revisions} 个 · 增量 {quality.planning.incremental_revisions}</dd></div>
        <div><dt>执行运行</dt><dd>{quality.execution.succeeded} / {quality.execution.runs} 成功 · 自动修复 {quality.execution.automatic_repairs}</dd></div>
        <div><dt>节点复用</dt><dd>{quality.reuse.reused_nodes} / {quality.reuse.computed_nodes} · 命中率 {(quality.reuse.cache_hit_rate * 100).toFixed(0)}%</dd></div>
        <div><dt>验证结果复用</dt><dd>{quality.verification.cache.hits} 次命中 · {quality.verification.cache.misses} 次执行 ·
          命中率 {(quality.verification.cache.hit_rate * 100).toFixed(0)}%</dd></div>
        <div><dt>验证与发布</dt><dd>首验通过率 {(quality.verification.first_pass_rate * 100).toFixed(0)}% · {quality.verification.cases.PASS ?? 0} 项通过 · {quality.delivery.delivered} 个正式发布</dd></div>
        <div><dt>执行缓存</dt><dd>{quality.reuse.cache_entries} 条索引 · {quality.reuse.cache_objects} 个对象 ·
          {(quality.reuse.cache_bytes / 1024).toFixed(1)} KiB</dd></div>
      </dl>
      <p>模型调用 {quality.execution.model_calls} 次 · {quality.execution.tokens.toLocaleString('zh-CN')} token
        {!!quality.execution.budget_soft_exceeded && <> · 软预算超限 {quality.execution.budget_soft_exceeded} 次</>}
        {!!quality.execution.budget_recovered_tokens && <> · 重试回收 {quality.execution.budget_recovered_tokens.toLocaleString('zh-CN')} token</>}
        {!!quality.execution.unknown_reserved_tokens && <> · 未知用量保守保留 {quality.execution.unknown_reserved_tokens.toLocaleString('zh-CN')} token</>}</p>
      <p>模板绑定 {quality.templates?.bindings ?? 0} 个
        {quality.templates?.references.map(reference =>
          <span key={reference.template_id + reference.version}> ·
            <code>{reference.template_id}@{reference.version}</code>（{reference.bindings}）</span>)}</p>
      <p>模板文件：宿主 {quality.templates?.host_files ?? 0} · 只读基线 {quality.templates?.baseline_files ?? 0}
        · 模型 {quality.templates?.model_artifacts ?? 0} · 宿主渲染文档 {quality.templates?.rendered_documents ?? 0}</p>
      <button type="button" disabled={collectingCache || !!project.archived_at} onClick={() => void collectCache()}>
        {collectingCache ? '正在回收执行缓存…' : '回收未引用执行缓存'}</button>
      {cacheError && <p role="alert">{cacheError}</p>}
      <p>{[
        quality.tags.fixture && '本地替身已使用',
        quality.tags.real_model && '真实模型已使用',
        quality.tags.verified && '存在宿主验证证据',
        quality.tags.delivered && '存在 DELIVERED 发布',
      ].filter(Boolean).join(' · ') || '暂无执行证据'}</p>
      <details>
        <summary>组合已验证运行并创建正式发布</summary>
        {!!runs?.length && <ul className="execution-list">{runs.map(row => <li key={row.id}>
          <label className="execution-check">
            <input type="checkbox" checked={selectedRuns.includes(row.id)} disabled={row.status !== 'SUCCEEDED'}
              onChange={() => { if (row.status === 'SUCCEEDED') toggleReleaseRun(row.id); }} />
            {formatTime(row.created_at)} · {runStatus(row.status)}
          </label>
          <small><code>{row.id}</code></small>
        </li>)}</ul>}
        <button className="primary" type="button" disabled={!releasableSelection.length || creatingRelease}
          onClick={() => void createRelease()}>{creatingRelease ? '正在生成发布…' : '生成不可变 Release'}</button>
        <p><small>发布只读取已登记证据，不会包含 manual_scratch 中的人工文件。</small></p>
      </details>
      {!!releases.length && <ul className="execution-list">{releases.map(item => <li key={item.id}>
        <a href={'/api/v1' + releaseBase + '/' + encodeURIComponent(item.id) + '/archive'}>
          {item.name || '正式发布'} · {item.artifact_count} 个文件
        </a>
        <small>{formatTime(item.created_at)} · <code>{item.manifest_hash}</code></small>
        <button type="button" onClick={() => void showRelease(item.id)}>查看来源与文档渲染</button>
      </li>)}</ul>}
      {releaseDetailError && <p role="alert">{releaseDetailError}</p>}
      {releaseDetail && <div className="execution-release-source">
        <h3>发布来源 · <code>{releaseDetail.id.slice(0, 8)}</code></h3>
        <dl className="execution-meta">
          <dt>Manifest SHA-256</dt><dd><code>{releaseDetail.manifest_hash}</code></dd>
          <dt>最终 ZIP SHA-256</dt><dd><code>{releaseDetail.archive_sha256}</code></dd>
          <dt>交付策略</dt><dd><code>{releaseDetail.manifest.delivery?.profile_id ?? '未记录'}</code></dd>
          <dt>入口 / 可运行目录</dt><dd><code>{releaseDetail.manifest.delivery?.entry_path ?? '未记录'}</code>
            {' · '}<code>{releaseDetail.manifest.delivery?.runnable_root ?? '.'}</code></dd>
          <dt>来源 Runs</dt><dd>{releaseDetail.manifest.source_runs?.map(item => <div key={item.run_id}>
            <code>{item.run_id}</code></div>) ?? <span>未记录</span>}</dd>
          <dt>验证统计</dt><dd>{releaseDetail.manifest.tests?.passed ?? 0} 通过 ·
            {releaseDetail.manifest.tests?.failed ?? 0} 失败 ·
            {releaseDetail.manifest.tests?.cold_passed ?? 0} 项冷复验通过</dd>
          <dt>渲染规则</dt><dd><code>{releaseDetail.manifest.document_binding?.render_rule_version ?? '未记录'}</code></dd>
          <dt>模板引用</dt><dd>{releaseDetail.manifest.template_refs?.length
            ? releaseDetail.manifest.template_refs.map(item => <div key={item.template_id + item.version}>
              <code>{item.template_id}@{item.version}</code> · <code>{item.manifest_hash}</code>
            </div>) : '未使用模板'}</dd>
        </dl>
        {releaseDetail.manifest.rendered_artifacts?.length
          ? <details><summary>最终文档渲染 · {releaseDetail.manifest.rendered_artifacts.length} 个</summary>
            <ul className="execution-list">{releaseDetail.manifest.rendered_artifacts.map(item => <li key={item.path}>
              <strong>{item.path}</strong>
              <small>源文档 SHA-256 <code>{item.source_sha256}</code></small>
              <small>渲染文档 SHA-256 <code>{item.rendered_sha256}</code></small>
              <small>绑定 Manifest <code>{item.manifest_hash}</code></small>
            </li>)}</ul>
          </details>
          : <p>此发布没有需要替换占位符的最终文档。</p>}
        {!!releaseDetail.manifest.rendered_documents?.length &&
          <details><summary>宿主文档模板 · {releaseDetail.manifest.rendered_documents.length} 个</summary>
            <ul className="execution-list">{releaseDetail.manifest.rendered_documents.map(item => <li key={item.path}>
              <strong>{item.path}</strong>
              <small>模板源 SHA-256 <code>{item.source_sha256}</code></small>
              <small>最终文档 SHA-256 <code>{item.rendered_sha256}</code></small>
              <small>渲染规则 <code>{item.render_rule_version}</code></small>
            </li>)}</ul>
          </details>}
        {!!releaseDetail.manifest.generated_files?.length &&
          <details><summary>宿主生成的交付文件 · {releaseDetail.manifest.generated_files.length} 个</summary>
            <ul className="execution-list">{releaseDetail.manifest.generated_files.map(item => <li key={item.path}>
              <strong>{item.path}</strong>
              <small>SHA-256 <code>{item.sha256}</code> · {item.size_bytes.toLocaleString('zh-CN')} B</small>
              <small>规则 <code>{item.render_rule_version}</code></small>
            </li>)}</ul>
          </details>}
      </div>}
    </section>}
    {releaseError && <p role="alert">{releaseError}</p>}
    {!runs && !error && <p role="status">正在读取运行记录…</p>}
    {runs?.length === 0 && <div className="execution-empty"><h2>还没有工程运行</h2>
      <p>完成实际构建并生成交付清单后，产物会显示在这里。</p></div>}
    {!!runs?.length && <label className="execution-run-picker">工程运行
      <select value={runId} onChange={event => {
        resetAcceptance(); setDelivery(null); setDeliveryError(''); setRunId(event.target.value);
      }}>
        {runId && !run && <option value={runId} disabled>当前选择不在原生运行列表</option>}
        {runs.map(row => <option key={row.id} value={row.id}>{formatTime(row.created_at)} · {runStatus(row.status)}</option>)}
      </select>
    </label>}
    {runs?.length && runId && !run ? <p role="status">这个 Run 暂无可查看的原生交付。请选择已有工程运行。</p> : null}
    {run && !record && !deliveryError && <p role="status">正在读取交付状态…</p>}
    {record?.status === 'NOT_DELIVERED' && ((record.artifacts?.length || record.release) ? <div className="execution-delivery-body">
      <div className="execution-delivery-result">
        <div><p role="status" data-tone={record.release ? 'ok' : undefined}>
          {record.release ? '已正式交付' : '本次运行'}{run ? ' · ' + runStatus(run.status) : ''}</p>
          <h2>{project.name} · {record.release ? '最终交付包' : '运行产物'}</h2>
          <p>{record.release
            ? <>自动发布已冻结 {record.release.artifact_count} 个来源完整的文件，可下载最终 ZIP 并启动只读预览。</>
            : <>{(record.artifacts?.length ?? 0)} 个产物已登记，可直接下载。</>}</p>
        </div>
        <div className="execution-actions">
          {record.release && <a className="execution-download" href={releaseArchiveDownload}>下载最终交付包（ZIP）</a>}
          {preview.running
            ? <a href={preview.url} target="_blank" rel="noreferrer">打开本地预览</a>
            : <button type="button" disabled={previewBusy} onClick={() => void startPreview()}>
              {previewBusy ? '正在启动预览…' : '启动本地预览'}</button>}
          {preview.running && <button type="button" disabled={previewBusy} onClick={() => void stopPreview()}>
            {previewBusy ? '正在停止预览…' : '停止预览'}</button>}
          <button type="button" onClick={openExecution}>查看运行详情</button>
        </div>
      </div>
      {previewError && <p role="alert">{previewError}</p>}
      {record.delivery_stages && <dl className="execution-delivery-stages">
        {record.delivery_stages.map(stage => <div key={stage.stage}>
          <dt>{{ EXECUTION_SUCCEEDED: '执行成功', ARTIFACTS_MATERIALIZED: '产物已物化',
            VERIFICATION_PASSED: '真实验证通过', DELIVERED: '正式交付' }[stage.stage]}</dt>
          <dd data-tone={stage.passed ? 'ok' : 'bad'}>{stage.passed ? '已通过' : '未完成'}</dd>
        </div>)}
      </dl>}
      <section className="execution-section"><h2>产物文件</h2>
        <ul className="execution-list">{(record.artifacts ?? []).map(item => <li key={item.id}>
          <a href={download(item)}>{item.deliverable_id}</a>
          <small>{item.node_id} · {item.size_bytes.toLocaleString('zh-CN')} B · <code>{item.sha256.slice(0, 12)}</code></small>
        </li>)}</ul>
      </section>
      {record.assembly && <section className="execution-section"><h2>组装结果</h2>
        <p role="status" data-tone={record.assembly.status === 'PASSED' ? 'ok' : 'bad'}>
          {record.assembly.status === 'PASSED'
            ? <>按目标路径组装 {record.assembly.files.length} 个文件，命名与结构检查通过。</>
            : record.assembly.issues.length
              ? <>组装未通过，{record.assembly.issues.length} 个路径问题阻止交付。</>
              : <>组装完成，但{record.verification_agent ? '独立验证' : '验证'}未通过，暂不可交付。</>}
        </p>
        {!!record.assembly.issues.length && <ul className="execution-list">{record.assembly.issues.map((issue, index) => <li key={issue.code + ':' + index}>
          <code>{issue.code}</code>{issue.target_path && <> · <code>{issue.target_path}</code></>}
          <small>{issue.message ?? [issue.node_id, issue.deliverable_id].filter(Boolean).join(' / ')}</small>
        </li>)}</ul>}
        <ul className="execution-list">{record.assembly.files.map(file => <li key={file.target_path}>
          <code>{file.target_path}</code>
          <small>{file.asset_origin === 'HOST_TEMPLATE'
            ? '宿主模板' + (file.template_ref ? ' · ' + file.template_ref : '')
            : file.node_id ?? '模型产物'} · {file.size_bytes.toLocaleString('zh-CN')} B
            {file.role === 'TEST' ? (file.self_authored ? ' · 实现者自测' : ' · 独立测试') : ''}
            {file.inferred ? ' · 路径由宿主推断' : ''}</small>
        </li>)}</ul>
        {!!record.release?.generated_files.length && <p>
          宿主生成的交付文件：{record.release.generated_files.map(file =>
            <code key={file.path}>{file.path}</code>).reduce((left, right) => <>{left} · {right}</>)}
        </p>}
        {record.assembly.status === 'PASSED' && (record.assembly.archive || record.release)
          ? <a className="execution-download" href={record.release ? releaseArchiveDownload : archiveDownload}>
            {record.release ? '下载最终交付包（ZIP）' : '下载组装包（ZIP）'}</a>
          : <p><small>验证未通过时不提供组装包下载。</small></p>}
      </section>}
      {!!(record.verification?.length || record.verification_agent) && <section className="execution-section"><h2>验证结果</h2>
        {record.verification_agent && <div>
          <p role="status" data-tone={record.verification_agent.status === 'PASSED' ? 'ok' : 'bad'}>
            独立验证代理：{agentLabel(record.verification_agent.status)}
            {record.verification_agent.route ? ' · ' + routeLabel(record.verification_agent.route) : ''}
            {record.verification_agent.status === 'ERROR' ? ' · ' + record.verification_agent.message : ''}
          </p>
          {!!record.verification_agent.files.length && <ul className="execution-list">
            {record.verification_agent.files.map(file => <li key={file.path}>
              <code>{file.path}</code>
              <small>{file.size_bytes.toLocaleString('zh-CN')} B · <code>{file.sha256.slice(0, 12)}</code></small>
            </li>)}
          </ul>}
        </div>}
        {!!primaryVerification.length && <>
          <h3>主验证 · {primaryVerification.length} 项</h3>
          {verificationList(primaryVerification)}
        </>}
        {!!coldVerification.length && <>
          <h3>交付包冷复验 · {coldVerification.length} 项</h3>
          {verificationList(coldVerification)}
        </>}
      </section>}
      {acceptanceSections}
    </div> : <div className="execution-empty">
      <h2>{record.reason === 'ARTIFACT_INTEGRITY_FAILED' ? '交付产物完整性检查失败' : '尚无交付产物'}</h2>
      <p role="status">{record.reason === 'ARTIFACT_INTEGRITY_FAILED' ? '交付文件缺失或摘要已变化。'
        : <>本次运行{run ? ' · ' + runStatus(run.status) : ''}{record.reason && <> · <code>{record.reason}</code></>}</>}</p>
      <button type="button" onClick={openExecution}>查看运行详情</button></div>)}
    {!!manifest && <div className="execution-delivery-body">
      <div className="execution-delivery-result">
        <div><p role="status" data-tone={record?.status === 'ACCEPTED' ? 'ok' : undefined}>
          {record?.status === 'ACCEPTED' ? '已验收' : record?.acceptance_block ? '历史交付记录 · 当前不可验收' : '构建通过，等待验收'}</p>
          {record?.acceptance_block && <p>{record.acceptance_block.message}</p>}
          <h2>{project.name}{packageFile ? ' · ' + artifactLabel(packageFile) : ' · 交付清单'}</h2>
          <p>{manifest.build_profile} · {manifest.build_environment}</p>
        </div>
        <div className="execution-actions">
          {packageFile && <a className="execution-download" href={download(packageFile)}>下载软件包</a>}
          {canAccept && <button className="primary" type="button" disabled={accepting} onClick={() => void accept()}>
            {accepting ? '正在验收…' : '验收此版本产物'}</button>}
        </div>
      </div>
      <dl className="execution-delivery-stages">
        <div><dt>执行</dt><dd data-tone={statusTone(run?.status)}>{runStatus(run?.status ?? '')}</dd></div>
        <div><dt>验证</dt><dd>{manifest.checks.filter(check => check.status === 'PASS').length} / {manifest.checks.length} 用例通过</dd></div>
        <div><dt>构建与产物</dt><dd>构建完成 · {manifest.artifacts.length} 项已登记</dd></div>
        <div><dt>交付验收</dt><dd>{record?.accepted_at ? formatTime(record.accepted_at)
          : record?.acceptance_block ? '当前不可验收' : '等待验收'}</dd></div>
      </dl>
      {acceptanceSections}
      <section className="execution-section"><h2>交付文件</h2>
      <ul className="execution-list">{manifest.artifacts.map(artifact => <li key={artifact.id}>
        <a href={download(artifact)}>{artifactLabel(artifact)}</a>
        <small>{artifact.size_bytes.toLocaleString('zh-CN')} B</small>
      </li>)}</ul>
      </section>
      <section className="execution-section"><h2>需求验证</h2>
      <ul className="execution-list">{manifest.coverage.map(row => <li key={row.requirement_id}>
        <code>{row.requirement_id}</code> · {row.status === 'PASS' ? '用例通过' : '未验证'}
        {row.checks.length ? ' · ' + row.checks.join('、') : ''}
      </li>)}</ul>
      </section>
      <details className="execution-section"><summary>运行与复测命令</summary>
        {manifest.reproduction_commands.map(command => <pre key={command}><code>{command}</code></pre>)}
        {manifest.known_limitations?.map(item => <p key={item}>{item}</p>)}
      </details>
      <details className="execution-section"><summary>来源与交付证据</summary>
        <dl className="execution-meta">
          <dt>来源 Run</dt><dd><code>{runId}</code></dd>
          <dt>冻结计划</dt><dd><code>{manifest.source?.plan_revision_id ?? run?.plan_revision_id}</code></dd>
          <dt>生成时间</dt><dd>{formatTime(manifest.generated_at)}</dd>
          <dt>清单 SHA-256</dt><dd><code>{record?.manifest_hash}</code></dd>
          <dt>模板引用</dt><dd>{manifest.template_refs?.length
            ? manifest.template_refs.map(item => <div key={item.template_id + item.version}>
              <code>{item.template_id}@{item.version}</code>
            </div>) : '未使用模板'}</dd>
        </dl>
        {!!manifest.checks.length && <ul className="execution-list">{manifest.checks.map(check => {
          const evidence = manifest.artifacts.find(item => item.id === check.evidence_id);
          return <li key={check.case_id}><code>{check.case_id}</code> · {check.status}
            {evidence && <> · <a href={download(evidence)}>验证回执</a></>}</li>;
        })}</ul>}
        <ul className="execution-list">{manifest.artifacts.map(artifact =>
          <li key={artifact.id}>{artifact.path ?? artifact.deliverable_id}<small><code>{artifact.sha256}</code></small></li>)}</ul>
        {Object.entries(manifest.package_contents ?? {}).map(([name, item]) =>
          <p key={name}><code>{name}</code> · {item.size_bytes.toLocaleString('zh-CN')} B · <code>{item.sha256}</code></p>)}
      </details>
    </div>}
  </main>;
}
