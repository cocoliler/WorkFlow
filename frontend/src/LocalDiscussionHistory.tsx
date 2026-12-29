import { useCallback, useEffect, useRef, useState } from 'react';
import { ApiError, api, type LocalDiscussion, type LocalDiscussionPage } from './discussions';
import { ComposerMenu } from './ComposerMenu';
import { mergeHistory, sessionTitle } from './sidebarModel';
import { SidebarIcon } from './SidebarIcon';

const updatedLabel = new Intl.DateTimeFormat('zh-CN', { month: 'numeric', day: 'numeric' });
const nameCacheKey = 'design-room.discussion-titles';

function readTitles(): Record<string, string> {
  try {
    const entries: unknown = JSON.parse(localStorage.getItem(nameCacheKey) ?? '{}');
    if (!entries || typeof entries !== 'object' || Array.isArray(entries)) return {};
    return Object.fromEntries(Object.entries(entries).filter(([, value]) => typeof value === 'string'));
  }
  catch { return {}; }
}

export function LocalDiscussionHistory({ projectId, activeId, activeDiscussion, activeDraftName, query, labels, disabled, onOpen, onDelete }: {
  projectId: string;
  activeId: string | null;
  activeDiscussion?: LocalDiscussion;
  activeDraftName?: string;
  query: string;
  labels: Record<string, string>;
  disabled: boolean;
  onOpen: (discussion: LocalDiscussion) => void;
  onDelete: (discussion: LocalDiscussion) => Promise<void>;
}) {
  const [page, setPage] = useState<LocalDiscussionPage>({ items: [], next_cursor: null });
  const [names, setNames] = useState(readTitles);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState('');
  const [feedback, setFeedback] = useState<{ kind: 'status' | 'alert'; text: string } | null>(null);
  const request = useRef<AbortController | null>(null);
  const failedCursor = useRef<string | undefined>(undefined);
  const deleted = useRef(new Set<string>());
  const needle = query.trim().toLocaleLowerCase();

  const load = useCallback(async (cursor?: string) => {
    request.current?.abort();
    const controller = new AbortController();
    request.current = controller;
    setLoading(true);
    setError('');
    const params = new URLSearchParams({ limit: '20', project_id: projectId });
    if (cursor) params.set('cursor', cursor);
    try {
      const next = await api<LocalDiscussionPage>(`/discussions?${params}`, undefined, undefined, controller.signal);
      if (controller.signal.aborted) return;
      setPage((current) => {
        const items = cursor ? [...new Map([...current.items, ...next.items].map(item => [item.id, item])).values()] : next.items;
        return { ...next, items: items.filter(item => !deleted.current.has(item.id)) };
      });
    } catch {
      if (!controller.signal.aborted) {
        failedCursor.current = cursor;
        setError('暂时无法读取会话。');
      }
    } finally {
      if (!controller.signal.aborted) setLoading(false);
    }
  }, [projectId]);

  useEffect(() => {
    void load();
    return () => request.current?.abort();
  }, [activeId, load]);

  useEffect(() => {
    if (!needle || loading || error || !page.next_cursor) return;
    void load(page.next_cursor);
  }, [needle, loading, error, page.next_cursor, load]);

  useEffect(() => {
    if (!activeId || !activeDraftName || names[activeId] === activeDraftName) return;
    const next = { ...names };
    delete next[activeId];
    next[activeId] = activeDraftName;
    const recent = Object.fromEntries(Object.entries(next).slice(-200));
    setNames(recent);
    try { localStorage.setItem(nameCacheKey, JSON.stringify(recent)); }
    catch { /* The title is still available in this tab. */ }
  }, [activeId, activeDraftName, names]);

  async function remove(item: LocalDiscussion, title: string) {
    if (!window.confirm(`删除「${title}」？此会话将从会话列表移除。`)) return;
    setFeedback(null);
    try {
      await onDelete(item);
      deleted.current.add(item.id);
      setPage(current => ({ ...current, items: current.items.filter(discussion => discussion.id !== item.id) }));
      setFeedback({ kind: 'status', text: '会话已删除。' });
    } catch (error) {
      setFeedback({ kind: 'alert', text: error instanceof ApiError ? error.message : '删除失败，请重试。' });
    }
  }

  async function copy(title: string) {
    try {
      await navigator.clipboard.writeText(title);
      setFeedback({ kind: 'status', text: '已复制标题。' });
    } catch {
      setFeedback({ kind: 'alert', text: '无法访问剪贴板。' });
    }
  }

  const rows = mergeHistory(page.items, activeDiscussion).map(item => ({
    item, title: sessionTitle(item.title, (item.id === activeId ? activeDraftName : undefined) ?? names[item.id]),
  })).filter(({ item, title }) => !needle || `${title} ${item.title}`.toLocaleLowerCase().includes(needle));

  const groups = new Map<string, typeof rows>();
  for (const row of rows) {
    const id = row.item.project_id;
    const group = groups.get(id);
    if (group) group.push(row);
    else groups.set(id, [row]);
  }
  const [historyOpen, setHistoryOpen] = useState(false);
  return <section className="local-discussions" aria-label="项目历史">
    <h3>{needle ? '搜索结果' : '项目讨论'}</h3>
    {[...groups].map(([id, group]) => <section key={id} className="project-history-group" data-project-id={id}>
      {groups.size > 1 && <h4 title={id}>{id === projectId ? '当前项目' : group[0].title}</h4>}
      <ul>{group.map(({ item, title: name }, index) => {
      if (index && !needle && !historyOpen && item.id !== activeId) return null;
      const current = activeId === item.id;
      const status = labels[item.status] ?? item.status;
      const title = group.some(other => other.item.id !== item.id && other.title === name)
        ? `${status} · ${item.round_no} 轮` : name;
      return <li className="history-row" key={item.id}>
        <button className="history-open" type="button" disabled={disabled} aria-current={current ? 'page' : undefined}
          aria-label={title === name ? name : title + " · " + name} aria-description={status} title={item.title || title} onClick={() => onOpen(item)}>
          <SidebarIcon kind="chat" />
          <span className="history-content"><span className="history-title">{title}</span>
            <span className="history-meta"><span>{title === name ? `${status} · ${item.round_no} 轮` : name}</span>{item.updated_at && <time dateTime={item.updated_at}>
              {updatedLabel.format(new Date(item.updated_at))}
            </time>}</span>
          </span>
        </button>
        <ComposerMenu label={`会话操作：${title}`} title="会话操作" className="history-actions" placement="auto" disabled={disabled}
          trigger={<SidebarIcon kind="more" />} commands={[
            { id: 'copy', label: '复制标题', run: () => void copy(name) },
            { id: 'delete', label: '删除会话', danger: true, run: () => void remove(item, title) },
          ]} />
      </li>;
      })}</ul>
      {!needle && group.length > 1 && <button type="button" className="history-more quiet-control"
        aria-expanded={historyOpen} onClick={() => setHistoryOpen(value => !value)}>
        {historyOpen ? '收起历史讨论' : `历史讨论（${group.length - 1}）`}</button>}
    </section>)}
    {loading && <p role="status">{needle ? '正在搜索会话…' : '正在读取会话…'}</p>}
    {!loading && !error && !rows.length && <p>{needle ? '没有匹配的会话。' : '还没有协作会话。'}</p>}
    {feedback && <p role={feedback.kind}>{feedback.text}</p>}
    {error && <p role="alert">{error} <button type="button" onClick={() => void load(failedCursor.current)}>重试</button></p>}
    {!needle && page.next_cursor && !error && <button className="history-more quiet-control" type="button" disabled={loading}
      onClick={() => void load(page.next_cursor!)}>查看更多</button>}
  </section>;
}
