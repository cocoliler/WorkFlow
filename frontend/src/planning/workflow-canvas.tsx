import { createContext, memo, useContext, useEffect, useMemo, useRef, useState } from 'react';
import { createPortal } from 'react-dom';
import {
  Background, BaseEdge, Handle, MarkerType, Panel, Position, ReactFlow, ReactFlowProvider,
  getBezierPath, useNodesInitialized, useReactFlow, useStore,
  type Edge, type EdgeProps, type Node, type NodeChange, type NodeProps, type Viewport,
} from '@xyflow/react';
import '@xyflow/react/dist/style.css';
import { SidebarIcon } from '../SidebarIcon';
import { CanvasMap, CanvasNavigation, useMiniMap } from './canvas-navigation';
import type { Issue, Task } from './plan';
import type { RelationInspection } from './PlanningInspector';
import { exportCanvas, type ExportNode } from './canvas-tools';
import { nodeCategory, nodeLabel, workflowNodeSize, type BoundaryEdge, type Point, type WorkflowNode, type NodeSpec } from './workflow';
import { dependencyFocus, engineeringTaskKind, relationLabel, zoomDetail, type Relation } from './workflow-relations';

const icons = {
  start: 'progress', end: 'check', task: 'file', subflow: 'package',
  llm: 'chat', agent: 'settings', multi_agent: 'team', tool: 'tools',
  knowledge_retrieval: 'search', human: 'team', condition: 'filter', merge: 'workflow',
  loop: 'clock', code: 'terminal', http: 'pulse',
} as const;

type Data = {
  node: WorkflowNode;
  typeName: string;
  kind: string;
  moduleId?: string;
  invalid: boolean;
  readonly: boolean;
  connectable: boolean;
  dataInput: boolean;
  dataOutput: boolean;
  taskKind: ReturnType<typeof engineeringTaskKind>;
};
type FlowNode = Node<Data, 'workflow'>;
type FlowEdge = Edge<{ relation: Relation }, 'workflowRelation'>;
const Drill = createContext<((id: string) => void) | null>(null);
const detail = (state: { transform: [number, number, number] }) => zoomDetail(state.transform[2]);
const canvasWidth = (state: { width: number }) => state.width;

const WorkflowCard = memo(function WorkflowCard({ data, selected }: NodeProps<FlowNode>) {
  const drill = useContext(Drill);
  const { node, moduleId, connectable } = data;
  const task = node.type === 'task';
  const terminal = node.type === 'start' || node.type === 'end';
  const counts = (key: 'inputs' | 'deliverables') => {
    const value = node.config[key];
    const ports = node[key === 'inputs' ? 'inputs' : 'outputs'] ?? [];
    return Array.isArray(value) ? value.length : ports.reduce((sum, port) => sum + (port.fields?.length ?? 0), 0);
  };
  return <div className="workflow-node" data-kind={data.kind} data-type={node.type}
    data-readonly={data.readonly} data-invalid={data.invalid} data-selected={selected} data-task-kind={data.taskKind ?? undefined}>
    {node.type !== 'start' && <Handle type="target" position={Position.Left} isConnectable={connectable} aria-label="控制输入" />}
    {node.type !== 'end' && <Handle type="source" position={Position.Right} isConnectable={connectable} aria-label="控制输出" />}
    {data.dataInput && <Handle className="workflow-data-port" id="data-in" type="target" position={Position.Left} isConnectable={false} aria-label="数据输入" />}
    {data.dataOutput && <Handle className="workflow-data-port" id="data-out" type="source" position={Position.Right} isConnectable={false} aria-label="数据输出" />}
    <div className="workflow-card-main">
      <span className="workflow-card-icon"><SidebarIcon kind={data.taskKind ? 'check' : icons[node.type as keyof typeof icons] ?? 'workflow'} /></span>
      <div className="workflow-card-heading">
        {!terminal && <span className="workflow-node-kind">{data.taskKind === 'verification' ? '工程验证' : data.taskKind === 'review' ? '工程审核' : data.typeName}</span>}
        <strong title={node.name}>{node.name || data.typeName}</strong>
      </div>
      {data.invalid && <span className="workflow-card-invalid" title="存在校验问题"><SidebarIcon kind="alert" /></span>}
      {moduleId && <button type="button" className="nodrag nopan workflow-drill" aria-label={'进入 ' + node.name}
        title="进入子工作流" onClick={event => { event.stopPropagation(); drill?.(moduleId); }}>
        <SidebarIcon kind="chevron" /></button>}
    </div>
    {!terminal && <div className="workflow-card-meta">
      {moduleId ? <span>{Number(node.config.task_count ?? node.task_refs?.length ?? 0)} 项任务</span>
        : task ? <><span>{String(node.config.assigned_role ?? node.config.role ?? '')}</span>
          <span className="workflow-card-io">入 {counts('inputs')} · 交付 {counts('deliverables')}</span></>
        : <span className="workflow-card-io">入 {node.inputs?.length ?? 0} · 出 {node.outputs?.length ?? 0}</span>}
      {task && <code className="workflow-card-id" title={node.task_refs?.[0] ?? node.node_id}>{node.task_refs?.[0] ?? node.node_id}</code>}
    </div>}
  </div>;
});

