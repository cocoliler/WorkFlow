import { useEffect, useRef, useState } from 'react';
import { api, discussionPath } from './discussions';
import type { IssueDetail } from './discussions';

export const issueStatuses: Record<string, string> = { open: '待处理', answered: '已回应', user_decided: '用户已裁决', closed: '已关闭', deferred: '暂缓 · 待验证' };

export function IssueEvidence({ issue, locate, label }: {
  issue: Pick<IssueDetail, 'status' | 'source_seqs'> & Partial<IssueDetail>;
  locate: (seq: number) => void;
  label?: (seq: number) => string;
}) {
  const sourceLabel = (seq: number) => label?.(seq) ?? `#${seq}`;
  return <div className="issue-evidence">
    {issue.closure_condition && <div><strong>关闭条件</strong><p>{issue.closure_condition}</p></div>}
    {!!issue.draft_refs?.length && <div className="references"><span>关联条目</span>{issue.draft_refs.map(id =>
      <code key={id}>{id}</code>)}</div>}
    {!!issue.source_seqs.length && <div className="references"><span>来源消息</span>{issue.source_seqs.map(seq =>
      <button key={seq} type="button" onClick={() => locate(seq)}>{sourceLabel(seq)}</button>)}</div>}
    {(issue.response_seq != null || issue.closed_by_seq != null) && <div className="references">
      {issue.response_seq != null && <button type="button" onClick={() => locate(issue.response_seq!)}>回应 {sourceLabel(issue.response_seq)}</button>}
      {issue.closed_by_seq != null && <button type="button" onClick={() => locate(issue.closed_by_seq!)}>
        {issue.status === 'deferred' ? '暂缓依据' : '关闭记录'} {sourceLabel(issue.closed_by_seq)}
      </button>}
    </div>}
  </div>;
}

export function IssueReferenceDialog({ sessionId, issueId, related, onClose, locate, label }: {
  sessionId: string;
  issueId: string;
  related: number[];
  onClose: () => void;
  label: (seq: number) => string;
  locate: (seq: number) => void;
}) {
  const dialog = useRef<HTMLDialogElement>(null);
  const [issue, setIssue] = useState<IssueDetail | null>(null);
  const [error, setError] = useState('');

  useEffect(() => { if (!dialog.current?.open) dialog.current?.showModal(); }, []);

  useEffect(() => {
    const controller = new AbortController();
    void api<IssueDetail>(`${discussionPath(sessionId)}/issues/${encodeURIComponent(issueId)}`, undefined, undefined, controller.signal)
      .then((result) => { if (!controller.signal.aborted) setIssue(result); })
      .catch((cause) => { if (!controller.signal.aborted) setError(cause instanceof Error ? cause.message : '无法读取问题详情'); });
    return () => controller.abort();
  }, [sessionId, issueId]);

  function jump(seq: number) {
    dialog.current?.close();
    locate(seq);
  }

  return <dialog ref={dialog} className="task-dialog issue-dialog" aria-labelledby="issue-reference-title" onClose={onClose}>
    <header className="task-dialog-header">
      <div><h2 id="issue-reference-title">问题 {issueId}</h2>
        {issue && <p>{issueStatuses[issue.status] ?? issue.status} · 输入 v{issue.input_version}</p>}
      </div>
      <button type="button" onClick={() => dialog.current?.close()}>关闭</button>
    </header>
    {issue ? <>
      <p className="issue-summary">{issue.summary}</p>
      <IssueEvidence issue={issue} locate={jump} label={label} />
    </> : error ? <p className="issue-summary" role="alert">{error}</p> : <p className="issue-summary" role="status">正在读取问题…</p>}
    {error && !!related.length && <><h3>关联消息</h3><div className="references">{related.map((seq) =>
      <button key={seq} type="button" onClick={() => jump(seq)}>消息 #{seq}</button>)}</div></>}
  </dialog>;
}
