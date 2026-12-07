import { useCallback, useEffect, useMemo, useState } from 'react';
import { useTheme } from '../ThemeProvider';
import { WorkflowFlow } from './workflow-canvas';
import './workflow.css';
import { createFromPlan, freezeDraft, listDrafts, listSpecs, readLayout, saveLayout } from './workflow-api';
import {
  MAIN, draftSummary, emptyLayout, layoutKey, nodeLabel, planLabel, readinessLabel,
  resolvePositions, savedViewport, scopeGraph,
  type Draft, type NodeSpec, type Point, type WorkflowLayout,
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
    setSelectedId((id) => rows.some((row) => row.id === id) ? id
      : rows.find((row) => row.plan_revision_id === sourcePlan)?.id ?? rows[0]?.id ?? null);
  }, [root, sourcePlan]);

  useEffect(() => {
    const controller = new AbortController();
    void load(controller.signal).catch((cause) => { if (!controller.signal.aborted) onError(text(cause)); });
    return () => controller.abort();
  }, [load]);

  const draft = drafts.find((row) => row.id === selectedId);
  const source = draft?.source_state;
  const sourceBlock = source?.stale ? '来源规格已过期'
    : source?.superseded ? '来源计划已被替代'
    : (draft?.plan_revision_id || draft?.spec_revision_id) && source && !source.source_matches ? '来源摘要不一致'
    : source?.needs_regeneration ? '请按计划重新生成' : '';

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

  async function run(operation: () => Promise<void>) {
    if (busy) return;
    setBusy(true);
    try { await operation(); } catch (cause) { onError(text(cause)); } finally { setBusy(false); }
  }

  function generate() {
    if (!sourcePlan) return;
    void run(async () => {
      const row = await createFromPlan(root, sourcePlan);
      setDrafts((rows) => [row, ...rows.filter((item) => item.id !== row.id)]);
      setSelectedId(row.id);
      onNotice('已按计划生成工作流草稿 r' + row.revision + '。');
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
      <label>来源计划<select value={sourcePlan} onChange={(event) => setSourcePlan(event.target.value)}>
        <option value="">选择冻结计划</option>
        {plans.map((plan) => <option key={plan.id} value={plan.id}>计划 v{plan.revision}</option>)}
      </select></label>
      <button className="primary" disabled={!sourcePlan || busy} onClick={generate}>
        {draft ? '按计划更新' : '生成工作流'}
      </button>
      <span className="muted">{draft ? planLabel(plans, draft.plan_revision_id) : '尚未生成'}</span>
    </div>
    {!drafts.length && <section className="empty"><h2>还没有工作流</h2>
      <p>选择冻结计划以生成节点工作流。可折叠的任务组支持下钻。</p></section>}
    {draft && <>
      <div className="workflow-bar">
        <label>工作流草稿<select value={draft.id} onChange={(event) => setSelectedId(event.target.value)}>
          {drafts.map((row) => <option key={row.id} value={row.id}>{planLabel(plans, row.plan_revision_id)} · {draftSummary(row)}</option>)}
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
          onClick={() => { setScope(MAIN); setSelectedNode(null); }}>主图</button>
        {scope !== MAIN && <>
          <span aria-hidden="true">/</span>
          <span>{graph.module?.name ?? scope}</span>
          {graph.module?.summary && <span className="muted">{graph.module.summary}</span>}
        </>}
        <span className="muted">{graph.nodes.length} 个节点 · {graph.edges.length} 条边</span>
      </div>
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