const WorkflowEdge = memo(function WorkflowEdge(props: EdgeProps<FlowEdge>) {
  const [path] = getBezierPath(props);
  return <BaseEdge id={props.id} path={path} markerEnd={props.markerEnd} interactionWidth={12}
    className="workflow-relation-line" style={props.style} />;
});
const nodeTypes = { workflow: WorkflowCard };
const edgeTypes = { workflowRelation: WorkflowEdge };
const fitOptions = { padding: .16, maxZoom: 1 };

type Props = {
  scope: string;
  nodes: WorkflowNode[];
  relations: Relation[];
  invalidNodes?: Set<string>;
  changeKinds?: Record<string, 'added' | 'updated'>;
  diagnostic?: Issue;
  positions: Record<string, Point>;
  viewport?: Viewport | null;
  selected: string | null;
  focused?: { id: string } | null;
  specs: NodeSpec[];
  theme: 'light' | 'dark';
  readonly?: boolean;
  packages?: Record<string, string>;
  tasks?: Task[];
  toolbarSlot: HTMLDivElement | null;
  select(id: string | null): void;
  move(id: string, position: Point): void;
  viewportChange(viewport: Viewport): void;
  drill(moduleId: string): void;
  arrange(): (() => void) | undefined;
  boundary?: BoundaryEdge[];
  inspectRelation(value: RelationInspection | null): boolean;
  relationClosed?: number;
  notice?(message: string): void;
  addTask?(): void;
  annotate?(): void;
  canMove?(node: WorkflowNode): boolean;
  connect?(source: string, target: string): void;
};

