import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { AgentInlineText, DiscussionMessageText } from './DiscussionMessageText';
import { IssueEvidence, issueStatuses } from './IssueReferenceDialog';
import { api, discussionPath, type IssueDetail, type Session } from './discussions';

export function useChallengeIssues(sessionId: string | undefined, stateVersion: number | undefined) {
  const requests = useMemo(() => new Map<string, Promise<IssueDetail>>(), [sessionId, stateVersion]);

  return useCallback((issueId: string) => {
    const cached = requests.get(issueId);
    if (cached) return cached;
    const request = api<IssueDetail>(`${discussionPath(sessionId!)}/issues/${encodeURIComponent(issueId)}`)
      .catch(error => { requests.delete(issueId); throw error; });
    requests.set(issueId, request);
    return request;
  }, [sessionId, requests]);
}

export function ChallengeIssues({ ids, active, read, openIssue, locate, label, roleLabels, detailed, children }: {
  ids: string[];
  active?: Session['open_issues'];
  read: (id: string) => Promise<IssueDetail>;
  openIssue: (id: string) => void;
  locate: (seq: number) => void;
  label: (seq: number) => string;
  roleLabels: Readonly<Record<string, string>>;
  detailed: boolean;
  children: (hasCompleteIssues: boolean) => React.ReactNode;
}) {
  const target = useRef<HTMLDivElement>(null);
  const [visible, setVisible] = useState(false);
  const [details, setDetails] = useState<IssueDetail[]>([]);
  const missingIds = ids.filter(id => !active?.some(issue => issue.issue_id === id && issue.summary.trim())).join(',');
  useEffect(() => {
    const element = target.current;
    if (!element) return;
    const observer = new IntersectionObserver(([entry]) => {
      if (entry.isIntersecting) { setVisible(true); observer.disconnect(); }
    }, { root: element.closest('.thread'), rootMargin: '240px 0px' });
    observer.observe(element);
    return () => observer.disconnect();
  }, []);
  useEffect(() => {
    if (!visible || !missingIds) return;
    let current = true;
    void Promise.allSettled(missingIds.split(',').map(id => read(id))).then(results => {
      if (current) setDetails(results.flatMap(result => result.status === 'fulfilled' ? [result.value] : []));
    });
    return () => { current = false; };
  }, [visible, read, missingIds]);

  const entries = ids.map(id => active?.find(issue => issue.issue_id === id && issue.summary.trim()) ?? details.find(issue => issue.issue_id === id));
  const complete = entries.every(issue => issue?.summary.trim());
  return <div ref={target}>
    <ul className="challenge-issues" aria-label="关联质疑">{ids.map((id, index) => {
      const issue = entries[index];
      if (!issue) return <li key={id}><button type="button" onClick={() => openIssue(id)}>查看问题 {id}</button></li>;
      const sentences = /^(.+?[。！？])(?:\s*)([\s\S]+)$/u.exec(issue.summary);
      const title = sentences?.[1] ?? issue.summary;
      const severity = 'severity' in issue ? issue.severity : undefined;
      return <li key={id} className="challenge-issue">
        <header className="challenge-issue-title">
          <strong>{title.length > 96 ? `问题 ${id}` : detailed ? title : <AgentInlineText text={title} />}</strong>
          {severity === 'blocking' && <small data-severity={severity}>阻断</small>}
          <small>{issueStatuses[issue.status] ?? issue.status}</small>
        </header>
        {(title.length > 96 || sentences?.[2]) && <div className="challenge-description">
          <DiscussionMessageText text={title.length > 96 ? issue.summary : sentences![2]} agentProse={!detailed} />
        </div>}
        <details className="agent-message-details" open={detailed || undefined}>
          <summary>处理记录与依据</summary>
          {'assignee' in issue && issue.assignee && <div className="reading-meta">负责角色：{roleLabels[issue.assignee] ?? issue.assignee}</div>}
          <IssueEvidence issue={issue} locate={locate} label={label} />
          <button type="button" onClick={() => openIssue(id)}>问题记录 {id}</button>
        </details>
      </li>;
    })}</ul>
    {children(complete)}
  </div>;
}
