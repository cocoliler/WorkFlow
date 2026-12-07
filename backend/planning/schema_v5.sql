ALTER TABLE planning_jobs ADD COLUMN strategy TEXT NOT NULL DEFAULT 'DIRECT' CHECK(strategy IN ('DIRECT','STAGED'));
ALTER TABLE planning_jobs ADD COLUMN stage_state_json TEXT;
