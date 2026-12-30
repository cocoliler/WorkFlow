import {
  initialTemplateValues, templateKey, type HostTemplatePack,
  type TemplatePackSelections, type TemplateVariableDefinition,
} from './templatePackages';

type Props = {
  packs: HostTemplatePack[];
  selections: TemplatePackSelections;
  busy: boolean;
  error: string;
  onChange: (value: TemplatePackSelections) => void;
};

function variableInput(
  name: string, definition: TemplateVariableDefinition, value: unknown,
  disabled: boolean, change: (value: unknown) => void,
) {
  if (definition.type === 'boolean') {
    return <label className="execution-check" key={name}>
      <input type="checkbox" checked={value === true} disabled={disabled}
        onChange={event => change(event.target.checked)} />
      <code>{name}</code>
    </label>;
  }
  if (definition.type === 'enum') {
    return <label className="execution-field" key={name}><code>{name}</code>
      <select value={typeof value === 'string' ? value : ''} disabled={disabled}
        onChange={event => change(event.target.value)}>
        <option value="">请选择</option>
        {(definition.values ?? []).map(option => <option key={option} value={option}>{option}</option>)}
      </select>
    </label>;
  }
  if (definition.type === 'json') {
    return <label className="execution-field" key={name}><code>{name}</code>
      <textarea rows={3} disabled={disabled} spellCheck={false}
        value={typeof value === 'string' ? value : JSON.stringify(value ?? null)}
        onChange={event => change(event.target.value)} />
    </label>;
  }
  return <label className="execution-field" key={name}><code>{name}</code>
    <input type={definition.type === 'number' ? 'number' : 'text'} disabled={disabled}
      maxLength={definition.max_length ?? undefined}
      value={typeof value === 'number' || typeof value === 'string' ? String(value) : ''}
      onChange={event => change(
        definition.type === 'number' && event.target.value !== ''
          ? Number(event.target.value) : event.target.value,
      )} />
  </label>;
}

export function TemplatePackSelector({ packs, selections, busy, error, onChange }: Props) {
  function toggle(pack: HostTemplatePack, selected: boolean) {
    const key = templateKey(pack);
    const next = { ...selections };
    if (selected) {
      const singleKinds = pack.kind.filter(kind => kind === 'scaffold' || kind === 'documentation');
      for (const [otherKey, selection] of Object.entries(next)) {
        if (!selection.selected || otherKey === key) continue;
        const other = packs.find(item => templateKey(item) === otherKey);
        if (other && singleKinds.some(kind => other.kind.includes(kind))) {
          next[otherKey] = { ...selection, selected: false };
        }
      }
      next[key] = {
        selected: true,
        variables: selections[key]?.variables ?? initialTemplateValues(pack),
      };
    } else next[key] = { selected: false, variables: selections[key]?.variables ?? {} };
    onChange(next);
  }

  function changeVariable(pack: HostTemplatePack, name: string, value: unknown) {
    const key = templateKey(pack);
    const current = selections[key] ?? { selected: true, variables: initialTemplateValues(pack) };
    onChange({
      ...selections,
      [key]: {
        selected: true,
        variables: { ...current.variables, [name]: value },
      },
    });
  }

  return <details className="execution-workflow-input">
    <summary>版本化工程模板（可选）</summary>
    <p>模板版本和摘要由宿主冻结。v1 模板只用于来源记录；v2 模板可提供宿主文件、只读基线、验证 Profile 和最终文档。</p>
    {packs.map(pack => {
      const key = templateKey(pack);
      const selected = selections[key]?.selected === true;
      const bindingVariables = Object.entries(pack.variables)
        .filter(([, definition]) => definition.source !== 'release');
      const releaseVariables = Object.entries(pack.variables)
        .filter(([, definition]) => definition.source === 'release');
      return <fieldset className="execution-profile-group" key={key}>
        <legend>{pack.template_id}@{pack.version}</legend>
        <label className="execution-check">
          <input type="checkbox" checked={selected} disabled={busy}
            onChange={event => toggle(pack, event.target.checked)} />
          <span><strong>{pack.description}</strong>
            <small>{pack.kind.join(' / ')} · {pack.schema_version} · <code>{pack.manifest_hash.slice(0, 19)}…</code></small>
          </span>
        </label>
        {selected && <div className="execution-template-details">
          {!!pack.files.length && <small>文件：{pack.files.map(item => item.path + '（' + item.role + '）').join(' · ')}</small>}
          {!!pack.documents.length && <small>宿主文档：{pack.documents.map(item => item.path).join(' · ')}</small>}
          {!!pack.workflow.verification_profile_refs.length &&
            <small>验证 Profile：{pack.workflow.verification_profile_refs.join(' · ')}</small>}
          {pack.schema_version === 'template-pack/v2' && bindingVariables.map(([name, definition]) =>
            variableInput(name, definition, selections[key]?.variables[name], busy,
              value => changeVariable(pack, name, value)))}
          {pack.schema_version === 'template-pack/v2' && releaseVariables.map(([name]) =>
            <small key={name}><code>{name}</code> 由 Release 宿主自动填充</small>)}
        </div>}
      </fieldset>;
    })}
    {error && <p role="alert">{error}</p>}
  </details>;
}
