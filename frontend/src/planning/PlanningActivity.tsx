import { useEffect, useState } from 'react';
import { api } from '../apiClient';

type EventRow = { event_id: string; event_type: string;
  payload: { phase?: string; state?: string; unit?: string; status?: string } };
type EventPage = { items: EventRow[]; next_cursor: number; has_more: boolean };
const phases: Record<string, string> = {
  understanding: '读取项目设计', blueprint: '构建实施骨架', modules: '细化工作包',
  reconciliation: '协调依赖并校验', repair: '局部修复', completed: '校验完成',
  needs_input: '等待补充', failed: '阶段失败',
};
const terminal: Record<string, string> = {
  SUCCEEDED: '候选计划已生成', FAILED: '规划失败', CANCELED: '规划已取消', NEEDS_INPUT: '等待补充信息',
};

function eventLabel(row: EventRow, units: Record<string, string>): string | null {
  if (row.event_type === 'planning.queued') return '规划已排队';
  if (row.event_type === 'planning.started') return '开始规划';
  if (row.event_type === 'planning.finished') return terminal[row.payload.status ?? ''] ?? '规划已结束';
  const { phase, state, unit } = row.payload;
  if (!phase || !state || ['rejected', 'repairing'].includes(state)) return null;
  const label = phases[phase];
  const name = unit && units[unit];
  if (name) return state === 'validated' ? name + ' · 已校验' : label + ' · ' + name;
  return label ?? null;
}

export function PlanningActivity({ root, runId, active, units }: {
  root: string; runId: string; active: boolean; units: Record<string, string>;
}) {
  const [rows, setRows] = useState<EventRow[]>([]);
  const [error, setError] = useState('');
  useEffect(() => {
    const abort = new AbortController();
    let cursor = 0;
    let timer: number | undefined;
    setRows([]);
    setError('');
    async function refresh() {
      try {
        const received: EventRow[] = [];
        let more: boolean;
        do {
          const page = await api<EventPage>(root + '/planning-runs/' + runId + '/activity?after=' + cursor,
            undefined, undefined, abort.signal);
          cursor = page.next_cursor;
          received.push(...page.items);
          more = page.has_more;
        } while (more && !abort.signal.aborted);
        if (!abort.signal.aborted) {
          setRows(current => [...current, ...received]);
          setError('');
        }
      } catch (cause) {
        if (!abort.signal.aborted) setError(cause instanceof Error ? cause.message : '无法读取规划活动');
      } finally {
        if (active && !abort.signal.aborted) timer = window.setTimeout(refresh, 1500);
      }
    }
    void refresh();
    return () => { abort.abort(); window.clearTimeout(timer); };
  }, [root, runId, active]);

  const entries = rows.flatMap(row => {
    const label = eventLabel(row, units);
    return label ? [{ ...row, label }] : [];
  }).filter((row, index, all) => index === 0 || row.label !== all[index - 1].label);
  return <details className="planning-activity" open aria-label="规划活动记录">
    <summary>规划活动</summary>
    {error && <p role="status">{error}</p>}
    <ol>{entries.slice(-15).map(row => <li key={row.event_id}>{row.label}</li>)}</ol>
  </details>;
}
