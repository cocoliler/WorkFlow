import { useEffect, useMemo, useState } from 'react';
import { createPortal } from 'react-dom';
import { api } from '../apiClient';
import { useTheme } from '../ThemeProvider';
import { listSpecs } from './workflow-api';
import { WorkflowFlow } from './workflow-canvas';
import { MAIN, layoutKey, resolvePositions, scopeGraph, type Definition, type NodeSpec } from './workflow';
import type { Draft, Layout, Point } from './plan';
import './workflow.css';

export function DraftNodeGraph({ root, draft, layout, selected, packageId, locate, select, selectPackage, move,
                                 resetPositions, connect, switchToTasks, toolbarSlot }: {
  root: string; draft: Draft; layout: Layout; selected: string | null; packageId: string | null;
  locate: { id: string } | null; select(id: string | null): boolean; selectPackage(id: string | null): void;
  move(id: string, point: Point): void; resetPositions(ids: string[]): void;
  connect?: (source: string, target: string) => void; switchToTasks(): void;
  toolbarSlot: HTMLDivElement | null;
}) {
  const { theme } = useTheme();
  const [graph, setGraph] = useState<Definition | null>(null);
  const [specs, setSpecs] = useState<NodeSpec[]>([]);
  const [error, setError] = useState('');
  const [fit, setFit] = useState(0);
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
  const semanticScope = packageId && Object.keys(owners ?? {}).find((id) => owners?.[id] === packageId);
  const scope = semanticScope || fallbackScope;
  useEffect(() => {
    if (!locate || !graph) return;
    const module = graph.modules.find(item => item.task_refs?.includes(locate.id));
    if (!module) {
      if (packageId) selectPackage(null);
      setFallbackScope(MAIN);
    } else if (!owners?.[module.module_id]) {
      setFallbackScope(module.module_id);
    }
    setFit((count) => count + 1);
  }, [graph, locate]);
  const visible = graph ? scopeGraph(graph, scope) : { nodes: [], edges: [], module: undefined };
  const positions = useMemo(() => resolvePositions(scope, visible.nodes, visible.edges, Object.fromEntries(
    Object.entries(layout.positions).map(([id, point]) => [layoutKey(scope, id), point]),
  )), [scope, visible.nodes, visible.edges, layout.positions]);

  if (error) return <section className="empty"><p role="status">{error}</p>
    <button onClick={switchToTasks}>打开任务画布</button></section>;
  if (!graph || graph.revision !== revision) return <p role="status">正在读取草稿节点图…</p>;
  return <section className="draft-node-graph" aria-label="工程草稿节点图">
    <div className="workflow-crumbs">
      <button type="button" onClick={() => { selectPackage(null); setFallbackScope(MAIN); }}>实施骨架</button>
      {visible.module && <span>{visible.module.name}</span>}
      {toolbarSlot && createPortal(<button type="button" onClick={() => {
        resetPositions(visible.nodes.filter(node => node.type === 'task').map(node => node.node_id));
        setFit((count) => count + 1);
      }}>自动布局</button>, toolbarSlot)}
    </div>
    <WorkflowFlow key={fit} scope={scope} nodes={visible.nodes} edges={visible.edges} positions={positions}
      selected={selected} specs={specs} theme={theme} select={(id) => {
        if (!id) { select(null); return; }
        if (visible.nodes.some(node => node.node_id === id && node.type === 'task')) select(id);
      }} drill={(id) => {
        if (owners?.[id]) selectPackage(owners[id]);
        else setFallbackScope(id);
      }} canMove={(node) => node.type === 'task'} move={(id, position) => {
        if (visible.nodes.some(node => node.node_id === id && node.type === 'task')) move(id, position);
      }} connect={connect} viewportChange={() => {}} />
  </section>;
}
