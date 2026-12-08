import { createContext, useContext, useMemo, useState } from 'react';
import {
  Background, Controls, Handle, MarkerType, Position, ReactFlow, ReactFlowProvider,
  type Edge, type Node, type NodeChange, type NodeProps, type Viewport,
} from '@xyflow/react';
import '@xyflow/react/dist/style.css';
import {
  graphEdges, nodeCategory, nodeLabel,
  type ControlEdge, type NodeSpec, type Point as CanvasPoint, type WorkflowNode,
} from './workflow';

type Data = {
  title: string;
  typeName: string;
  kind: string;
  hasIn: boolean;
  hasOut: boolean;
  moduleId?: string;
  detail?: string;
  connectable?: boolean;
};

type FlowNode = Node<Data, 'workflow'>;

const Drill = createContext<((moduleId: string) => void) | null>(null);

function WorkflowCard({ data }: NodeProps<FlowNode>) {
  const drill = useContext(Drill);
  return <div className="workflow-node" data-kind={data.kind}>
    {data.hasIn && <Handle type="target" position={Position.Left} isConnectable={data.connectable}
      style={{ opacity: data.connectable ? 1 : 0 }} />}
    <div className="workflow-node-head">
      <span className="workflow-node-kind">{data.typeName}</span>
      {data.moduleId && <button type="button" className="nodrag nopan workflow-drill" title="下钻到模块"
        onClick={(event) => { event.stopPropagation(); drill?.(data.moduleId!); }}>下钻</button>}
    </div>
    <strong>{data.title || '未命名节点'}</strong>
    {data.detail && <span className="workflow-node-detail">{data.detail}</span>}
    {data.hasOut && <Handle type="source" position={Position.Right} isConnectable={data.connectable}
      style={{ opacity: data.connectable ? 1 : 0 }} />}
  </div>;
}

const nodeTypes = { workflow: WorkflowCard };

type Props = {
  scope: string;
  nodes: WorkflowNode[];
  edges: ControlEdge[];
  positions: Record<string, CanvasPoint>;
  viewport?: (CanvasPoint & { zoom: number }) | null;
  selected: string | null;
  specs: NodeSpec[];
  theme: 'light' | 'dark';
  select(id: string | null): void;
  move(id: string, position: CanvasPoint): void;
  viewportChange(viewport: CanvasPoint & { zoom: number }): void;
  drill(moduleId: string): void;
  canMove?(node: WorkflowNode): boolean;
  connect?(source: string, target: string): void;
};

function Graph({ scope, nodes, edges, positions, viewport, selected, specs, theme, select, move, viewportChange,
                 canMove, connect }: Props) {
  const [drag, setDrag] = useState<Map<string, CanvasPoint>>(() => new Map());
  // 视口只在挂载时取一次：之后用户平移/缩放会写回 props.viewport，但不应触发重新适配。
  const [initial] = useState(() => viewport ?? null);
  const base = useMemo<FlowNode[]>(() => nodes.map((node) => {
    const taskCount = Number(node.config?.task_count ?? 0);
    return {
      id: node.node_id, type: 'workflow', position: positions[node.node_id] ?? { x: 0, y: 0 },
      draggable: canMove?.(node),
      data: {
        title: node.name, typeName: nodeLabel(specs, node.type), kind: nodeCategory(specs, node.type),
        hasIn: (node.inputs?.length ?? 0) > 0 || node.type !== 'start',
        hasOut: (node.outputs?.length ?? 0) > 0 || node.type !== 'end',
        connectable: node.type === 'task' && Boolean(connect),
        moduleId: node.type === 'subflow' ? String(node.config?.module_id ?? '') || undefined : undefined,
        detail: node.type === 'subflow' ? taskCount + ' 个任务'
          : (node.task_refs?.length ?? 0) ? '任务 ' + node.task_refs?.join('、') : undefined,
      },
      selected: selected === node.node_id, ariaLabel: node.name,
    };
  }), [nodes, positions, selected, specs, canMove, connect]);

  const rendered = useMemo(() => base.map((node) => {
    const moved = drag.get(node.id);
    return moved ? { ...node, position: moved, dragging: true } : node;
  }), [base, drag]);

  const flowEdges = useMemo<Edge[]>(() => graphEdges(edges, scope).map((edge) => ({
    ...edge, type: 'smoothstep', markerEnd: { type: MarkerType.ArrowClosed, color: '#64748b' },
    style: { stroke: '#64748b', strokeWidth: 1.5 },
  })), [edges, scope]);

  function changed(changes: NodeChange<FlowNode>[]) {
    const moving = new Map<string, CanvasPoint>();
    const committed = new Map<string, CanvasPoint>();
    for (const change of changes) {
      if (change.type === 'select' && change.selected) select(change.id);
      if (change.type !== 'position' || !change.position) continue;
      (change.dragging ? moving : committed).set(change.id, change.position);
    }
    if (!moving.size && !committed.size) return;
    // 拖动过程留在画布内部，松手时才写回布局，避免每帧都触发重渲染外层的草稿。
    setDrag((current) => {
      if (!moving.size && ![...committed.keys()].some((id) => current.has(id))) return current;
      const next = new Map(current);
      for (const [id, point] of moving) next.set(id, point);
      for (const id of committed.keys()) next.delete(id);
      return next;
    });
    for (const [id, point] of committed) move(id, point);
  }

  return <div className="workflow-flow">
    <ReactFlow<FlowNode, Edge> nodes={rendered} edges={flowEdges} nodeTypes={nodeTypes} colorMode={theme}
      defaultViewport={initial ?? undefined} fitView={!initial} fitViewOptions={{ padding: 0.25, maxZoom: 1 }}
      minZoom={0.2} maxZoom={2} nodesConnectable={Boolean(connect)} deleteKeyCode={null}
      onConnect={({ source, target }) => { if (source && target) connect?.(source, target); }}
      panOnDrag={[1, 2]} selectionOnDrag={false} selectNodesOnDrag={false}
      onNodesChange={changed} onNodeClick={(_, node) => select(node.id)}
      onPaneClick={() => select(null)} onMoveEnd={(_: unknown, next: Viewport) => viewportChange(next)}>
      <Background gap={20} size={1} color={theme === 'dark' ? '#33435b' : '#b7c4d4'} />
      <Controls showInteractive={false} />
    </ReactFlow>
  </div>;
}

export function WorkflowFlow(props: Props) {
  return <ReactFlowProvider>
    <Drill.Provider value={props.drill}>
      <Graph key={props.scope} {...props} />
    </Drill.Provider>
  </ReactFlowProvider>;
}
