import { useEffect, useRef, useState } from 'react';
import { api } from '../apiClient';
import { useProject } from '../ProjectContext';
import { formatTime, statusTone } from '../observation/runModel';
import { runStatus, type RunSummary } from './RunActivity';
import { useRunSelection } from './runSelection';
import './execution.css';

type Artifact = { id: string; node_id: string; deliverable_id: string; path?: string; sha256: string; size_bytes: number };
type Manifest = {
  build_profile: string; build_environment: string; generated_at: string; artifacts: Artifact[];
  source?: { plan_revision_id: string }; package_contents?: Record<string, { sha256: string; size_bytes: number }>;
  source_snapshot?: { id: string; name: string }[];
  known_limitations?: string[];
  checks: { case_id: string; status: string; node_id: string; evidence_id: string }[];
  coverage: { requirement_id: string; status: string; checks: string[] }[];
  reproduction_commands: string[];
};
type Delivery = {
  status: 'NOT_DELIVERED' | 'AWAITING_ACCEPTANCE' | 'ACCEPTED'; reason?: string | null;
  manifest: Manifest | null; manifest_hash: string | null; accepted_at: string | null;
  acceptance_block?: { code: string; message: string };
  artifacts?: Artifact[];
  assembly?: Assembly | null;
  verification?: VerificationCase[];
  verification_agent?: AgentVerification | null;
  delivery_stages?: { stage: 'EXECUTION_SUCCEEDED' | 'ARTIFACTS_MATERIALIZED' | 'VERIFICATION_PASSED' | 'DELIVERED'; passed: boolean }[];
};
type Quality = {
  planning: { revisions: number; incremental_revisions: number };
  execution: { runs: number; succeeded: number; failed: number; fixture_runs: number; real_runs: number; automatic_repairs: number };
  reuse: { computed_nodes: number; reused_nodes: number; cache_entries: number; cache_hit_rate: number };
  verification: { assemblies: number; assemblies_passed: number; first_pass_rate: number; cases: Record<string, number> };
  delivery: { releases: number; delivered: number };
  tags: { fixture: boolean; real_model: boolean; verified: boolean; delivered: boolean };
};
type ReleaseSummary = {
  id: string; status: 'DELIVERED'; manifest_hash: string; created_at: string; artifact_count: number; name: string | null;
};
type AssemblyFile = {
  node_id: string; deliverable_id: string; target_path: string; sha256: string; size_bytes: number; inferred?: boolean;
  role?: 'CODE' | 'TEST' | 'DOC' | 'DATA'; self_authored?: boolean;
};
type Assembly = {
  status: 'PASSED' | 'FAILED'; files: AssemblyFile[]; archive: string | null; archive_sha256: string | null;
  issues: { code: string; message?: string; node_id?: string; deliverable_id?: string; target_path?: string }[];
};
type VerificationCase = {
  case_id: string; status: 'PASS' | 'FAIL' | 'NOT_RUN'; exit_code: number | null; duration_ms: number | null;
  stdout_tail: string; stderr_tail: string; origin?: 'HOST' | 'AGENT' | 'COLD';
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
  const [creatingRelease, setCreatingRelease] = useState(false);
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

  const record = run && delivery?.runId === runId && delivery.revision === viewRevision ? delivery.record : null;
  const manifest = record?.manifest;
  const path = base + '/' + encodeURIComponent(runId);
  const canAccept = record?.status === 'AWAITING_ACCEPTANCE' && !project.archived_at && !record.acceptance_block;
  const error = deliveryError || acceptError || listError;
  const packageFile = manifest?.artifacts.find(item => item.deliverable_id === 'package');
  const download = (artifact: Artifact) => '/api/v1' + path + '/artifacts/' + encodeURIComponent(artifact.id) + '?download=true';
  const archiveDownload = '/api/v1' + path + '/delivery/archive';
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
    origin === 'AGENT' ? '独立测试' : origin === 'COLD' ? '交付包复验' : '自带测试';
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

  function toggleReleaseRun(id: string) {
    setSelectedRuns(current => current.includes(id) ? current.filter(item => item !== id) : [...current, id]);
  }
  const releasableSelection = selectedRuns.filter(
    id => runs?.find(run => run.id === id)?.status === 'SUCCEEDED',
  );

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
        <div><dt>验证与发布</dt><dd>首验通过率 {(quality.verification.first_pass_rate * 100).toFixed(0)}% · {quality.verification.cases.PASS ?? 0} 项通过 · {quality.delivery.delivered} 个正式发布</dd></div>
      </dl>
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
      </li>)}</ul>}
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
    {record?.status === 'NOT_DELIVERED' && (record.artifacts?.length ? <div className="execution-delivery-body">
      <div className="execution-delivery-result">
        <div><p role="status">本次运行{run ? ' · ' + runStatus(run.status) : ''}</p>
          <h2>{project.name} · 运行产物</h2>
          <p>{record.artifacts.length} 个产物已登记，可直接下载。</p>
        </div>
        <div className="execution-actions">
          <button type="button" onClick={openExecution}>查看运行详情</button>
        </div>
      </div>
      {record.delivery_stages && <dl className="execution-delivery-stages">
        {record.delivery_stages.map(stage => <div key={stage.stage}>
          <dt>{{ EXECUTION_SUCCEEDED: '执行成功', ARTIFACTS_MATERIALIZED: '产物已物化',
            VERIFICATION_PASSED: '真实验证通过', DELIVERED: '正式交付' }[stage.stage]}</dt>
          <dd data-tone={stage.passed ? 'ok' : 'bad'}>{stage.passed ? '已通过' : '未完成'}</dd>
        </div>)}
      </dl>}
      <section className="execution-section"><h2>产物文件</h2>
        <ul className="execution-list">{record.artifacts.map(item => <li key={item.id}>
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
          <small>{file.node_id} · {file.size_bytes.toLocaleString('zh-CN')} B
            {file.role === 'TEST' ? (file.self_authored ? ' · 实现者自测' : ' · 独立测试') : ''}
            {file.inferred ? ' · 路径由宿主推断' : ''}</small>
        </li>)}</ul>
        {record.assembly.status === 'PASSED' && record.assembly.archive
          ? <a className="execution-download" href={archiveDownload}>下载组装包（ZIP）</a>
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
        {!!record.verification?.length && <ul className="execution-list">{record.verification.map(item => <li key={(item.origin ?? 'HOST') + ':' + item.case_id}>
          <span><small data-tone={item.status === 'PASS' ? 'ok' : 'bad'}>
            {item.status === 'PASS' ? 'PASS' : item.status === 'NOT_RUN' ? '未执行' : 'FAIL'}</small> · <code>{item.case_id}</code></span>
          <small>{originLabel(item.origin)} · {item.exit_code === null ? '无退出码' : '退出码 ' + item.exit_code}
            {item.duration_ms !== null ? ' · ' + item.duration_ms + ' ms' : ''}</small>
          {!!(item.stdout_tail || item.stderr_tail) && <details><summary>{item.status === 'PASS' ? '输出尾部' : '失败输出'}</summary>
            {item.stderr_tail && <pre><code>{item.stderr_tail}</code></pre>}
            {item.stdout_tail && <pre><code>{item.stdout_tail}</code></pre>}
          </details>}
        </li>)}</ul>}
      </section>}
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
