import { useState } from 'react';

export type NoteScope = { session_id: string; draft_id: string; base_revision: number };
export type RevisionNote = NoteScope & { requirement_id: string; comment: string };

// The caller keys the requirements view by revision. Storage survives filtering,
// tab changes and page reloads, and is private to this browser tab.
export function useRevisionNotes(scope: NoteScope) {
  const key = 'discussion.review-notes.' + JSON.stringify([scope.session_id, scope.draft_id, scope.base_revision]);
  const [notes, setNotes] = useState<RevisionNote[]>(() => {
    try {
      const value: unknown = JSON.parse(sessionStorage.getItem(key) ?? '[]');
      return Array.isArray(value) ? value.filter(n => n && n.session_id === scope.session_id &&
        n.draft_id === scope.draft_id && n.base_revision === scope.base_revision &&
        typeof n.requirement_id === 'string' && typeof n.comment === 'string' && n.comment.trim()) : [];
    } catch { return []; }
  });
  const [warning, setWarning] = useState('');
  function save(next: RevisionNote[]) {
    setNotes(next);
    try {
      if (next.length) sessionStorage.setItem(key, JSON.stringify(next));
      else sessionStorage.removeItem(key);
      setWarning('');
    } catch { setWarning('浏览器无法暂存意见，请在离开此视图前汇总。'); }
  }
  function update(id: string, comment: string) {
    const next = notes.filter(n => n.requirement_id !== id);
    if (comment.trim()) next.push({ ...scope, requirement_id: id, comment: comment.trim() });
    save(next);
  }
  return { notes, update, clear: () => save([]), warning };
}
