import { relationTarget } from './workflow-relations';
import { MAIN, scopeGraph, type Definition, type Issue } from './workflow';

export function WorkflowScopeDetails({ definition, scope, issues, locate, focus }: {
  definition: Definition; scope: string; issues: Issue[];
  locate(id: string): void; focus(scope: string, id: string): void;
}) {
  const graph = scopeGraph(definition, scope);
  const policy = definition.execution_policy;
  const boundary = (policy?.boundary_edges ?? []).filter(edge =>
    scope === MAIN || edge.source_module_id === scope || edge.target_module_id === scope);
  const names = new Map(definition.modules.flatMap(module => module.nodes.flatMap(node =>
    (node.task_refs ?? []).map(id => [id, node.name] as const))));
  return <details className="workflow-scope-details"><summary>图详情{boundary.length ? ' · 跨包 ' + boundary.length : ''}</summary><div>
    {graph.module?.summary && <p>{graph.module.summary}</p>}
    {scope === MAIN && policy?.module_edges === 'overview_only' && <p>虚线表示工作包汇总关系。</p>}
    {scope === MAIN && policy?.blueprint && <details><summary>集成与交付策略</summary>
      <dl><dt>集成</dt><dd>{policy.blueprint.integration_strategy}</dd><dt>交付</dt><dd>{policy.blueprint.delivery_strategy}</dd></dl>
    </details>}
    {!!boundary.length && <details open><summary>跨工作包任务依赖</summary>
      <ul>{boundary.map(edge => <li key={edge.source_task_id + ':' + edge.target_task_id}>
        <button type="button" title={edge.source_task_id} onClick={() => locate(edge.source_task_id)}>
          {names.get(edge.source_task_id) ?? edge.source_task_id}</button>
        <span aria-hidden="true"> → </span>
        <button type="button" title={edge.target_task_id} onClick={() => locate(edge.target_task_id)}>
          {names.get(edge.target_task_id) ?? edge.target_task_id}</button>
        {(definition.modules.find(module => module.module_id === edge.target_module_id)?.data_bindings ?? [])
          .flatMap(binding => binding.source.kind === 'node_output' && binding.source.node_id === edge.source_task_id &&
            binding.target.node_id === edge.target_task_id ? [<code key={binding.binding_id}>{binding.source.field}</code>] : [])}
      </li>)}</ul>
    </details>}
    {!!issues.length && <ul className="workflow-issues">{issues.map((issue, index) => {
      const issueScope = /^\/modules\/([^/]+)\//.exec(issue.path)?.[1] ?? MAIN;
      const group = scopeGraph(definition, issueScope);
      const id = relationTarget(issue.path, issueScope, group.nodes, group.edges, group.bindings);
      return <li key={index}>{id
        ? <button type="button" onClick={() => focus(issueScope, id)}>{issue.message}</button>
        : <span>{issue.message}</span>} <code>{issue.path}</code></li>;
    })}</ul>}
  </div></details>;
}
