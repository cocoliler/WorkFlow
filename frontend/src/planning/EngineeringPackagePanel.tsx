import { useEffect, useState } from 'react';
import { api } from '../apiClient';
import { useProject } from '../ProjectContext';
import { projectPath } from '../WorkspaceHeader';
import type { Derivation, LayeredValidation, SpecContent, Task } from './plan';
import type { Definition } from './workflow';

type HandoffStatus = 'AWAITING_EXECUTION_BINDING' | 'PREVIEW_ONLY' | 'BLOCKED';
type GraphProjection = { content_hash: string; definition: Definition };
type EngineeringContract = {
  schema_version: string; content_hash: string;
  definition: {
    architecture: string;
    conventions: { datetime_format: string; timezone: string; notes: string[] };
    data_models: { name: string; owner_package: string; description: string; fields: { name: string; type: string; description: string }[] }[];
    api_endpoints: { method: string; path: string; owner_package: string; description: string; request_fields: string[]; response_fields: string[] }[];
    status_enums: { name: string; owner_package: string; description: string; values: string[] }[];
    module_interfaces: { package_id: string; responsibility: string; exports: string[]; depends_on: string[] }[];
  };
};
type EngineeringPackage = {
  package_hash: string;
  content: {
    schema_version: string; project_id: string;
    source_spec: { revision_id: string; revision: number; content_hash: string; content: SpecContent;
      requirement_sources: Record<string, number[]> };
    frozen_plan: { revision_id: string; revision: number; content_hash: string; frozen_at: string };
    modules: { id: string; name: string; objective?: string; kind: string; task_ids: string[]; requirement_ids: string[];
      interfaces: string[]; inputs: { package_id: string; output_id: string }[]; outputs: Task['deliverables'] }[];
    tasks: Task[]; derivation: Derivation;
    blueprint: { basis: string; integration_strategy?: string; delivery_strategy?: string };
    engineering_contract?: EngineeringContract | null;
    engineering_workflow: GraphProjection | null;
    runtime_workflows: { flow_id: string; name: string; status: 'PROJECTED' | 'UNDECLARED' | 'INVALID'; workflow: GraphProjection | null;
      issues: { code: string; message: string }[] }[];
    capability_requirements: { engineering: { task_id: string; capability: string }[]; runtime: { capability: string; node_id: string }[] };
    validation: Pick<LayeredValidation, 'layers'> & { version: string };
    confirmed_assumption_ids: string[];
  };
  handoff: { status: HandoffStatus; registered: boolean; reasons: string[]; execution_ready: false; execution_preparation_path: string };
};

type ExecutionCompatibility = { plan_revision_id: string; package_hash: string; bound: boolean };

const statusLabels: Record<HandoffStatus, string> = {
  AWAITING_EXECUTION_BINDING: '等待执行能力绑定', PREVIEW_ONLY: '仅供预览', BLOCKED: '交付校验存在阻断项',
};
const reasonLabels: Record<string, string> = {
  TEST_PLAN: '此计划来自模拟运行。', STALE_SPEC: '来源规格已有新签收版本。', SUPERSEDED_PLAN: '已有更新的冻结计划。',
  ARCHIVED_PROJECT: '项目已归档。', VALIDATION_BLOCKED: '请检查交付包中的校验结果。',
};
const layerNames = { structure: '结构', engineering_semantics: '工程语义', engineering_contract: '工程契约', delivery: '交付就绪' };
const layerStatuses = { passed: '通过', warnings: '有警告', blocked: '阻断', pending: '待处理' };
const runtimeStatuses = { PROJECTED: '已生成运行期图', UNDECLARED: '未声明', INVALID: '声明无效' };

