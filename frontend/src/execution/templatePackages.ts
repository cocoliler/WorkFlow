export type TemplateVariableDefinition = {
  type: 'text' | 'identifier' | 'number' | 'boolean' | 'enum' | 'path' | 'json';
  source?: 'binding' | 'release';
  required: boolean;
  max_length?: number | null;
  values?: string[] | null;
  minimum?: number | null;
  maximum?: number | null;
  default?: unknown;
};

export type HostTemplatePack = {
  template_id: string;
  version: string;
  manifest_hash: string;
  schema_version: 'template-pack/v1' | 'template-pack/v2';
  kind: string[];
  description: string;
  compatibility: {
    languages: string[];
    capabilities: string[];
    artifact_formats: string[];
  };
  variables: Record<string, TemplateVariableDefinition>;
  workflow: {
    stages: string[];
    roles: string[];
    verification_profile_refs: string[];
    browser_entry_variable?: string | null;
  };
  files: { path: string; role: string; required: boolean }[];
  documents: { path: string; template: string; role: string }[];
};

export type TemplatePackSelections = Record<string, {
  selected: boolean;
  variables: Record<string, unknown>;
}>;

export function templateKey(pack: Pick<HostTemplatePack, 'template_id' | 'version'>) {
  return pack.template_id + '@' + pack.version;
}

export function initialTemplateValues(pack: HostTemplatePack) {
  const values: Record<string, unknown> = {};
  for (const [name, definition] of Object.entries(pack.variables)) {
    if (definition.source === 'release') continue;
    if ('default' in definition && definition.default !== null && definition.default !== undefined) {
      values[name] = definition.default;
    } else if (definition.type === 'boolean') values[name] = false;
  }
  return values;
}

export function templateVariableProblem(
  name: string, definition: TemplateVariableDefinition, value: unknown,
) {
  if (value === undefined || value === null || value === '') {
    return definition.required ? `${name} 为必填项。` : '';
  }
  if (definition.type === 'boolean') return typeof value === 'boolean' ? '' : `${name} 必须是布尔值。`;
  if (definition.type === 'number') {
    if (typeof value !== 'number' || !Number.isFinite(value)) return `${name} 必须是有限数字。`;
    if (definition.minimum !== null && definition.minimum !== undefined && value < definition.minimum) {
      return `${name} 不能小于 ${definition.minimum}。`;
    }
    if (definition.maximum !== null && definition.maximum !== undefined && value > definition.maximum) {
      return `${name} 不能大于 ${definition.maximum}。`;
    }
    return '';
  }
  if (definition.type === 'json') {
    try {
      const parsed = typeof value === 'string' ? JSON.parse(value) : value;
      return parsed === undefined ? `${name} 必须是 JSON。` : '';
    } catch {
      return `${name} 必须是有效 JSON。`;
    }
  }
  if (typeof value !== 'string' || !value.trim()) return `${name} 必须是非空文本。`;
  const limit = definition.max_length ?? (definition.type === 'identifier' ? 128 : 200);
  if (value.length > limit) return `${name} 不能超过 ${limit} 个字符。`;
  if (definition.type === 'enum' && !(definition.values ?? []).includes(value)) {
    return `${name} 不在允许值中。`;
  }
  if (definition.type === 'identifier' && !/^[A-Za-z_][A-Za-z0-9_.-]{0,127}$/.test(value)) {
    return `${name} 不是合法标识符。`;
  }
  if (definition.type === 'path') {
    const target = value.replaceAll('\\', '/');
    if (target.startsWith('/') || target.includes(':')
      || target.split('/').some(part => !part || part === '.' || part === '..')
      || /[\u0000-\u001f\u007f]/.test(target)) {
      return `${name} 必须是干净的相对路径。`;
    }
  }
  return '';
}

export function templateSelectionProblem(
  packs: HostTemplatePack[], selections: TemplatePackSelections,
) {
  for (const pack of packs) {
    const selection = selections[templateKey(pack)];
    if (!selection?.selected || pack.schema_version !== 'template-pack/v2') continue;
    for (const [name, definition] of Object.entries(pack.variables)) {
      if (definition.source === 'release') continue;
      const problem = templateVariableProblem(name, definition, selection.variables[name]);
      if (problem) return pack.template_id + '@' + pack.version + '：' + problem;
    }
  }
  return '';
}

export function templateCompatibilityProblem(
  pack: HostTemplatePack,
  actual: { languages?: string[]; capabilities?: string[]; artifact_formats?: string[] },
) {
  const fields = [
    ['languages', '语言'],
    ['capabilities', '能力'],
    ['artifact_formats', '工件格式'],
  ] as const;
  for (const [field, label] of fields) {
    const expected = pack.compatibility[field];
    const available = actual[field] ?? [];
    if (expected.length && !expected.some(value => available.includes(value))) {
      return `当前冻结计划没有兼容的${label}。`;
    }
  }
  return '';
}

function outboundValue(value: unknown, definition: TemplateVariableDefinition) {
  if (definition.type === 'json' && typeof value === 'string') return JSON.parse(value);
  return value;
}

export function selectedTemplateBindings(
  packs: HostTemplatePack[], selections: TemplatePackSelections,
) {
  return packs.flatMap(pack => {
    const selection = selections[templateKey(pack)];
    if (!selection?.selected) return [];
    const variables = Object.fromEntries(
      Object.entries(pack.variables)
        .filter(([, definition]) => definition.source !== 'release')
        .filter(([name]) => selection.variables[name] !== undefined)
        .map(([name, definition]) => [
          name, outboundValue(selection.variables[name], definition),
        ]),
    );
    return [{
      template_id: pack.template_id,
      version: pack.version,
      ...(pack.schema_version === 'template-pack/v2' ? { variables } : {}),
    }];
  });
}