function Graph({ scope, nodes, relations, invalidNodes, positions, viewport, selected, focused, specs, theme, readonly = true, changeKinds, diagnostic,
                 toolbarSlot, select, move, viewportChange, drill, arrange, notice, addTask, annotate, canMove, connect, boundary, tasks, packages, inspectRelation, relationClosed }: Props) {
  const [drag, setDrag] = useState<Map<string, Point>>(() => new Map());
  const [initial] = useState(() => viewport ?? null);
  const [hand, setHand] = useState(false);
  const [focusMode, setFocusMode] = useState<'direct' | 'transitive' | 'off'>('direct');
  const [hovered, setHovered] = useState<string | null>(null);
  const closed = useRef(relationClosed);
  const [activeEdge, setActiveEdge] = useState<{ anchor: string | null; id: string } | null>(null);
  const [exporting, setExporting] = useState(false);
  const [undo, setUndo] = useState<{ restore(): void; viewport: Viewport } | null>(null);
  const minimap = useMiniMap();
  const density = useStore(detail);
  const width = useStore(canvasWidth);
  const appliedLocation = useRef<Props['focused']>(null);
  const ready = useNodesInitialized();
  const flow = useReactFlow<FlowNode, FlowEdge>();
  const byId = useMemo(() => new Map(nodes.map(node => [node.node_id, node])), [nodes]);
  const relation = activeEdge?.anchor === selected ? relations.find(edge => edge.id === activeEdge.id) : undefined;
  useEffect(() => {
    if (closed.current !== relationClosed) { closed.current = relationClosed; setActiveEdge(null); }
  }, [relationClosed]);

  const emphasized = relation ?? relations.find(edge => edge.id === hovered);
  const focus = useMemo(() => focusMode !== 'off' && selected && byId.has(selected)
    ? dependencyFocus(relations, selected, focusMode === 'transitive') : null, [relations, selected, focusMode, byId]);
  const editable = Boolean(connect);
  const taskKinds = useMemo(() => new Map(tasks?.map(task => [task.task_id, engineeringTaskKind(task)] as const)), [tasks]);
  const dataPorts = useMemo(() => {
    const inputs = new Set<string>();
    const outputs = new Set<string>();
    for (const edge of relations) {
      if (edge.kind === 'data') { inputs.add(edge.target); outputs.add(edge.source); }
    }
    return { inputs, outputs };
  }, [relations]);
  const base = useMemo<FlowNode[]>(() => nodes.map(node => ({
    id: node.node_id, type: 'workflow', ...workflowNodeSize(node),
    position: positions[node.node_id] ?? { x: 0, y: 0 }, draggable: canMove?.(node) ?? true,
    data: { node, dataInput: dataPorts.inputs.has(node.node_id), dataOutput: dataPorts.outputs.has(node.node_id),
      taskKind: taskKinds.get(node.task_refs?.[0] ?? '') ?? null,
      typeName: node.type === 'subflow' && packages?.[String(node.config.module_id)] ? '工作包' : nodeLabel(specs, node.type),
      kind: nodeCategory(specs, node.type),
      moduleId: node.type === 'subflow' ? String(node.config.module_id ?? '') || undefined : undefined,
      readonly, invalid: invalidNodes?.has(node.node_id) ?? false, connectable: node.type === 'task' && editable },
    ariaLabel: node.name,
  })), [nodes, positions, specs, canMove, readonly, editable, invalidNodes, dataPorts, taskKinds, packages]);

  const decorated = useMemo(() => base.map(node => {
    const related = emphasized ? [emphasized.source, emphasized.target].includes(node.id) : focus?.nodes.has(node.id);
    const dim = Boolean(emphasized || focus) && !related;
    const refs = node.data.node.task_refs ?? [];
    const changed = refs.flatMap(id => changeKinds?.[id] ? [changeKinds[id]] : []);
    const marked = diagnostic && (selected === node.id || refs.some(id => diagnostic.task_ids?.includes(id) ||
      diagnostic.edges?.some(edge => edge.source === id || edge.target === id)));
    return { ...node, selected: selected === node.id, draggable: !hand && node.draggable,
      className: [dim ? 'is-dimmed' : related ? 'is-related' : '', changed.length && 'version-' + (changed.includes('updated') ? 'updated' : 'added'),
        marked && 'version-diagnostic'].filter(Boolean).join(' ') };
  }), [base, selected, emphasized, focus, hand, changeKinds, diagnostic]);
  const rendered = useMemo(() => decorated.map(node => {
    const position = drag.get(node.id);
    return position ? { ...node, position, dragging: true } : node;
  }), [decorated, drag]);

  const flowEdges = useMemo<FlowEdge[]>(() => relations.map(edge => {
    const related = emphasized ? emphasized.id === edge.id : focus?.edges.has(edge.id);
    const dim = Boolean(emphasized || focus) && !related;
    const marked = diagnostic?.edges?.some(link => byId.get(edge.source)?.task_refs?.includes(link.source) &&
      byId.get(edge.target)?.task_refs?.includes(link.target));
    const color = edge.issues.length || marked ? 'var(--danger)' : related ? 'var(--accent)'
      : edge.kind === 'data' ? 'var(--workflow-data)' : 'var(--workflow-wire)';
    return { id: edge.id, source: edge.source, target: edge.target, type: 'workflowRelation',
      sourceHandle: edge.kind === 'data' ? 'data-out' : undefined,
      targetHandle: edge.kind === 'data' ? 'data-in' : undefined,
      ariaLabel: relationLabel[edge.kind] + ' · ' + byId.get(edge.source)?.name + ' → ' + byId.get(edge.target)?.name,
      data: { relation: edge }, zIndex: related ? 1 : 0, selected: relation?.id === edge.id,
      markerEnd: { type: MarkerType.ArrowClosed, color, width: 16, height: 16 },
      className: dim ? 'is-dimmed' : related ? 'is-related' : '',
      style: { stroke: color, strokeWidth: related || marked ? 2.5 : 1.6, strokeDasharray: edge.kind === 'data' ? '6 4'
        : edge.kind === 'overview' ? '2 4' : undefined, opacity: dim && !marked ? .24 : 1 } };
  }), [relations, byId, emphasized, focus, relation, diagnostic]);

  useEffect(() => {
    if (!ready || !width || !focused || appliedLocation.current === focused) return;
    const edge = relations.find(row => row.id === focused.id);
    const ids = edge ? [edge.source, edge.target] : [focused.id];
    if (!ids.every(id => byId.has(id))) return;
    let settled: number;
    const frame = requestAnimationFrame(() => {
      // The inspector can resize the canvas on the same selection. Fit after React Flow measures it.
      settled = requestAnimationFrame(() => {
        appliedLocation.current = focused;
        if (edge) inspectEdge(edge);
        else setActiveEdge(null);
        void flow.fitView({ ...fitOptions, nodes: ids.map(id => ({ id })), maxZoom: 1.2 });
      });
    });
    return () => { cancelAnimationFrame(frame); cancelAnimationFrame(settled); };
  }, [focused, ready, width, byId, relations, flow, selected]);

  function changed(changes: NodeChange<FlowNode>[]) {
    const moving = new Map<string, Point>();
    const committed = new Map<string, Point>();
    for (const change of changes) {
      if (change.type !== 'position' || !change.position) continue;
      (change.dragging ? moving : committed).set(change.id, change.position);
    }
    if (!moving.size && !committed.size) return;
    setDrag(current => {
      const next = new Map(current);
      for (const [id, point] of moving) next.set(id, point);
      for (const id of committed.keys()) next.delete(id);
      return next;
    });
    for (const [id, point] of committed) move(id, point);
  }

  async function png() {
    setExporting(true);
    try {
      const output: ExportNode[] = flow.getNodes().map(node => ({
        id: node.id, position: node.position, width: node.width, height: node.height,
        measured: node.measured, title: node.data.node.name,
      }));
      await exportCanvas(output, flowEdges);
      notice?.('已导出画布 PNG');
    } catch (error) { notice?.(error instanceof Error ? error.message : '无法导出画布 PNG'); }
    finally { setExporting(false); }
  }

  function pick(id: string | null) {
    if (!inspectRelation(null)) return;
    setActiveEdge(null);
    setFocusMode(mode => mode === 'off' && id !== selected ? 'direct' : mode);
    select(id);
  }

  function inspectEdge(edge: Relation) {
    const source = byId.get(edge.source);
    const target = byId.get(edge.target);
    if (!source || !target) return;
    function endpoint(node: WorkflowNode, port: string) {
      return { id: node.node_id, name: node.name, port,
        taskId: node.type === 'task' ? node.task_refs?.[0] : undefined };
    }
    const boundaryLinks = edge.kind === 'overview' ? boundary?.filter(link =>
      source.config.module_id === link.source_module_id && target.config.module_id === link.target_module_id)
      .map(link => ({ source: link.source_task_id, target: link.target_task_id })) : undefined;
    const artifacts = relations.filter(link => link.kind === 'data' && link.source === edge.source && link.target === edge.target)
      .map(link => ({ output: link.from, input: link.to }));
    if (!inspectRelation({
      id: edge.id, kind: relationLabel[edge.kind], source: endpoint(source, edge.from), target: endpoint(target, edge.to),
      boundary: boundaryLinks, artifacts, issues: edge.issues, locateNode: id => {
        inspectRelation(null);
        setActiveEdge(null);
        select(id);
        void flow.fitView({ ...fitOptions, nodes: [{ id }], maxZoom: 1.1 });
      },
    })) return;
    setActiveEdge({ anchor: selected, id: edge.id });
  }

  return <div className={'workflow-flow' + (hand ? ' hand' : '')} data-density={density}>
    {toolbarSlot && createPortal(<div className="canvas-toolbar" role="group" aria-label="画布工具">
      <CanvasNavigation hand={hand} select={() => setHand(false)} pan={() => setHand(true)} remember={viewportChange}
        before={<>
          {addTask && <button type="button" aria-label="添加任务" title="添加任务" onClick={addTask}>+</button>}
          {annotate && <button type="button" aria-label="在任务画布添加注释" title="在任务画布添加注释" onClick={annotate}>▤</button>}
        </>}>
        <button type="button" aria-label="自动布局" title="自动布局" disabled={!nodes.length} onClick={() => {
          const viewport = flow.getViewport();
          const restore = arrange();
          if (restore) setUndo({ restore, viewport });
          requestAnimationFrame(() => void flow.fitView(fitOptions));
        }}>▦</button>
        {undo && <button type="button" aria-label="恢复手动布局" title="恢复手动布局" onClick={() => {
          undo.restore();
          void flow.setViewport(undo.viewport);
          viewportChange(undo.viewport);
          setUndo(null);
        }}>↶</button>}
        {minimap.toggle}
        <button type="button" aria-label="导出 PNG" title="导出 PNG" disabled={exporting || !nodes.length}
          onClick={() => void png()}>⇩</button>
      </CanvasNavigation>
    </div>, toolbarSlot)}
    <Drill.Provider value={drill}>
      <ReactFlow<FlowNode, FlowEdge> nodes={rendered} edges={flowEdges} nodeTypes={nodeTypes} edgeTypes={edgeTypes}
        colorMode={theme} defaultViewport={initial ?? undefined} fitView={!initial} fitViewOptions={fitOptions}
        minZoom={.12} maxZoom={2} zoomOnDoubleClick={false} nodesConnectable={!hand && Boolean(connect)}
        nodesDraggable={!hand} elementsSelectable={!hand} deleteKeyCode={null}
        onConnect={({ source, target, sourceHandle, targetHandle }) => {
          if (source && target && !sourceHandle && !targetHandle) connect?.(source, target);
        }}
        panOnDrag={hand ? true : [1, 2]} selectionOnDrag={false} selectNodesOnDrag={false}
        onNodesChange={changed} onNodeClick={(_, node) => { if (!hand) pick(node.id); }}
        onNodeDoubleClick={(_, node) => { if (!hand && node.data.moduleId) drill(node.data.moduleId); }}
        onEdgeClick={(_, edge) => { if (!hand && edge.data) inspectEdge(edge.data.relation); }}
        onEdgeMouseEnter={(_, edge) => setHovered(edge.id)} onEdgeMouseLeave={() => setHovered(null)}
        onPaneClick={() => { if (!hand) pick(null); }}
        onMoveEnd={(event, next) => { if (event) viewportChange(next); }}
        onKeyDown={event => {
          if (event.key === 'Escape') { inspectRelation(null); setActiveEdge(null); setHovered(null); setFocusMode('off'); }
          if (event.key !== 'Enter' || event.target instanceof HTMLButtonElement) return;
          const element = event.target instanceof Element ? event.target : null;
          const node = element?.closest('.react-flow__node')?.getAttribute('data-id');
          const edge = element?.closest('.react-flow__edge')?.getAttribute('data-testid');
          if (node) pick(node);
          else if (edge?.startsWith('rf__edge-')) {
            const found = relations.find(row => 'rf__edge-' + row.id === edge);
            if (found) inspectEdge(found);
          }
        }}>
        <Background gap={24} size={1} className="workflow-grid" />
        {minimap.visible && nodes.length > 0 && <CanvasMap theme={theme} />}
        {selected && byId.has(selected) && <Panel position="bottom-left" className="workflow-focus-panel">
          <label>依赖聚焦 <select aria-label="依赖聚焦" value={focusMode}
            onChange={event => { setActiveEdge(null); setFocusMode(event.target.value as typeof focusMode); }}>
            <option value="direct">直接上下游</option><option value="transitive">传递上下游</option><option value="off">关闭</option>
          </select></label>
        </Panel>}
      </ReactFlow>
    </Drill.Provider>
  </div>;
}

export function WorkflowFlow(props: Props) {
  return <ReactFlowProvider key={props.scope}><Graph {...props} /></ReactFlowProvider>;
}
