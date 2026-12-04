CREATE TABLE IF NOT EXISTS planning_schema_versions (
  version INTEGER PRIMARY KEY,
  applied_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS planning_jobs (
  id TEXT PRIMARY KEY,
  project_id TEXT NOT NULL,
  spec_revision_id TEXT NOT NULL,
  spec_hash TEXT NOT NULL,
  mode TEXT NOT NULL CHECK(mode IN ('REAL', 'TEST')),
  fixture_id TEXT,
  config_json TEXT NOT NULL,
  status TEXT NOT NULL CHECK(status IN ('QUEUED','RUNNING','SUCCEEDED','NEEDS_INPUT','FAILED','CANCELED')),
  command_key TEXT NOT NULL,
  request_hash TEXT NOT NULL,
  request_id TEXT NOT NULL,
  retry_of TEXT,
  created_at TEXT NOT NULL,
  started_at TEXT,
  finished_at TEXT,
  result_json TEXT,
  UNIQUE(project_id, id),
  UNIQUE(project_id, command_key),
  FOREIGN KEY(project_id, spec_revision_id) REFERENCES project_spec_revisions(project_id, id),
  FOREIGN KEY(project_id, retry_of) REFERENCES planning_jobs(project_id, id)
);
CREATE INDEX IF NOT EXISTS planning_ready ON planning_jobs(status, created_at, id);
CREATE INDEX IF NOT EXISTS planning_project_history ON planning_jobs(project_id, created_at DESC, id DESC);
CREATE TABLE IF NOT EXISTS planning_frozen_revisions (
  id TEXT PRIMARY KEY,
  project_id TEXT NOT NULL,
  run_id TEXT NOT NULL UNIQUE,
  mode TEXT NOT NULL CHECK(mode IN ('REAL','TEST')),
  revision INTEGER NOT NULL,
  apply_hash TEXT NOT NULL,
  plan_json TEXT NOT NULL,
  UNIQUE(project_id, mode, revision),
  FOREIGN KEY(project_id, id) REFERENCES plan_revision_refs(project_id, id),
  FOREIGN KEY(project_id, run_id) REFERENCES planning_jobs(project_id, id)
);
