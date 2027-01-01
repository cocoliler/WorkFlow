export type AcceptanceLayer = {
  id: string;
  title?: string;
  status: string;
  failures?: { code: string; message: string }[];
};

export type AcceptanceReport = {
  status: string;
  layers: AcceptanceLayer[];
  failed_layer?: string | null;
  failed_layers?: string[];
  skipped_layers?: string[];
};

export type RepairTask = {
  task_id: string;
  attempt: number;
  layer: string;
  node_id: string | null;
  module: string | null;
  status: string;
  code: string | null;
  reason: string;
};

export function layerStatusText(status: string) {
  if (status === 'N/A') return '不适用';
  if (status === 'SKIPPED') return '已跳过';
  return status;
}

export function layerTone(status: string): 'ok' | 'bad' | undefined {
  if (status === 'PASS') return 'ok';
  if (status === 'N/A' || status === 'SKIPPED') return undefined;
  return 'bad';
}

export function layerFailureText(layer: AcceptanceLayer) {
  return layer.failures?.length ? ' · ' + layer.failures.map(item => item.code).join('、') : '';
}

export function acceptanceHeadline(report?: AcceptanceReport | null) {
  if (!report) return '';
  if (report.status === 'PASSED') {
    const skipped = report.skipped_layers?.length ? `（${report.skipped_layers.join('、')} 已跳过：环境不可用）` : '';
    return '五层验收通过（L1 文件语法 → L5 浏览器流程）' + skipped;
  }
  return '验收未通过' + (report.failed_layer ? ' · 失败层级 ' + report.failed_layer : '');
}

export function acceptanceTone(report?: AcceptanceReport | null): 'ok' | 'bad' {
  return report?.status === 'PASSED' ? 'ok' : 'bad';
}

export function repairTaskTarget(task: RepairTask) {
  return task.module ?? task.node_id ?? '全局';
}

export function repairTaskTone(status: string): 'ok' | 'bad' | undefined {
  if (status === 'RESOLVED') return 'ok';
  if (status === 'FAILED') return 'bad';
  return undefined;
}
