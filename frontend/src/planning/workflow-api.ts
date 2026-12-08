import { api } from '../apiClient';
import type { Draft, NodeSpec, RuntimeFlow, Version, WorkflowLayout } from './workflow';

export function listDrafts(root: string, planId: string, signal?: AbortSignal): Promise<Draft[]> {
  return api<Draft[]>(root + '/workflow-drafts?limit=50&plan_revision_id=' + encodeURIComponent(planId),
    undefined, undefined, signal);
}

export function listSpecs(signal?: AbortSignal): Promise<NodeSpec[]> {
  return api<{ items: NodeSpec[] }>('/workflow-node-specs', undefined, undefined, signal).then((payload) => payload.items);
}

export function createFromPlan(root: string, planRevisionId: string, flowId?: string): Promise<Draft> {
  return api<Draft>(root + '/workflow-drafts/from-plan', {
    plan_revision_id: planRevisionId,
    ...(flowId ? { workflow_type: 'application_runtime', flow_id: flowId } : {}),
  }, crypto.randomUUID());
}

export function listRuntimeFlows(root: string, planRevisionId: string, signal?: AbortSignal): Promise<RuntimeFlow[]> {
  return api<{ items: RuntimeFlow[] }>(root + '/planning-plans/' + planRevisionId + '/runtime-flows',
    undefined, undefined, signal).then((payload) => payload.items);
}

export function readLayout(root: string, workflowId: string, signal?: AbortSignal): Promise<WorkflowLayout> {
  return api<WorkflowLayout>(root + '/workflow-layouts/' + workflowId, undefined, undefined, signal);
}

export function saveLayout(root: string, layout: WorkflowLayout): Promise<WorkflowLayout> {
  return api<WorkflowLayout>(root + '/workflow-layouts/' + layout.workflow_id, {
    expected_revision: layout.revision, positions: layout.positions, viewport: layout.viewport,
  }, crypto.randomUUID());
}

export function freezeDraft(root: string, draft: Draft): Promise<Version> {
  return api<Version>(root + '/workflow-drafts/' + draft.id + '/versions', {
    expected_revision: draft.revision, name: draft.name,
  }, crypto.randomUUID());
}
