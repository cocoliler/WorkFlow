import { api } from '../apiClient';

export async function listSpecs(root: string, signal?: AbortSignal): Promise<Spec[]> {
  const specs: Spec[] = [];
  let after = 0;
  for (;;) {
    const page = await api<Spec[]>(root + '/spec-revisions?limit=100&after=' + after, undefined, undefined, signal);
    specs.push(...page);
    if (page.length < 100) return specs;
    after = page[page.length - 1].revision;
  }
}

export type Assumption = { id: string; text: string; impact: 'low' | 'critical' };
export type Task = {
  task_id: string; name: string; description: string; assigned_role: string; priority: 'low' | 'medium' | 'high';
  category: string; stage: string; source_requirement_ids: string[]; dependencies: string[];
  inputs: ({ kind: 'spec'; requirement_id: string } | { kind: 'task'; task_id: string; deliverable_id: string })[];
  acceptance_criteria: string[]; deliverables: { id: string; text: string }[]; assumptions: Assumption[];
  rationale: string; estimated_effort: { min_hours: number; max_hours: number; basis: string; is_estimate: true } | null;
};
export type Plan = { schema_version: '1.0'; tasks: Task[]; blocking_questions: string[] };
export type Point = { x: number; y: number };
export type Layout = { revision: number; positions: Record<string, Point>;
  notes: { id: string; text: string; position: Point }[]; viewport?: (Point & { zoom: number }) | null };
export type Issue = { path: string; message: string; code?: string; task_ids?: string[]; severity?: string; edges?: { source: string; target: string }[] };
export type Derivation = { input_hash: string; parallel_batches: string[][]; edges: Orchestration['edges']; validation_report: {
  valid: boolean; errors: Issue[]; warnings: Issue[]; coverage: { covered_ids: string[]; uncovered_ids: string[] };
} };
export type Impact = { current_spec_revision_id: string; current_spec_revision: number; global_change: boolean;
  changed_requirement_ids: string[]; added_requirement_ids: string[]; removed_requirement_ids: string[];
  direct_task_ids: string[]; affected_task_ids: string[]; preserved_task_ids: string[];
  affected_module_ids: string[]; replan_available: boolean; replan_unavailable_reason: string | null };
export type VersionDiff = { parent_plan_id: string; parent_revision: number; diff_hash: string; impact: Impact;
  unchanged_task_ids: string[]; blocking_questions: string[];
  changes: { task_id: string; kind: 'added' | 'removed' | 'updated'; fields: (keyof Task)[]; before: Task | null; after: Task | null }[] };
export type LayeredValidation = { can_freeze: boolean; handoff_ready: boolean; execution_ready: boolean;
  layers: { id: 'structure' | 'engineering_semantics' | 'engineering_contract' | 'delivery';
    status: 'blocked' | 'pending' | 'warnings' | 'passed'; issues: Issue[] }[] };
export type WorkPackage = { id: string; name: string; objective: string; task_ids: string[];
  requirement_ids?: string[]; interfaces?: string[]; design_module_ids?: string[] };
export type Draft = { id: string; created_at?: string; updated_at?: string; parent_plan_id?: string | null; run_id: string; spec_revision_id: string; revision: number; work_packages?: WorkPackage[];
  incremental?: { parent_plan_id: string; impact: Impact };
  proposal: Plan; derivation: Derivation; frozen_plan_id: string | null; mode: 'REAL' | 'TEST' };
export type Frozen = { id: string; created_at?: string; updated_at?: string; parent_plan_id?: string | null; run_id: string; spec_revision_id: string; revision: number;
  incremental_review?: { parent_plan_id: string; diff_hash: string };
  staged_plan?: { task_packages: Record<string, string>; blueprint: { packages: Omit<WorkPackage, 'task_ids'>[] } };
  proposal: Plan; derivation: Derivation; confirmed_assumption_ids: string[]; mode: 'REAL' | 'TEST' };
export type Requirement = { id: string; text: string; kind: 'functional' | 'nonfunctional'; priority: 'must' | 'should' | 'could'; acceptance_criteria: string[] };
export type SpecContent = {
  schema_version: '1.0'; product_name: string; background: string; requirements: Requirement[];
  goals: string[]; target_users: string[]; delivery_requirements: string[]; acceptance_criteria: string[];
  technical_constraints: string[]; development_constraints: string[]; confirmed_assumptions: string[]; supplemental_text: string;
};
export type Spec = { id: string; revision: number; session_id: string; draft_id: string; content: SpecContent };
export type Orchestration = { batches: string[][]; edges: { source: string; target: string }[] };

export const maxEdges = 1000;

export function workPackages(draft?: Draft, frozen?: Frozen): WorkPackage[] {
  if (draft) return draft.work_packages ?? [];
  const staged = frozen?.staged_plan;
  return staged?.blueprint.packages.map((item) => ({ ...item,
    task_ids: frozen!.proposal.tasks.filter((task) => staged.task_packages[task.task_id] === item.id)
      .map((task) => task.task_id) })) ?? [];
}

export function linkError(plan: Plan, source: string, target: string): string | undefined {
  const tasks = new Map(plan.tasks.map((task) => [task.task_id, task]));
  const destination = tasks.get(target);
  if (!tasks.has(source) || !destination) return '找不到要连接的任务';
  if (source === target) return '不能依赖自身';
  if (destination.dependencies.includes(source)) return '该依赖已存在';
  if (plan.tasks.reduce((count, task) => count + task.dependencies.length, 0) >= maxEdges) return '依赖连线最多支持 ' + maxEdges + ' 条';
  const pending = [source], seen = new Set<string>();
  while (pending.length) {
    const id = pending.pop()!;
    if (id === target) return '此连接会形成循环依赖';
    if (seen.has(id)) continue;
    seen.add(id);
    pending.push(...(tasks.get(id)?.dependencies ?? []));
  }
}

export function removeTask(plan: Plan, id: string): Plan {
  return {
    ...plan,
    tasks: plan.tasks.filter((task) => task.task_id !== id).map((task) => ({
      ...task, dependencies: task.dependencies.filter((dependency) => dependency !== id),
      inputs: task.inputs.filter((input) => input.kind !== 'task' || input.task_id !== id),
    })),
  };
}
