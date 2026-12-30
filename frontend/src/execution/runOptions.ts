export type CheckKind = 'python' | 'json' | 'javascript';

export function parseRequiredNames(value: string, kind: CheckKind): string[] | null {
  const names = value.split(/[,，]/).map(name => name.trim()).filter(Boolean);
  const allowed = kind === 'python'
    ? /^[A-Za-z_][A-Za-z0-9_]{0,63}$/
    : kind === 'javascript'
      ? /^[A-Za-z_$][A-Za-z0-9_$]{0,63}$/
      : /^[A-Za-z_][A-Za-z0-9_-]{0,63}$/;
  if (names.length > 16 || new Set(names).size !== names.length || names.some(name => !allowed.test(name))) return null;
  return names;
}
