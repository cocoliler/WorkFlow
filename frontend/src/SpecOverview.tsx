import type { Draft } from './discussions';

const fields = [
  ['background', '项目背景'], ['goals', '项目目标'], ['target_users', '目标用户'],
  ['technical_constraints', '技术约束'], ['development_constraints', '开发约束'],
  ['delivery_requirements', '交付要求'], ['acceptance_criteria', '整体验收条件'],
  ['confirmed_assumptions', '已确认假设'], ['supplemental_text', '补充说明'],
] as const;

export function SpecOverview({ content }: { content: Draft['content'] }) {
  return <div className="spec-overview">{fields.map(([key, title]) => {
    const value = content[key];
    const entries = Array.isArray(value) ? value.filter((entry): entry is string =>
      typeof entry === 'string' && !!entry.trim()) : [];
    const paragraph = typeof value === 'string' ? value.trim() : '';
    if (!paragraph && !entries.length) return null;
    return <section key={key}><h4>{title}</h4>{paragraph ? <p>{paragraph}</p>
      : <ul>{entries.map((entry, index) => <li key={index}>{entry}</li>)}</ul>}</section>;
  })}</div>;
}
