import { useCallback, useEffect, useMemo, useState } from 'react';
import { useTheme } from '../ThemeProvider';
import { WorkflowFlow } from './workflow-canvas';
import './workflow.css';
import { createFromPlan, freezeDraft, listDrafts, listRuntimeFlows, listSpecs, readLayout, saveLayout } from './workflow-api';
import {
  MAIN, draftSummary, emptyLayout, layoutKey, nodeLabel, planLabel, readinessLabel,
  resolvePositions, savedViewport, scopeGraph,
  type Draft, type NodeSpec, type Point, type RuntimeFlow, type WorkflowKind, type WorkflowLayout,
} from './workflow';

const text = (cause: unknown) => cause instanceof Error ? cause.message : '操作失败';

export function WorkflowDraftView({ root, plans, planId, onError, onNotice, onDirty }: {
  root: string;
  plans: { id: string; revision: number }[];
  planId: string | null;
  onError(message: string): void;
  onNotice(message: string): void;
  onDirty(flag: boolean): void;
}) {
  const { theme } = useTheme();
  const [drafts, setDrafts] = useState<Draft[]>([]);
  const [specs, setSpecs] = useState<NodeSpec[]>([]);
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [sourcePlan, setSourcePlan] = useState(planId ?? '');
  const [kind, setKind] = useState<WorkflowKind>('software_development');
  const [runtimeChoices, setRuntimeChoices] = useState<{ planId: string; items: RuntimeFlow[] } | null>(null);
  const [flowId, setFlowId] = useState('');
  const [layout, setLayout] = useState<WorkflowLayout>(() => emptyLayout());
  const [layoutDirty, setLayoutDirty] = useState(false);
  const [layoutReady, setLayoutReady] = useState(false);
  const [scope, setScope] = useState(MAIN);
  const [selectedNode, setSelectedNode] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  useEffect(() => { if (planId) setSourcePlan(planId); }, [planId]);
  useEffect(() => { onDirty(layoutDirty); }, [layoutDirty, onDirty]);
  useEffect(() => () => onDirty(false), [onDirty]);

  const load = useCallback(async (signal?: AbortSignal) => {
    const [rows, catalog] = await Promise.all([listDrafts(root, signal), listSpecs(signal)]);
    if (signal?.aborted) return;
    setDrafts(rows);
    setSpecs(catalog);
    const matching = rows.filter((row) => row.workflow_type === kind);
    setSelectedId((id) => matching.some((row) => row.id === id) ? id
      : matching.find((row) => row.plan_revision_id === sourcePlan)?.id ?? matching[0]?.id ?? null);
  }, [root, sourcePlan, kind]);

  useEffect(() => {
    const controller = new AbortController();
    void load(controller.signal).catch((cause) => { if (!controller.signal.aborted) onError(text(cause)); });
    return () => controller.abort();
  }, [load]);

  useEffect(() => {
    if (kind !== 'application_runtime' || !sourcePlan) return;
    const controller = new AbortController();
    void listRuntimeFlows(root, sourcePlan, controller.signal).then((items) => {
      if (controller.signal.aborted) return;
      setRuntimeChoices({ planId: sourcePlan, items });
      setFlowId(items.find((item) => item.configured)?.id ?? '');
    }).catch((cause) => { if (!controller.signal.aborted) onError(text(cause)); });
    return () => controller.abort();
  }, [root, sourcePlan, kind]);

  const visibleDrafts = drafts.filter((row) => row.workflow_type === kind);
  const draft = visibleDrafts.find((row) => row.id === selectedId);
  const choices = runtimeChoices?.planId === sourcePlan ? runtimeChoices.items : [];
  const runtimeFlow = choices.find((item) => item.id === flowId && item.configured);
  const source = draft?.source_state;
  const sourceBlock = source?.stale ? '来源规格已过期'
    : source?.superseded ? '来源计划已被替代'
    : (draft?.plan_revision_id || draft?.spec_revision_id) && source && !source.source_matches ? '来源摘要不一致'
    : source?.needs_regeneration ? '请从当前来源重新生成' : '';

  useEffect(() => {
    setScope(MAIN);
    setSelectedNode(null);
    setLayoutDirty(false);
    setLayoutReady(false);
    if (!draft) { setLayout(emptyLayout()); setLayoutReady(true); return; }
    const controller = new AbortController();
    void readLayout(root, draft.id, controller.signal)
      .then((value) => { if (!controller.signal.aborted) { setLayout(value); setLayoutReady(true); } })
      .catch((cause) => {
        if (controller.signal.aborted) return;
        setLayoutReady(true);
        onError(text(cause));
      });
    return () => controller.abort();
  }, [root, draft?.id]);

  const graph = useMemo(
    () => draft ? scopeGraph(draft.definition, scope) : { nodes: [], edges: [], module: undefined },
    [draft, scope],
  );
  const positions = useMemo(
    () => resolvePositions(scope, graph.nodes, graph.edges, layout.positions),
    [scope, graph, layout.positions],
  );
  const node = graph.nodes.find((row) => row.node_id === selectedNode);
  const details = draft?.definition.execution_policy;
  const trace = node && details?.runtime_design?.step_sources?.[node.node_id];
  const nodeSpec = node && specs.find((item) => item.type === node.type);
  const boundary = Array.isArray(details?.boundary_edges) ? details.boundary_edges.filter((item) =>
    item && (item.source_module_id === scope || item.target_module_id === scope)) : [];

  async function run(operation: () => Promise<void>) {
    if (busy) return;
    setBusy(true);
    try { await operation(); } catch (cause) { onError(text(cause)); } finally { setBusy(false); }
  }

  function generate() {
    if (!sourcePlan || (kind === 'application_runtime' && !runtimeFlow)) return;
    void run(async () => {
      const row = await createFromPlan(root, sourcePlan, kind === 'application_runtime' ? flowId : undefined);
      setDrafts((rows) => [row, ...rows.filter((item) => item.id !== row.id)]);
      setSelectedId(row.id);
      onNotice('已生成工作流草稿 r' + row.revision + '。');
    });
  }

  function freeze() {
    if (!draft) return;
    void run(async () => {
      const version = await freezeDraft(root, draft);
      onNotice('已冻结工作流版本 v' + version.revision + '。');
    });
  }

  function persistLayout() {
    void run(async () => {
      const saved = await saveLayout(root, layout);
      setLayout(saved);
      setLayoutDirty(false);
      onNotice('已保存画布布局。');
    });
  }

  function move(id: string, position: Point) {
    setLayout((current) => ({ ...current, positions: { ...current.positions, [layoutKey(scope, id)]: position } }));
    setLayoutDirty(true);
  }

  return <section className="workflow-drafts" aria-label="工作流草稿">
    <div className="workflow-source">
      <label>工作流类型<select value={kind} onChange={(event) => {
        if (layoutDirty && !window.confirm('切换类型并放弃未保存的布局？')) return;
        setRuntimeChoices(null);
        setKind(event.target.value as WorkflowKind);
      }}>
        <option value="software_development">工程工作流</option>
        <option value="application_runtime">运行期工作流</option>
      </select></label>
      <label>来源计划<select value={sourcePlan} onChange={(event) => setSourcePlan(event.target.value)}>
        <option value="">选择冻结计划</option>
        {plans.map((plan) => <option key={plan.id} value={plan.id}>计划 v{plan.revision}</option>)}
      </select></label>
      {kind === 'application_runtime' && <label>签收业务流程<select value={choices.length ? flowId : ''}
        onChange={(event) => setFlowId(event.target.value)}>
        <option value="">选择流程</option>
        {choices.map(item => <option key={item.id} value={item.id} disabled={!item.configured}>
          {item.name}{item.configured ? '' : ' · 缺少节点声明'}
        </option>)}
      </select></label>}
      <button className="primary" disabled={!sourcePlan || busy || (kind === 'application_runtime' && !runtimeFlow)} onClick={generate}>
        {draft ? '从来源更新' : '生成工作流'}
      </button>
      <span className="muted">{draft ? planLabel(plans, draft.plan_revision_id) : '尚未生成'}</span>
    </div>
    {!visibleDrafts.length && <section className="empty"><h2>还没有工作流</h2>
      <p>{kind === 'application_runtime' ? '选择带节点声明的签收业务流程以生成设计图。'
        : '选择冻结计划以生成节点工作流。工作包可下钻查看任务。'}</p></section>}
    {draft && <>
      <div className="workflow-bar">
        <label>工作流草稿<select value={draft.id} onChange={(event) => setSelectedId(event.target.value)}>
          {visibleDrafts.map((row) => <option key={row.id} value={row.id}>{planLabel(plans, row.plan_revision_id)}
            {row.definition.execution_policy?.runtime_design && ' · ' + row.definition.execution_policy.runtime_design.flow_id}
            {' · ' + draftSummary(row)}</option>)}
        </select></label>
        <span className={'badge ' + (draft.validation.valid ? 'plan_valid' : 'plan_invalid')}>
          {readinessLabel(draft.validation)}
        </span>
        <span className="muted">{draft.workflow_type === 'application_runtime' ? '运行期视图' : '构建期主线'}</span>
        {source?.mode === 'TEST' && <span className="badge">模拟规划</span>}
        {sourceBlock && <span className="badge plan_invalid">{sourceBlock}</span>}
        <button disabled={!layoutDirty || busy} onClick={persistLayout}>保存布局</button>
        <button disabled={busy || !draft.validation.valid || Boolean(sourceBlock)} onClick={freeze}>冻结版本</button>
      </div>
      <div className="workflow-crumbs">
        <button type="button" aria-current={scope === MAIN ? 'page' : undefined}
          onClick={() => { setScope(MAIN); setSelectedNode(null); }}>{details?.module_edges === 'overview_only' ? '实施骨架' : '主图'}</button>
        {scope !== MAIN && <>
          <span aria-hidden="true">/</span>
          <span>{graph.module?.name ?? scope}</span>
          {graph.module?.summary && <span className="muted">{graph.module.summary}</span>}
        </>}
        <span className="muted">{graph.nodes.length} 个节点 · {graph.edges.length} 条边</span>
        {scope === MAIN && details?.module_edges === 'overview_only' && <span className="muted">工作包关系预览</span>}
      </div>
      {scope === MAIN && details?.blueprint && <details><summary>集成与交付策略</summary>
        <dl><dt>集成</dt><dd>{details.blueprint.integration_strategy}</dd>
          <dt>交付</dt><dd>{details.blueprint.delivery_strategy}</dd></dl>
      </details>}
      {!!boundary.length && <details><summary>真实跨包依赖 · {boundary.length} 条</summary>
        <ul>{boundary.map((edge, index) => <li key={index}><code>{edge.source_task_id}</code> → <code>{edge.target_task_id}</code></li>)}</ul>
      </details>}
      <div className={'workflow-body' + (node ? ' inspecting' : '')}>
        {layoutReady ? <WorkflowFlow scope={scope} nodes={graph.nodes} edges={graph.edges} positions={positions}
          viewport={scope === MAIN ? savedViewport(layout.viewport) : null}
          selected={selectedNode} specs={specs} theme={theme}
          select={setSelectedNode} move={move}
          viewportChange={(viewport) => {
            // 布局只有一个视口，模块图的自适应不应覆盖主图的取景。
            if (scope === MAIN) setLayout((current) => ({ ...current, viewport }));
          }}
          drill={(moduleId) => { setScope(moduleId); setSelectedNode(null); }} />
          : <p className="muted">正在加载画布布局…</p>}
        {node && <aside className="workflow-inspector" aria-label="节点检查器">
          <header>
            <span className="workflow-node-kind">{nodeLabel(specs, node.type)}</span>
            <button type="button" onClick={() => setSelectedNode(null)}>关闭</button>
          </header>
          <h3>{node.name}</h3>
          <dl>
            <dt>节点 id</dt><dd><code>{node.node_id}</code></dd>
            <dt>类型</dt><dd>{node.type}</dd>
            <dt>输入端口</dt><dd>{(node.inputs ?? []).map((port) => port.port).join('、') || '—'}</dd>
            <dt>输出端口</dt><dd>{(node.outputs ?? []).map((port) => port.port).join('、') || '—'}</dd>
            <dt>任务</dt><dd>{(node.task_refs ?? []).join('、') || '—'}</dd>
            <dt>需求</dt><dd>{(node.requirement_refs ?? []).join('、') || '—'}</dd>
            {nodeSpec && <><dt>执行支持</dt><dd>{nodeSpec.execution_support === 'builtin' ? '内置声明' :
              nodeSpec.execution_support === 'declared' ? '需要绑定能力' : '尚未支持'}</dd></>}
            {!!nodeSpec?.config_schema?.required?.length && <>
              <dt>必填配置</dt><dd>{nodeSpec.config_schema.required.join('、')}</dd>
            </>}
            {trace && <><dt>签收步骤</dt><dd><code>{trace.id}</code> · {trace.outcome}</dd></>}
          </dl>
          <details open><summary>配置</summary><pre>{JSON.stringify(node.config, null, 2)}</pre></details>
          <p className="muted">节点编辑在下一阶段开放；当前可以调整布局、冻结版本。</p>
        </aside>}
      </div>
      {!!(draft.validation.errors.length || draft.validation.warnings.length) && <ul className="workflow-issues">
        {draft.validation.errors.map((issue, index) => <li key={'e' + index} className="workflow-issue-error">
          <code>{issue.path}</code> {issue.message}</li>)}
        {draft.validation.warnings.map((issue, index) => <li key={'w' + index}>
          <code>{issue.path}</code> {issue.message}</li>)}
      </ul>}
    </>}
  </section>;
}
