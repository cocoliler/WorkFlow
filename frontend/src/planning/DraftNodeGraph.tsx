import { useEffect, useMemo, useState } from 'react';
import { api } from '../apiClient';
import { useTheme } from '../ThemeProvider';
import { readCanvasViewport, writeCanvasViewport } from './canvas-navigation';
import { WorkflowScopeDetails } from './WorkflowScopeDetails';
import { listSpecs } from './workflow-api';
import { WorkflowFlow } from './workflow-canvas';
import { findTask, scopedRelations } from './workflow-relations';
import { MAIN, layoutKey, resolvePositions, scopeGraph, type Definition, type NodeSpec, type WorkflowNode } from './workflow';
import type { RelationInspection } from './PlanningInspector';
import type { Draft, Issue, Layout, Point } from './plan';
import './workflow.css';

const canMove = (node: WorkflowNode) => node.type === 'task';

export function DraftNodeGraph({ root, draft, layout, selected, packageId, locate, select, selectPackage, move,
                                 resetPositions, restorePositions, connect, switchToTasks, toolbarSlot, locateTask, addTask, notice,
                                 showPackage, annotate, inspectRelation, relationClosed, changeKinds, diagnostic }: {
  root: string; draft: Draft; layout: Layout; selected: string | null; packageId: string | null;
  locate: { id: string } | null; select(id: string | null): boolean; selectPackage(id: string | null): void;
  move(id: string, point: Point): void; resetPositions(ids: string[]): void;
  restorePositions(positions: Record<string, Point>): void;
  connect?: (source: string, target: string) => void; switchToTasks(): void;
  toolbarSlot: HTMLDivElement | null; locateTask(id: string): void;
  changeKinds?: Record<string, 'added' | 'updated'>; diagnostic?: Issue;
  inspectRelation(value: RelationInspection | null): boolean; relationClosed: number;
  addTask(): void; annotate(): void; notice(message: string): void; showPackage(id: string): boolean;
}) {
  const { theme } = useTheme();
  const [graph, setGraph] = useState<Definition | null>(null);
  const [specs, setSpecs] = useState<NodeSpec[]>([]);
  const [error, setError] = useState('');
  const [fit, setFit] = useState<{ id: string } | null>(null);
  const [card, setCard] = useState<string | null>(null);
  const [fallbackScope, setFallbackScope] = useState<string>(MAIN);
  const path = root + '/planning-drafts/' + draft.id;
  const revision = draft.revision;

  useEffect(() => {
    const abort = new AbortController();
    setError('');
    void api<Definition>(path + '/workflow-preview', undefined, undefined, abort.signal).then((definition) => {
      if (!abort.signal.aborted) setGraph(definition);
    }).catch((cause) => { if (!abort.signal.aborted) setError(cause.message); });
    return () => abort.abort();
  }, [path, revision]);

  useEffect(() => {
    const abort = new AbortController();
    void listSpecs(abort.signal).then((items) => { if (!abort.signal.aborted) setSpecs(items); }).catch(() => {});
    return () => abort.abort();
  }, []);

  const owners = graph?.execution_policy?.work_packages;
  const semanticScope = packageId && Object.keys(owners ?? {}).find(id => owners?.[id] === packageId);
  const scope = semanticScope || fallbackScope;
  const visible = useMemo(() => graph ? scopeGraph(graph, scope) : null, [graph, scope]);
  const positions = useMemo(() => visible ? resolvePositions(scope, visible.nodes, visible.edges, Object.fromEntries(
    Object.entries(layout.positions).map(([id, point]) => [layoutKey(scope, id), point]),
  )) : {}, [scope, visible, layout.positions]);
  const relations = useMemo(() => visible ? scopedRelations(scope, visible.nodes, visible.edges, visible.bindings,
    scope === MAIN && graph?.execution_policy?.module_edges === 'overview_only', []) : [], [scope, visible, graph]);
  const invalid = useMemo(() => new Set(draft.derivation.validation_report.errors.flatMap(issue => issue.task_ids ??
    (issue.path.match(/^\/tasks\/(\d+)(?:\/|$)/)?.[1] === undefined ? [] :
      [draft.proposal.tasks[Number(issue.path.split('/')[2])]?.task_id].filter(Boolean)))), [draft.derivation, draft.proposal]);

  useEffect(() => {
    if (!locate || !graph) return;
    const target = findTask(graph, locate.id);
    if (target) {
      setFallbackScope(owners?.[target.scope] ? MAIN : target.scope);
      setFit({ id: target.nodeId });
    }
  }, [graph, locate, owners]);

  function drill(id: string) {
    if (owners?.[id]) selectPackage(owners[id]);
    else if (select(null)) setFallbackScope(id);
    setCard(null);
    setFit(null);
  }

  if (error) return <section className="empty"><p role="status">{error}</p>
    <button onClick={switchToTasks}>打开任务画布</button></section>;
  if (!graph || !visible || graph.revision !== revision) return <p role="status">正在读取草稿节点图…</p>;
  const summary = visible.nodes.find(node => node.node_id === card && node.type === 'subflow');
  return <section className="draft-node-graph" aria-label="工程草稿节点图">
    <div className="workflow-crumbs">
      <button type="button" aria-current={scope === MAIN ? 'page' : undefined}
        onClick={() => { selectPackage(null); setFallbackScope(MAIN); setFit(null); setCard(null); }}>实施骨架</button>
      {visible.module && <><span aria-hidden="true">/</span><span>{visible.module.name}</span></>}
      <span className="muted">{visible.nodes.length} 个节点 · {relations.length} 条关系</span>
      <WorkflowScopeDetails definition={graph} scope={scope} issues={[]} locate={locateTask} focus={(id, target) => {
        if (owners?.[id]) selectPackage(owners[id]);
        else { selectPackage(null); setFallbackScope(id); }
        setFit({ id: target });
      }} />
    </div>
    <WorkflowFlow scope={scope} nodes={visible.nodes} relations={relations} positions={positions} invalidNodes={invalid} changeKinds={changeKinds} diagnostic={diagnostic}
      viewport={readCanvasViewport(path, scope)} focused={fit} selected={selected ?? card} specs={specs} theme={theme}
      readonly={!connect} toolbarSlot={toolbarSlot} notice={notice} tasks={draft.proposal.tasks} packages={owners} annotate={annotate}
      boundary={graph.execution_policy?.boundary_edges} inspectRelation={inspectRelation} relationClosed={relationClosed} addTask={connect && draft.proposal.tasks.length < 100 ? addTask : undefined}
      select={id => {
        const node = visible.nodes.find(row => row.node_id === id);
        if (node?.type === 'task') { if (select(node.task_refs?.[0] ?? node.node_id)) setCard(null); return; }
        const owner = node?.type === 'subflow' ? owners?.[String(node.config.module_id)] : undefined;
        if (owner ? showPackage(owner) : select(null)) setCard(id);
      }} drill={drill} canMove={canMove} move={move} connect={connect}
      arrange={() => {
        const ids = visible.nodes.filter(canMove).map(node => node.node_id);
        const manual = Object.fromEntries(ids.filter(id => id in layout.positions).map(id => [id, layout.positions[id]]));
        resetPositions(ids);
        writeCanvasViewport(path, scope, null);
        setFit(null);
        return Object.keys(manual).length ? () => restorePositions(manual) : undefined;
      }} viewportChange={viewport => writeCanvasViewport(path, scope, viewport)} />
    {summary && !owners?.[String(summary.config.module_id)] && <div className="workflow-local-summary">
      <strong>{summary.name}</strong><p>{String(summary.config.summary ?? '')}</p>
      <button type="button" onClick={() => drill(String(summary.config.module_id))}>进入子工作流</button>
    </div>}
  </section>;
}
