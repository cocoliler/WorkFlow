CREATE TABLE IF NOT EXISTS platform_migrations (
  version INTEGER PRIMARY KEY,
  applied_at TEXT NOT NULL,
  legacy_projects INTEGER NOT NULL,
  imported_specs INTEGER NOT NULL,
  skipped_sources INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS project_migration_issues (
  source TEXT NOT NULL,
  source_id TEXT NOT NULL,
  code TEXT NOT NULL,
  PRIMARY KEY (source, source_id)
);
CREATE TABLE IF NOT EXISTS projects (
  id TEXT PRIMARY KEY,
  name TEXT NOT NULL,
  created_at TEXT NOT NULL,
  create_key TEXT UNIQUE
);
CREATE TABLE IF NOT EXISTS project_spec_revisions (
  id TEXT PRIMARY KEY,
  project_id TEXT NOT NULL REFERENCES projects(id),
  session_id TEXT NOT NULL,
  draft_id TEXT NOT NULL,
  review_id TEXT NOT NULL,
  revision INTEGER NOT NULL CHECK (revision > 0),
  confirmed_at TEXT NOT NULL,
  content_hash TEXT NOT NULL,
  content_json TEXT NOT NULL,
  UNIQUE(project_id, id),
  UNIQUE(project_id, revision),
  UNIQUE(session_id, draft_id)
);
CREATE TABLE IF NOT EXISTS plan_revision_refs (
  id TEXT PRIMARY KEY,
  project_id TEXT NOT NULL REFERENCES projects(id),
  spec_revision_id TEXT NOT NULL,
  plan_hash TEXT NOT NULL,
  UNIQUE(project_id, id),
  FOREIGN KEY(project_id, spec_revision_id) REFERENCES project_spec_revisions(project_id, id)
);
CREATE TABLE IF NOT EXISTS run_refs (
  id TEXT PRIMARY KEY,
  project_id TEXT NOT NULL REFERENCES projects(id),
  plan_revision_id TEXT NOT NULL,
  UNIQUE(project_id, id),
  FOREIGN KEY(project_id, plan_revision_id) REFERENCES plan_revision_refs(project_id, id)
);
CREATE TABLE IF NOT EXISTS artifact_refs (
  id TEXT PRIMARY KEY,
  project_id TEXT NOT NULL REFERENCES projects(id),
  run_id TEXT NOT NULL,
  kind TEXT NOT NULL,
  sha256 TEXT NOT NULL,
  size_bytes INTEGER NOT NULL CHECK (size_bytes >= 0),
  FOREIGN KEY(project_id, run_id) REFERENCES run_refs(project_id, id)
);
CREATE TABLE IF NOT EXISTS platform_events (
  seq INTEGER PRIMARY KEY,
  event_id TEXT NOT NULL UNIQUE,
  project_id TEXT NOT NULL REFERENCES projects(id),
  envelope_json TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS platform_events_project_seq ON platform_events(project_id, seq);
