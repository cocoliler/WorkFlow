import type { InitialDraft } from './discussions';

export function workingDraftPresentation(draft: InitialDraft) {
  const content = draft.working_draft?.content;
  const questions = content?.open_questions ?? [];
  const blocking = questions.filter(item => item.category === 'blocking');
  const important = questions.filter(item => item.category === 'important');
  const visible = [...blocking, ...important.slice(0, Math.max(0, 2 - blocking.length))];
  const text = content?.positioning?.text;
  return {
    positioning: text?.trim() ? text : draft.content.positioning,
    assumption: content?.assumptions.find(item => item.text.trim()),
    questions: visible,
    remaining: blocking.length + important.length - visible.length,
    sources: [...new Set(draft.source_seqs)],
  };
}
