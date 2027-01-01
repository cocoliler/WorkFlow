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
  acceptance?: AcceptanceReport | null;
  repair_tasks?: RepairTask[];
};
type AcceptanceLayer = { id: string; title?: string; status: string; failures?: { code: string; message: string }[] };
type AcceptanceReport = { status: string; layers: AcceptanceLayer[]; failed_layer?: string | null };
type RepairTask = {
  task_id: string; attempt: number; layer: string; node_id: string | null; module: string | null;
  status: string; code: string | null; reason: string;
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
  const [runId, setRunId] = useRunSelection();
  const [runs, setRuns] = useState<RunSummary[] | null>(null);
  const [delivery, setDelivery] = useState<{ runId: string; revision: number; record: Delivery } | null>(null);
  const [listError, setListError] = useState('');
  const [deliveryError, setDeliveryError] = useState('');
  const [acceptError, setAcceptError] = useState('');
  const [viewRevision, setViewRevision] = useState(0);
  const [accepting, setAccepting] = useState(false);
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
    if (!runId && runs?.[0]) setRunId(runs[0].id);
  }, [runId, runs, setRunId]);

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

  return <main className="execution-workspace execution-main execution-delivery" aria-labelledby="delivery-title">
    <header className="execution-row execution-page-heading">
      <h1 id="delivery-title">软件交付</h1>
      <div className="execution-actions">
        <button type="button" onClick={() => { resetAcceptance(); setViewRevision(value => value + 1); }}>刷新结果</button>
        <button type="button" onClick={openExecution}>查看工程执行</button>
      </div>
    </header>
    {error && <p role="alert">{error}</p>}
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
      {record.acceptance && <section className="execution-section"><h2>五层验收</h2>
        <p role="status" data-tone={record.acceptance.status === 'PASSED' ? 'ok' : 'bad'}>
          {record.acceptance.status === 'PASSED' ? '五层验收通过（L1 文件语法 → L5 浏览器流程）'
            : '验收未通过' + (record.acceptance.failed_layer ? ' · 失败层级 ' + record.acceptance.failed_layer : '')}
        </p>
        <ul className="execution-list">{record.acceptance.layers.map(layer => <li key={layer.id}>
          <span><code>{layer.id}</code> {layer.title ?? ''}</span>
          <small data-tone={layer.status === 'PASS' ? 'ok' : layer.status === 'N/A' || layer.status === 'SKIPPED' ? undefined : 'bad'}>
            {layer.status === 'N/A' ? '不适用' : layer.status === 'SKIPPED' ? '已跳过' : layer.status}
            {layer.failures?.length ? ' · ' + layer.failures.map(item => item.code).join('、') : ''}
          </small>
        </li>)}</ul>
      </section>}
      {!!record.repair_tasks?.length && <section className="execution-section"><h2>自动修复任务</h2>
        <ul className="execution-list">{record.repair_tasks.map(task => <li key={task.task_id}>
          <span><code>{task.task_id}</code> · {task.layer} · {task.module ?? task.node_id ?? '全局'}</span>
          <small data-tone={task.status === 'RESOLVED' ? 'ok' : task.status === 'FAILED' ? 'bad' : undefined}>
            {task.status} {task.code ? ' · ' + task.code : ''}
          </small>
          <small>{task.reason}</small>
        </li>)}</ul>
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
