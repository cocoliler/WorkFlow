ALTER TABLE planning_drafts ADD COLUMN package_assignments_json TEXT NOT NULL DEFAULT '{}';
CREATE TABLE planning_change_previews (
    id TEXT PRIMARY KEY,
    draft_id TEXT NOT NULL REFERENCES planning_drafts(id),
    base_revision INTEGER NOT NULL,
    scope_kind TEXT NOT NULL,
    scope_id TEXT NOT NULL,
    proposal_json TEXT NOT NULL,
    preview_json TEXT NOT NULL,
    can_apply INTEGER NOT NULL CHECK(can_apply IN (0,1)),
    applied_revision INTEGER,
    created_at TEXT NOT NULL
);
