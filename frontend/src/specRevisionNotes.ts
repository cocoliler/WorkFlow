import { useEffect, useState } from 'react';

export type NoteScope = { session_id: string; draft_id: string; base_revision: number };
export type RevisionNote = NoteScope & { requirement_id: string; comment: string };
const memory = new Map<string, RevisionNote[]>();
const eventName = 'spec-revision-notes';
const notesKey = (scope: NoteScope) => 'discussion.review-notes.' + JSON.stringify([scope.session_id, scope.draft_id, scope.base_revision]);

function load(scope: NoteScope): RevisionNote[] {
  const key = notesKey(scope);
  if (memory.has(key)) return memory.get(key)!;
  try {
    const value: unknown = JSON.parse(sessionStorage.getItem(key) ?? '[]');
    return Array.isArray(value) ? value.filter(n => n && n.session_id === scope.session_id &&
      n.draft_id === scope.draft_id && n.base_revision === scope.base_revision &&
      typeof n.requirement_id === 'string' && typeof n.comment === 'string' && n.comment.trim()) : [];
  } catch { return []; }
}

export function hasRevisionNotes(scope: NoteScope) {
  return load(scope).length > 0;
}

function save(scope: NoteScope, notes: RevisionNote[]) {
  const key = notesKey(scope);
  memory.set(key, notes);
  let persisted = true;
  try {
    if (notes.length) sessionStorage.setItem(key, JSON.stringify(notes));
    else sessionStorage.removeItem(key);
  } catch { persisted = false; }
  window.dispatchEvent(new CustomEvent(eventName, { detail: { key, notes, persisted } }));
}

export function revisionReason(text: string, notes: RevisionNote[]) {
  return [text.trim(), notes.map(n => n.requirement_id + ' · ' + n.comment).join('\n')].filter(Boolean).join('\n\n');
}

export function discardSubmittedNotes(notes: RevisionNote[]) {
  if (!notes.length) return;
  const scope = notes[0];
  save(scope, load(scope).filter(note => !notes.some(submitted =>
    submitted.requirement_id === note.requirement_id && submitted.comment === note.comment)));
}

// The caller keys each requirements view by revision.
export function useRevisionNotes(scope: NoteScope) {
  const key = notesKey(scope);
  const [notes, setNotes] = useState(() => load(scope));
  const [warning, setWarning] = useState('');
  useEffect(() => {
    function changed(event: Event) {
      const { key: updatedKey, notes, persisted } = (event as CustomEvent).detail;
      if (updatedKey !== key) return;
      setNotes(notes);
      setWarning(persisted ? '' : '浏览器无法跨刷新保存意见。');
    }
    window.addEventListener(eventName, changed);
    return () => window.removeEventListener(eventName, changed);
  }, [key]);
  function update(id: string, comment: string) {
    const next = notes.filter(n => n.requirement_id !== id);
    if (comment.trim()) next.push({ ...scope, requirement_id: id, comment: comment.trim() });
    save(scope, next);
  }
  return { notes, update, warning };
}
