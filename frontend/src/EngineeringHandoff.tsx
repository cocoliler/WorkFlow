import { useEffect, useState } from 'react';
import { engineeringBlockers } from './designReview';
import { api, discussionPath } from './discussions';

type Gap = { rule_id?: string; evidence_refs?: number[]; gap_id: string; description: string; target_object_refs: string[] };
type Submission = {
  submission_id: string; status: string; error_code: string | null; project_id: string; expected_revision: number;
  spec_revision: number | null; planning?: { url?: string; input_path?: string; spec_revision_id: string };
};
export type EngineeringStatus = { draft_id: string; input_version: number;
  state_version: number; current: boolean; planning_preview: boolean; review_verdict: string | null;
  review_accepted: boolean; signed: boolean; report_id: string | null; blockers: Gap[]; advisories: Gap[];
  handoff_ready: boolean; bundle_ready: boolean; destination_configured: boolean; submissions: Submission[];
  local_project_id?: string | null;
  spec_revision?: number | null;
};

const failure = (item: Submission) => ({
  CONFLICT: '下游版本已有变化。核对下游当前版本后，再填写新的期望版本。',
  PENDING: '尚未收到确认。请使用原项目和期望版本重试。',
  VERIFY_FAILED: '下游回执与签收正文不一致。请使用原参数重试核对。',
  FAILED: '下游拒绝提交。请核对项目及错误码后重试。',
}[item.status] ?? item.status);
const sectionNames: Record<string, string> = { delivery_requirements: '交付要求', technical_constraints: '技术约束', requirements: '需求' };

export function EngineeringHandoff({ sessionId, draftId, stateVersion, shared, checkRevision, busy, onRequirement, onGapCheck }: {
  shared?: { status?: EngineeringStatus }; sessionId: string; draftId: string; stateVersion: number; checkRevision?: number; busy: boolean;
  onRequirement: (id: string) => void; onGapCheck?: () => void;
}) {
  const base = discussionPath(sessionId);
  const path = `${base}/drafts/${encodeURIComponent(draftId)}/engineering-handoff`;
  const [historic, setStatus] = useState<EngineeringStatus>();
  const status = shared ? shared.status : historic;
  const [refresh, setRefresh] = useState(0);
  const [working, setWorking] = useState(false);
  const [error, setError] = useState('');
  const [project, setProject] = useState('');
  const [revision, setRevision] = useState('0');
  const receipt = status?.submissions[0];
  const disabled = busy || working || !!status && stateVersion !== status.state_version;

  useEffect(() => {
    if (shared) return;
    const controller = new AbortController();
    void api<EngineeringStatus>(path, undefined, undefined, controller.signal).then(setStatus).catch(cause => {
      if (!controller.signal.aborted) setError(cause instanceof Error ? cause.message : '获取交接状态失败');
    });
    return () => controller.abort();
  }, [path, stateVersion, refresh, checkRevision, !!shared]);

  async function run(action: 'check' | 'prepare' | 'submit') {
    if (disabled || !status) return;
    setWorking(true);
    setError('');
    try {
      if (action === 'check') {
        await api(`${base}/spec-gaps`, { kind: 'candidate', depth: 'handoff_ready', automatic: true, semantic: false,
          expected_state_version: status.state_version }, crypto.randomUUID());

      } else {
        await api(path, { action, expected_state_version: status.state_version, report_id: status.report_id,
          ...(action === 'submit' ? { project_id: status.local_project_id ?? project.trim(), expected_revision: status.spec_revision ? status.spec_revision - 1 : Number(revision) } : {}) },
        crypto.randomUUID(), undefined, undefined, 45000);
      }
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : '工程交接操作失败');
    } finally {
      onGapCheck?.();
      setWorking(false);
      setRefresh(value => value + 1);
    }
  }

  return <section className="draft-context engineering-handoff" aria-label="开发就绪与工程交接">
    <h4>开发就绪与工程交接</h4>
    {error && <p role="alert">{error} <button type="button" onClick={() => { setError(''); onGapCheck?.(); setRefresh(value => value + 1); }}>刷新</button></p>}
    {status && <>
      <p role="status">{status.handoff_ready ? '可正式交接'
        : status.blockers.length ? engineeringBlockers(status.blockers.length)
        : !status.report_id ? '尚未检查此版本'
        : !status.review_accepted ? '待通过独立评审'
        : !status.signed ? '工程预检通过，签收后可继续' : '待核对工程交接条件'}</p>
      {!status.signed && status.planning_preview && <p className="room-meta">可试验性规划，正式交接需完成评审、签收和工程检查。</p>}
      {status.signed && !status.handoff_ready && !status.destination_configured && <p>交接目的端尚未配置。</p>}
      {!status.handoff_ready && !!status.blockers.length && <ul>{status.blockers.map(gap => <li key={gap.gap_id}>{gap.description}
        {gap.target_object_refs.map(id => <button type="button" key={id} onClick={() => onRequirement(id)}>
          {sectionNames[id] ?? id}
        </button>)}
      </li>)}</ul>}
      {!!status.advisories.length && <details><summary>可延期建议 · {status.advisories.length}</summary>
        <ul>{status.advisories.map(gap => <li key={gap.gap_id}>{gap.description}</li>)}</ul>
      </details>}
      <div className="action-row">
        {status.current && !status.bundle_ready && <button type="button" disabled={disabled}
          onClick={() => void run('check')}>{status.report_id ? '重新检查开发就绪度' : '检查开发就绪度'}</button>}
        {status.handoff_ready && !status.bundle_ready && <button type="button" disabled={disabled}
          onClick={() => void run('prepare')}>生成交接包</button>}
        {status.bundle_ready && <a href={`/api/v1${path}/bundle`} download>导出工程交接包</a>}
      </div>
      {receipt && (receipt.status === 'SUCCEEDED'
        ? <p>{status.local_project_id ? '项目规划模块' : 'SE-lib'}已接收 v{receipt.spec_revision}。{receipt.planning?.url
          ? <a href={receipt.planning.url} target="_blank" rel="noreferrer">进入任务规划</a>
          : receipt.planning?.input_path && status.local_project_id
            ? <a href={receipt.planning.input_path} target="_blank" rel="noreferrer">读取规划输入</a>
            : <>规划规格 ID <code>{receipt.planning?.spec_revision_id}</code></>}</p>
        : <p role="status">{failure(receipt)} {receipt.error_code && <code>{receipt.error_code}</code>} 本地签收与交接包已保存。</p>)}
      {status.handoff_ready && status.destination_configured && receipt?.status !== 'SUCCEEDED' &&
        <details><summary>{status.local_project_id ? '正式交接至项目规划' : '正式交接至 SE-lib'}</summary>
          <form className="live-form" onSubmit={event => { event.preventDefault(); void run('submit'); }}>
            {!status.local_project_id && <label>下游项目 ID<input value={project} required onChange={event => setProject(event.target.value)} /></label>}
            {status.spec_revision ? <p>签收规格 v{status.spec_revision}</p> :
              <label>下游期望规格版本<input type="number" min="0" step="1" required value={revision}
                onChange={event => setRevision(event.target.value)} /></label>}
            {receipt && <button type="button" onClick={() => {
              setProject(receipt.project_id); setRevision(String(receipt.expected_revision));
            }}>填入上次提交参数</button>}
            <button type="submit" disabled={disabled}>确认正式交接</button>
          </form>
        </details>}
      {status.handoff_ready && !status.destination_configured && <p className="room-meta">SE-lib 地址尚未配置，可导出交接包。</p>}
    </>}
  </section>;
}
