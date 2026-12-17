import { useState } from 'react';
import type { Draft } from './discussions';
import './RequirementConsolidation.css';

export function RequirementConsolidation({ draft, busy, submit }: {
  draft: Draft; busy: boolean; submit: (ids: string[]) => void;
}) {
  const [selected, setSelected] = useState<string[]>([]);
  const [filter, setFilter] = useState('all');
  const items = new Map(draft.content.requirements?.map(row => [row.id, row]));
  const options = draft.consolidation ?? [];
  const policies = options.filter(o => !o.target);
  const remaining = items.size - selected.length;
  if (!options.length) return null;
  return <details className="requirement-cleanup">
    <summary>整理 V{draft.version} 需求 · {options.length - policies.length} 条相似建议 · {policies.length} 条暂定策略</summary>
    <p>请核对差异。合并沿用保留项的正文和优先级，汇总双方的验收条件、模块和消息来源。暂定策略转入待裁决的设计决策。原稿仍可查看。</p>
    <div className="cleanup-tools">
      <select aria-label="筛选整理建议" value={filter} onChange={e => setFilter(e.target.value)}>
        <option value="all">全部建议</option><option value="merge">相似需求</option><option value="policy">暂定策略</option>
      </select>
      {policies.length > 0 && <button type="button" onClick={() => setSelected([...new Set([...selected, ...policies.map(o => o.id)])])}>选中全部暂定策略</button>}
      <button type="button" onClick={() => setSelected([])}>清空选择</button>
    </div>
    <div className="cleanup-list">
      {options.filter(o => filter === 'all' || (o.target ? 'merge' : 'policy') === filter).map(({id, target}) => {
        const row = items.get(id);
        const keep = target && items.get(target);
        if (!row) return null;
        return <article key={id}>
          <label><input type="checkbox" checked={selected.includes(id)} onChange={e =>
            setSelected(e.target.checked ? [...selected, id] : selected.filter(key => key !== id))} />
            {target ? '合并' : '转为待裁决策略'} · {id} · {row.priority}</label>
          <p>{row.text}</p>
          {keep && <><b>保留 {keep.id} · {keep.priority}</b><p>{keep.text}</p></>}
          <details><summary>核对验收条件与来源</summary>
            {[row, ...(keep ? [keep] : [])].map(r => <div key={r.id}>{r.id} · 消息 {r.source_seqs?.join('、')}
              <ul>{r.acceptance_criteria?.map((value, index) => <li key={index}>{value}</li>)}</ul></div>)}
          </details>
        </article>;
      })}
    </div>
    <div className="cleanup-tools"><span>已选 {selected.length} 条，正式需求 {items.size} → {remaining} 条</span>
      <button type="button" disabled={busy || !selected.length || !remaining} onClick={() => submit(selected)}>生成新版本并重新评审</button>
    </div>
  </details>;
}
