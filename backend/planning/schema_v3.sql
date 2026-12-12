ALTER TABLE planning_drafts ADD COLUMN workflow_id TEXT;

CREATE TABLE workflow_drafts (
  id TEXT PRIMARY KEY,
  project_id TEXT NOT NULL,
  spec_revision_id TEXT,
  plan_revision_id TEXT,
  workflow_type TEXT NOT NULL CHECK(workflow_type IN ('software_development','application_runtime')),
  name TEXT,
  definition_json TEXT NOT NULL,
  validation_json TEXT NOT NULL,
  content_hash TEXT NOT NULL,
  revision INTEGER NOT NULL,
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL,
  FOREIGN KEY(project_id) REFERENCES projects(id),
  FOREIGN KEY(project_id, spec_revision_id) REFERENCES project_spec_revisions(project_id, id),
  FOREIGN KEY(project_id, plan_revision_id) REFERENCES plan_revision_refs(project_id, id)
);
CREATE INDEX workflow_drafts_scope ON workflow_drafts(project_id, workflow_type, plan_revision_id);
CREATE INDEX workflow_drafts_project_updated ON workflow_drafts(project_id, updated_at DESC);

CREATE TABLE workflow_versions (
  id TEXT PRIMARY KEY,
  workflow_id TEXT NOT NULL,
  revision INTEGER NOT NULL,
  name TEXT,
  definition_json TEXT NOT NULL,
  validation_json TEXT NOT NULL,
  content_hash TEXT NOT NULL,
  created_at TEXT NOT NULL,
  UNIQUE(workflow_id, revision),
  FOREIGN KEY(workflow_id) REFERENCES workflow_drafts(id) ON DELETE CASCADE
);
CREATE INDEX workflow_versions_history ON workflow_versions(workflow_id, revision DESC);

CREATE TABLE workflow_layouts (
  workflow_id TEXT PRIMARY KEY,
  revision INTEGER NOT NULL,
  positions_json TEXT NOT NULL,
  viewport_json TEXT NOT NULL,
  updated_at TEXT NOT NULL,
  FOREIGN KEY(workflow_id) REFERENCES workflow_drafts(id) ON DELETE CASCADE
);
