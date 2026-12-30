const errorLabels: Record<string, string> = {
  REVIEW_CHANGES_REQUIRED: '评审要求修改',
  REVIEW_REPAIR_EVIDENCE_INVALID: '复审需要同类型的有效修订文件',
  REVIEW_REPAIRED_INPUT_STALE: '下游绑定了复审前的旧产物',
  TOKEN_BUDGET_EXCEEDED: '节点 Token 硬预算已耗尽',
  RUN_MODEL_BUDGET_EXCEEDED: 'Run 级 Token 或调用硬预算已耗尽',
  MODEL_CALL_BUDGET_EXCEEDED: '节点模型调用次数已用完',
  TOOL_BUDGET_EXCEEDED: '节点工具调用次数已用完',
};

export function ErrorCode({ code }: { code: string }) {
  return errorLabels[code] ? <span title={code}>{errorLabels[code]}</span> : <code>{code}</code>;
}