export function EngineeringPackagePanel({ route, locate, trace }: { route: string; locate(id: string): void; trace(id: string): void }) {
  const { projectId } = useProject();
  const [snapshot, setSnapshot] = useState<EngineeringPackage | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [refresh, setRefresh] = useState(0);
  const [execution, setExecution] = useState<ExecutionCompatibility | null>(null);
  const path = route + '/engineering-plan-package';
  useEffect(() => {
    const controller = new AbortController();
    setSnapshot(null); setError('');
    void api<EngineeringPackage>(path, undefined, undefined, controller.signal)
      .then(value => { if (!controller.signal.aborted) setSnapshot(value); })
      .catch(cause => { if (!controller.signal.aborted) setError(cause.message); });
    return () => controller.abort();
  }, [path, refresh]);

  const registeredHash = snapshot?.handoff.registered && snapshot.handoff.status === 'AWAITING_EXECUTION_BINDING'
    ? snapshot.package_hash : null;
  const planId = snapshot?.content.frozen_plan.revision_id;
  useEffect(() => {
    if (!registeredHash || !planId) return;
    const controller = new AbortController();
    void api<ExecutionCompatibility>(route + '/execution-compatibility', undefined, undefined, controller.signal)
      .then(value => {
        if (!controller.signal.aborted && value.plan_revision_id === planId && value.package_hash === registeredHash) setExecution(value);
      })
      .catch(() => { if (!controller.signal.aborted) setExecution(null); });
    return () => controller.abort();
  }, [route, registeredHash, planId]);

  async function register() {
    if (!snapshot || busy) return;
    setBusy(true); setError('');
    try {
      setSnapshot(await api<EngineeringPackage>(path, { expected_package_hash: snapshot.package_hash }));
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : '登记交付包失败');
    } finally { setBusy(false); }
  }

  return <section className="review-stack engineering-package" aria-label="工程规划交付包">
    <div className="review-section-title"><h3>工程规划交付包</h3>
      <button disabled={busy} onClick={() => setRefresh(value => value + 1)}>重新读取</button></div>
    {!snapshot && !error && <p role="status">正在读取冻结版本的交付包…</p>}
    {error && <p role="alert">{error}</p>}
    {snapshot && (() => {
      const { content, handoff } = snapshot;
      const workflow = content.engineering_workflow;
      const compatible = execution?.plan_revision_id === planId && execution?.package_hash === registeredHash ? execution : null;
      const tasks = new Map(content.tasks.map(task => [task.task_id, task]));
      const assumptions = new Map(content.tasks.flatMap(task => task.assumptions.map(item => [item.id, item.text] as const)));
      return <>
        <div className="handoff-summary">
          <strong role="status">{statusLabels[handoff.status]}</strong>
          <dl className="inspection-properties"><dt>规划</dt><dd>冻结 v{content.frozen_plan.revision}</dd>
            <dt>交付包</dt><dd>已生成</dd>
            <dt>执行交接</dt><dd>{handoff.registered ? '已登记交接' : '尚未登记'}</dd>
            {compatible && <><dt>执行能力绑定</dt><dd>{compatible.bound ? '已有绑定记录' : '等待绑定'}</dd></>}
            <dt>执行就绪</dt><dd>{handoff.execution_ready ? '已就绪' : '尚未就绪'}</dd></dl>
          {!!handoff.reasons.length && <ul>{handoff.reasons.map(reason => <li key={reason}>{reasonLabels[reason] ?? reason}</li>)}</ul>}
          <div className="review-actions">{handoff.status === 'AWAITING_EXECUTION_BINDING' && !handoff.registered &&
            <button className="primary" disabled={busy || !!error} onClick={() => void register()}>{busy ? '正在登记…' : '登记执行交接'}</button>}
            <a href={'/api/v1' + path + '?download=true'} download>下载交付包 JSON</a>
            {handoff.status === 'AWAITING_EXECUTION_BINDING' &&
              <a href={projectPath(projectId, 'execution') + '?plan=' + encodeURIComponent(content.frozen_plan.revision_id)}>打开开发执行</a>}
            <a href={handoff.execution_preparation_path} target="_blank" rel="noreferrer">查看执行准备数据</a>
          </div>
        </div>
        <dl className="inspection-properties"><dt>项目 ID</dt><dd><code>{content.project_id}</code></dd>
          <dt>来源规格</dt><dd>签收 v{content.source_spec.revision} · {content.source_spec.content.product_name}</dd>
          <dt>工程范围</dt><dd>{content.tasks.length} 项任务 · {content.modules.length} 个模块</dd>
          <dt>需求覆盖</dt><dd>{content.derivation.validation_report.coverage.covered_ids.length} 项覆盖 ·
            {' '}{content.derivation.validation_report.coverage.uncovered_ids.length} 项未覆盖</dd>
          <dt>工程工作流</dt><dd>{workflow ? (workflow.definition.nodes.length + ' 个主图节点 · ' + workflow.definition.modules.length + ' 个子图') : '未生成'}</dd>
          <dt>已确认假设</dt><dd>{content.confirmed_assumption_ids.length} 项</dd>
        </dl>
        <details className="review-check" open><summary>统一工程契约</summary>
          {content.engineering_contract ? (() => {
            const contract = content.engineering_contract.definition;
            return <>
              <p>{contract.architecture}</p>
              <dl className="inspection-properties">
                <dt>冻结摘要</dt><dd><code>{content.engineering_contract.content_hash.slice(0, 16)}</code></dd>
                <dt>时间格式</dt><dd><code>{contract.conventions.datetime_format}</code> · {contract.conventions.timezone}</dd>
                <dt>数据模型</dt><dd>{contract.data_models.map(item => item.name + '（' + item.owner_package + '）').join('、') || '无'}</dd>
                <dt>API 契约</dt><dd>{contract.api_endpoints.map(item => item.method + ' ' + item.path + '（' + item.owner_package + '）').join('、') || '无'}</dd>
                <dt>业务状态</dt><dd>{contract.status_enums.map(item => item.name + '=' + item.values.join('/')).join('；') || '无'}</dd>
                <dt>模块接口</dt><dd>{contract.module_interfaces.map(item => item.package_id + ' 导出 ' + item.exports.join('、')).join('；')}</dd>
              </dl>
              <details><summary>完整契约定义</summary><pre>{JSON.stringify(contract, null, 2)}</pre></details>
            </>;
          })() : <p className="muted">该历史计划没有冻结统一工程契约。</p>}
        </details>
        <details className="review-check"><summary>工作包与任务契约</summary>
          {content.modules.map(mod => <details className="package-subsection" key={mod.id}><summary>{mod.name} · {mod.task_ids.length} 项任务</summary>
            {mod.objective && <p>{mod.objective}</p>}
            {!!mod.requirement_ids.length && <p>{mod.requirement_ids.map(id => <button key={id} className="inspection-link" onClick={() => trace(id)}>{id} </button>)}</p>}
            {!!mod.interfaces.length && <p>接口 · {mod.interfaces.join('、')}</p>}
            {!!mod.inputs.length && <p>输入 · {mod.inputs.map(input => input.package_id + '/' + input.output_id).join('、')}</p>}
            {!!mod.outputs.length && <p>输出 · {mod.outputs.map(output => output.id + ' ' + output.text).join('、')}</p>}
            {mod.task_ids.map(id => <div key={id}><button className="inspection-link" onClick={() => locate(id)}>{tasks.get(id)?.name ?? id}</button></div>)}
          </details>)}
          {content.tasks.map(task => <details className="package-subsection" key={task.task_id}><summary>{task.name}</summary>
            <p>需求 · {task.source_requirement_ids.join('、') || '无'}</p>
            <p>输入 · {task.inputs.map(input => input.kind === 'spec' ? input.requirement_id : input.task_id + '/' + input.deliverable_id).join('、') || '无'}</p>
            <p>输出 · {task.deliverables.map(out => out.id + ' ' + out.text).join('、') || '无'}</p>
            <ul>{task.acceptance_criteria.map((value, index) => <li key={index}>{value}</li>)}</ul>
          </details>)}
        </details>
        <details className="review-check"><summary>校验与已确认假设</summary>
          {content.validation.layers.map(layer => <section key={layer.id}><h4>{layerNames[layer.id]} · {layerStatuses[layer.status]}</h4>
            {!!layer.issues.length && <ul>{layer.issues.map((issue, index) => <li key={index}>{issue.message}</li>)}</ul>}
          </section>)}
          <ul>{content.confirmed_assumption_ids.map(id => <li key={id}>{assumptions.get(id) ?? id}</li>)}</ul>
        </details>
        {!!content.runtime_workflows.length && <details className="review-check"><summary>可选运行期架构 · {content.runtime_workflows.length} 项</summary>
          <ul>{content.runtime_workflows.map(flow => <li key={flow.flow_id}>{flow.name} · {runtimeStatuses[flow.status]}
            {!!flow.issues.length && <ul>{flow.issues.map((issue, index) => <li key={index}>{issue.message}</li>)}</ul>}</li>)}</ul>
        </details>}
        <details className="review-check"><summary>完整性与技术详情</summary>
          <dl className="inspection-properties"><dt>契约版本</dt><dd>{content.schema_version}</dd>
            <dt>交付包 Hash</dt><dd><code>{snapshot.package_hash}</code></dd>
            <dt>规格 Hash</dt><dd><code>{content.source_spec.content_hash}</code></dd>
            <dt>计划 Hash</dt><dd><code>{content.frozen_plan.content_hash}</code></dd>
            {workflow && <><dt>工程工作流 Hash</dt><dd><code>{workflow.content_hash}</code></dd></>}</dl>
          <details><summary>完整交付包 JSON</summary><pre>{JSON.stringify(snapshot, null, 2)}</pre></details>
        </details>
      </>;
    })()}
  </section>;
}
