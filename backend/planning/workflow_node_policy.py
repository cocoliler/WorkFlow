"""工作流类型的适用范围，配置与端口沿用 SE-lib 节点目录。"""

from .se_contracts.generated import NodeType, WorkflowType

ENGINEERING_NODES = frozenset({
    NodeType.START, NodeType.TASK, NodeType.HUMAN, NodeType.CONDITION, NodeType.MERGE,
    NodeType.LOOP, NodeType.SUBFLOW, NodeType.END,
})
RUNTIME_NODES = frozenset(NodeType) - {NodeType.TASK}
WORKFLOW_NODES = {
    WorkflowType.SOFTWARE_DEVELOPMENT: ENGINEERING_NODES,
    WorkflowType.APPLICATION_RUNTIME: RUNTIME_NODES,
}
LINEAR_RUNTIME_NODES = frozenset({
    NodeType.LLM, NodeType.AGENT, NodeType.MULTI_AGENT, NodeType.TOOL,
    NodeType.KNOWLEDGE_RETRIEVAL, NodeType.CODE, NodeType.HTTP, NodeType.HUMAN,
})
