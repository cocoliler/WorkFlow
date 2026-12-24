import type { Draft } from './discussions';
import { compareRequirements, describeRevision } from './specDiff';

const states = { added: '+ 新增', removed: '− 移除', modified: '~ 修改', unchanged: '未变化' };
const fieldLabels = { text: '正文', priority: '优先级', kind: '需求类型' };
const values: Record<string, string> = { must: '必须', should: '建议', could: '可选', functional: '功能需求', nonfunctional: '非功能需求' };

export function SpecChanges({ previous, draft, locate, show }: {
  previous: Draft; draft: Draft; locate: (seq: number) => void; show: (id: string, draftId: string) => void;
}) {
  const entries = compareRequirements(previous.content.requirements ?? [], draft.content.requirements ?? []);
  const { summary, counts, destinations } = describeRevision(entries, draft.content.requirement_changes);
  const changed = entries.filter(entry => entry.status !== 'unchanged');
  const untouched = entries.filter(entry => entry.status === 'unchanged');
  return <div className="spec-changes">
    <p className="spec-meta">v{previous.version} → v{draft.version} · {changed.length} 项变化</p>
    <p>{summary}</p>
    {!!destinations.size && <p className="spec-meta">移出项去向　{Object.entries(counts)
      .map(([label, n]) => label + ' ' + n + ' 条').join(' · ')}</p>}
    {!changed.length && <p>此版本的需求结构与父版本一致。</p>}
    {changed.map(entry => <section key={entry.id}>
      <header><strong>{entry.id}</strong><span data-diff={entry.status}>{states[entry.status]}</span></header>
      {entry.status === 'removed' && <p className="spec-meta">{destinations.get(entry.id)?.label}
        {destinations.get(entry.id)?.reason && ' · ' + destinations.get(entry.id)?.reason}</p>}
      {entry.status !== 'modified' ? <p>{entry.after?.text ?? entry.before?.text}</p> : entry.fields.map(field => {
        const before = entry.before?.[field] ?? '未记录';
        const after = entry.after?.[field] ?? '未记录';
        return <div key={field} className="spec-diff-field"><strong>{fieldLabels[field]}</strong>
          <p data-diff="removed">− {values[before] ?? before}</p><p data-diff="added">+ {values[after] ?? after}</p></div>;
      })}
      {!!(entry.added.length || entry.removed.length || entry.reordered) && <div className="spec-diff-field"><strong>验收条件</strong>
        {entry.removed.map((text, index) => <p key={'old-' + index} data-diff="removed">− {text}</p>)}
        {entry.added.map((text, index) => <p key={'new-' + index} data-diff="added">+ {text}</p>)}
        {entry.reordered && <p>↕ 保留的验收条件顺序有调整</p>}
      </div>}
      {entry.lineage && <p className="spec-meta">追溯关系有变化</p>}
      <details><summary>查看版本依据</summary>
        {([[previous, entry.before], [draft, entry.after]] as const).filter(([, item]) => item).map(([version, item]) =>
          <div key={version.draft_id} className="references">
            <button onClick={() => show(entry.id, version.draft_id)}>v{version.version} · {entry.id}</button>
            {item?.source_seqs?.length ? item.source_seqs.map(seq =>
              <button key={seq} onClick={() => locate(seq)} aria-label={'定位来源消息 ' + seq}>#{seq}</button>)
              : <span>此版本未记录来源</span>}
          </div>)}
      </details>
    </section>)}
    {!!untouched.length && <details><summary>查看 {untouched.length} 项未变化需求</summary>
      <ul>{untouched.map(entry => <li key={entry.id}><button type="button" onClick={() => show(entry.id, draft.draft_id)}>{entry.id}</button> {entry.after?.text}</li>)}</ul>
    </details>}
  </div>;
}
