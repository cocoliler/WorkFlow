const errorLabels: Record<string, string> = {
  REVIEW_CHANGES_REQUIRED: '评审要求修改',
  REVIEW_REPAIR_EVIDENCE_INVALID: '复审需要同类型的有效修订文件',
  REVIEW_REPAIRED_INPUT_STALE: '下游绑定了复审前的旧产物',
};

export function ErrorCode({ code }: { code: string }) {
  return errorLabels[code] ? <span title={code}>{errorLabels[code]}</span> : <code>{code}</code>;
}
