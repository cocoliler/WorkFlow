export type ProfileSelections = Record<string, string>;

type TargetKind = 'canonical' | 'browser';

function normalizedTarget(value: string) {
  return value.trim().replaceAll('\\', '/');
}

export function profileTargetProblem(value: string, kind: TargetKind) {
  const target = normalizedTarget(value);
  if (!target) return '请填写冻结产物中的相对路径。';
  if (target.length > 200) return '路径不能超过 200 个字符。';
  if (target !== value.replaceAll('\\', '/')) return '路径首尾不能包含空白。';
  if (target.startsWith('/') || target.includes(':')
    || target.split('/').some(part => !part || part === '.' || part === '..')
    || /[\u0000-\u001f\u007f]/.test(target)) {
    return '请填写产物包内的规范相对路径。';
  }
  if (kind === 'canonical' && !/\.(?:js|mjs|cjs)$/i.test(target)) {
    return 'canonical vector 目标必须是 JavaScript 产物。';
  }
  if (kind === 'browser' && !/\.html?$/i.test(target)) {
    return '浏览器 Profile 入口必须是 HTML 产物。';
  }
  return null;
}

export function canonicalProfileProblem(language: string | undefined, checkKind: string) {
  return language && language !== checkKind
    ? `此 Profile 需要 ${language} 静态校验，当前为 ${checkKind}。`
    : null;
}

export function profileBindings(selections: ProfileSelections, kind: TargetKind) {
  const targetKey = kind === 'canonical' ? 'target_path' : 'entry_path';
  return Object.entries(selections).map(([profile_id, value]) => ({
    profile_id,
    [targetKey]: normalizedTarget(value),
  }));
}
