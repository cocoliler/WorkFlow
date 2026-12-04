ALTER TABLE planning_frozen_revisions RENAME TO planning_frozen_v1;
CREATE TABLE planning_frozen_revisions (
  id TEXT PRIMARY KEY,
  project_id TEXT NOT NULL,
  run_id TEXT NOT NULL,
  mode TEXT NOT NULL CHECK(mode IN ('REAL','TEST')),
  revision INTEGER NOT NULL,
  apply_hash TEXT NOT NULL,
  plan_json TEXT NOT NULL,
  draft_id TEXT UNIQUE,
  UNIQUE(project_id, mode, revision),
  FOREIGN KEY(project_id, id) REFERENCES plan_revision_refs(project_id, id),
  FOREIGN KEY(project_id, run_id) REFERENCES planning_jobs(project_id, id)
);
INSERT INTO planning_frozen_revisions
  (id, project_id, run_id, mode, revision, apply_hash, plan_json)
  SELECT id, project_id, run_id, mode, revision, apply_hash, plan_json FROM planning_frozen_v1;
DROP TABLE planning_frozen_v1;
CREATE UNIQUE INDEX planning_legacy_apply_once ON planning_frozen_revisions(run_id) WHERE draft_id IS NULL;
CREATE TABLE planning_drafts (
  id TEXT PRIMARY KEY,
  project_id TEXT NOT NULL,
  run_id TEXT NOT NULL,
  parent_plan_id TEXT,
  origin TEXT NOT NULL,
  revision INTEGER NOT NULL,
  proposal_json TEXT NOT NULL,
  derivation_json TEXT NOT NULL,
  updated_at TEXT NOT NULL,
  UNIQUE(project_id, origin),
  FOREIGN KEY(project_id, run_id) REFERENCES planning_jobs(project_id, id),
  FOREIGN KEY(project_id, parent_plan_id) REFERENCES plan_revision_refs(project_id, id)
);
CREATE TABLE planning_layouts (
  project_id TEXT NOT NULL REFERENCES projects(id),
  subject_id TEXT NOT NULL,
  revision INTEGER NOT NULL,
  layout_json TEXT NOT NULL,
  PRIMARY KEY(project_id, subject_id)
);
