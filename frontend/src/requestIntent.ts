const uuid = /^[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}$/i;

export function pendingRequestKey(memory: Map<string, unknown>, slot: string) {
  const remembered = memory.get(slot);
  if (typeof remembered === 'string') return remembered;
  let saved: string | null = null;
  try { saved = sessionStorage.getItem(slot); } catch { /* Use workspace memory. */ }
  const key = saved && uuid.test(saved) ? saved : crypto.randomUUID();
  memory.set(slot, key);
  try { sessionStorage.setItem(slot, key); } catch { /* Use workspace memory. */ }
  return key;
}

export function finishRequestIntent(memory: Map<string, unknown>, slot: string) {
  memory.delete(slot);
  try { sessionStorage.removeItem(slot); } catch { /* The request was already confirmed. */ }
}
