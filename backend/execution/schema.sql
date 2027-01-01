CREATE TABLE IF NOT EXISTS execution_bindings (
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL,
    plan_revision_id TEXT NOT NULL,
    ir_hash TEXT NOT NULL,
    configuration_hash TEXT NOT NULL,
    binding_json TEXT NOT NULL,
    UNIQUE(project_id, id),
    UNIQUE(project_id, plan_revision_id, ir_hash, configuration_hash),
    FOREIGN KEY(project_id, plan_revision_id) REFERENCES plan_revision_refs(project_id, id)
);
CREATE TABLE IF NOT EXISTS execution_runs (
    id TEXT PRIMARY KEY REFERENCES run_refs(id),
    project_id TEXT NOT NULL,
    binding_id TEXT NOT NULL,
    plan_revision_id TEXT NOT NULL,
    idempotency_key TEXT NOT NULL,
    correlation_id TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('QUEUED','RUNNING','PAUSING','PAUSED','WAITING_USER','SUCCEEDED','FAILED','INTERRUPTED')),
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    error_code TEXT,
    seq INTEGER NOT NULL DEFAULT 0,
    control_revision INTEGER NOT NULL DEFAULT 0,
    UNIQUE(project_id, idempotency_key),
    FOREIGN KEY(project_id, binding_id) REFERENCES execution_bindings(project_id, id)
);
CREATE INDEX IF NOT EXISTS execution_runs_status ON execution_runs(status, created_at, id);
CREATE INDEX IF NOT EXISTS execution_runs_project ON execution_runs(project_id, created_at DESC);
CREATE TABLE IF NOT EXISTS execution_nodes (
    run_id TEXT NOT NULL REFERENCES execution_runs(id),
    node_id TEXT NOT NULL,
    stage_id TEXT NOT NULL,
    title TEXT NOT NULL,
    kind TEXT NOT NULL DEFAULT 'agent',
    outcome TEXT,
    status TEXT NOT NULL CHECK (status IN ('PENDING','RUNNING','SUCCEEDED','FAILED','BLOCKED')),
    error_code TEXT,
    PRIMARY KEY(run_id, node_id)
);
CREATE TABLE IF NOT EXISTS execution_attempts (
    id TEXT PRIMARY KEY,
    run_id TEXT NOT NULL,
    node_id TEXT NOT NULL,
    agent_id TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('RUNNING','SUCCEEDED','FAILED','INTERRUPTED')),
    FOREIGN KEY(run_id, node_id) REFERENCES execution_nodes(run_id, node_id)
);
CREATE TABLE IF NOT EXISTS run_events (
    run_id TEXT NOT NULL REFERENCES execution_runs(id),
    seq INTEGER NOT NULL CHECK(seq > 0),
    event_id TEXT NOT NULL UNIQUE,
    body_json TEXT NOT NULL,
    PRIMARY KEY(run_id, seq)
);
CREATE TABLE IF NOT EXISTS execution_evidence (
    id TEXT PRIMARY KEY,
    run_id TEXT NOT NULL,
    node_id TEXT NOT NULL,
    deliverable_id TEXT NOT NULL,
    path TEXT NOT NULL,
    sha256 TEXT NOT NULL,
    size_bytes INTEGER NOT NULL CHECK(size_bytes > 0),
    UNIQUE(run_id, node_id, deliverable_id),
    UNIQUE(run_id, path),
    FOREIGN KEY(run_id, node_id) REFERENCES execution_nodes(run_id, node_id)
);
CREATE TABLE IF NOT EXISTS execution_cancel_requests (
    run_id TEXT PRIMARY KEY REFERENCES execution_runs(id),
    requested_at TEXT NOT NULL
);

CREATE UNIQUE INDEX IF NOT EXISTS execution_attempts_current ON execution_attempts(run_id, node_id)
    WHERE status='RUNNING';
CREATE UNIQUE INDEX IF NOT EXISTS execution_attempts_scope ON execution_attempts(run_id, node_id, id);
CREATE TABLE IF NOT EXISTS execution_agent_sessions (
    agent_id TEXT PRIMARY KEY NOT NULL,
    run_id TEXT NOT NULL,
    node_id TEXT NOT NULL,
    attempt_id TEXT NOT NULL,
    parent_agent_id TEXT CHECK (parent_agent_id IS NULL OR parent_agent_id <> agent_id),
    profile TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('QUEUED','RUNNING','SUCCEEDED','FAILED','CANCELED','INTERRUPTED')),
    budget_json TEXT NOT NULL,
    error_code TEXT,
    input_tokens INTEGER NOT NULL DEFAULT 0,
    output_tokens INTEGER NOT NULL DEFAULT 0,
    total_tokens INTEGER NOT NULL DEFAULT 0,
    model_calls INTEGER NOT NULL DEFAULT 0,
    tool_calls INTEGER NOT NULL DEFAULT 0,
    unknown_model_calls INTEGER NOT NULL DEFAULT 0,
    UNIQUE(run_id, node_id, attempt_id, agent_id),
    FOREIGN KEY(run_id, node_id, attempt_id) REFERENCES execution_attempts(run_id, node_id, id),
    FOREIGN KEY(run_id, node_id, attempt_id, parent_agent_id)
        REFERENCES execution_agent_sessions(run_id, node_id, attempt_id, agent_id)
);
CREATE UNIQUE INDEX IF NOT EXISTS execution_agent_sessions_root ON execution_agent_sessions(attempt_id)
    WHERE parent_agent_id IS NULL;

CREATE TABLE IF NOT EXISTS execution_commands (
    run_id TEXT NOT NULL REFERENCES execution_runs(id),
    command_id TEXT NOT NULL,
    action TEXT NOT NULL,
    request_hash TEXT NOT NULL,
    PRIMARY KEY(run_id, command_id)
);
CREATE TABLE IF NOT EXISTS execution_approvals (
    id TEXT PRIMARY KEY,
    run_id TEXT NOT NULL,
    node_id TEXT NOT NULL,
    subject_hash TEXT NOT NULL,
    subject_json TEXT NOT NULL,
    expires_at TEXT NOT NULL,
    status TEXT NOT NULL CHECK(status IN ('PENDING','APPROVED','DENIED','EXPIRED','CANCELED')),
    UNIQUE(run_id, node_id, subject_hash),
    FOREIGN KEY(run_id, node_id) REFERENCES execution_nodes(run_id, node_id)
);
CREATE TABLE IF NOT EXISTS execution_instructions (
    seq INTEGER NOT NULL,
    run_id TEXT NOT NULL REFERENCES execution_runs(id),
    id TEXT NOT NULL,
    scope TEXT NOT NULL CHECK(scope IN ('run','node','agent')),
    target_id TEXT,
    text TEXT NOT NULL,
    kind TEXT NOT NULL CHECK(kind IN ('guidance','change_request')),
    request_hash TEXT NOT NULL,
    PRIMARY KEY(run_id, id)
);
CREATE TABLE IF NOT EXISTS execution_instruction_receipts (
    run_id TEXT NOT NULL,
    instruction_id TEXT NOT NULL,
    agent_id TEXT NOT NULL REFERENCES execution_agent_sessions(agent_id),
    PRIMARY KEY(run_id, instruction_id, agent_id),
    FOREIGN KEY(run_id, instruction_id) REFERENCES execution_instructions(run_id, id)
);
CREATE TABLE IF NOT EXISTS execution_tool_intents (
    run_id TEXT NOT NULL REFERENCES execution_runs(id),
    activity_id TEXT NOT NULL,
    attempt_id TEXT NOT NULL REFERENCES execution_attempts(id),
    tool TEXT NOT NULL,
    completion_status TEXT,
    PRIMARY KEY(run_id, activity_id)
);
CREATE TABLE IF NOT EXISTS execution_leases (
    run_id TEXT PRIMARY KEY REFERENCES execution_runs(id),
    owner_id TEXT NOT NULL,
    heartbeat_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS execution_model_reservations (
    run_id TEXT NOT NULL REFERENCES execution_runs(id),
    activity_id TEXT NOT NULL,
    reservation_tokens INTEGER NOT NULL,
    settled_tokens INTEGER,
    released INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY(run_id, activity_id)
);
CREATE TABLE IF NOT EXISTS execution_deliveries (
    run_id TEXT PRIMARY KEY REFERENCES execution_runs(id),
    manifest_hash TEXT NOT NULL,
    manifest_json TEXT NOT NULL,
    accepted_at TEXT
);
CREATE TABLE IF NOT EXISTS execution_assemblies (
    run_id TEXT PRIMARY KEY REFERENCES execution_runs(id),
    status TEXT NOT NULL CHECK (status IN ('PASSED','FAILED')),
    entries_json TEXT NOT NULL,
    issues_json TEXT NOT NULL,
    archive_path TEXT,
    archive_sha256 TEXT,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS execution_verifications (
    run_id TEXT NOT NULL REFERENCES execution_runs(id),
    case_id TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('PASS','FAIL','NOT_RUN')),
    exit_code INTEGER,
    duration_ms INTEGER,
    stdout_tail TEXT NOT NULL DEFAULT '',
    stderr_tail TEXT NOT NULL DEFAULT '',
    origin TEXT NOT NULL DEFAULT 'HOST',
    evidence_json TEXT NOT NULL DEFAULT '{}',
    PRIMARY KEY(run_id, case_id)
);
CREATE TABLE IF NOT EXISTS execution_verification_agent (
    run_id TEXT PRIMARY KEY REFERENCES execution_runs(id),
    status TEXT NOT NULL CHECK (status IN ('PASSED','FAILED','ERROR')),
    route TEXT,
    attempts INTEGER NOT NULL,
    input_tokens INTEGER NOT NULL DEFAULT 0,
    output_tokens INTEGER NOT NULL DEFAULT 0,
    files_json TEXT NOT NULL,
    checks_json TEXT NOT NULL,
    message TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS execution_rework (
    run_id TEXT NOT NULL REFERENCES execution_runs(id),
    attempt INTEGER NOT NULL CHECK (attempt > 0),
    status TEXT NOT NULL CHECK (status IN ('RUNNING','PASSED','FAILED','STALLED','EXHAUSTED')),
    signature TEXT,
    failures_json TEXT NOT NULL DEFAULT '[]',
    nodes_json TEXT NOT NULL DEFAULT '[]',
    cycle INTEGER NOT NULL DEFAULT 1 CHECK (cycle > 0),
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (run_id, attempt)
);
CREATE TABLE IF NOT EXISTS execution_node_cache (
    cache_key TEXT PRIMARY KEY,
    project_id TEXT NOT NULL REFERENCES projects(id),
    source_run_id TEXT NOT NULL REFERENCES execution_runs(id),
    source_node_id TEXT NOT NULL,
    source_attempt_id TEXT NOT NULL,
    artifacts_json TEXT NOT NULL,
    material_json TEXT NOT NULL,
    created_at TEXT NOT NULL,
    last_hit_at TEXT,
    hit_count INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS execution_node_cache_project
    ON execution_node_cache(project_id, created_at DESC);
CREATE TABLE IF NOT EXISTS execution_verification_cache (
    cache_key TEXT PRIMARY KEY,
    project_id TEXT NOT NULL REFERENCES projects(id),
    results_hash TEXT NOT NULL,
    results_json TEXT NOT NULL,
    material_json TEXT NOT NULL,
    hit_count INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    last_hit_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS execution_verification_cache_project
    ON execution_verification_cache(project_id, last_hit_at DESC);
CREATE TABLE IF NOT EXISTS execution_releases (
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL REFERENCES projects(id),
    idempotency_key TEXT NOT NULL,
    request_hash TEXT NOT NULL,
    manifest_hash TEXT NOT NULL,
    manifest_json TEXT NOT NULL,
    archive_path TEXT NOT NULL,
    archive_sha256 TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('DELIVERED')),
    created_at TEXT NOT NULL,
    UNIQUE(project_id, idempotency_key)
);
CREATE INDEX IF NOT EXISTS execution_releases_project
    ON execution_releases(project_id, created_at DESC, id DESC);
CREATE TABLE IF NOT EXISTS execution_template_versions (
    template_id TEXT NOT NULL,
    version TEXT NOT NULL,
    manifest_hash TEXT NOT NULL,
    registered_at TEXT NOT NULL,
    PRIMARY KEY(template_id, version)
);
CREATE TABLE IF NOT EXISTS execution_profile_versions (
    profile_id TEXT NOT NULL,
    version TEXT NOT NULL,
    manifest_hash TEXT NOT NULL,
    registered_at TEXT NOT NULL,
    PRIMARY KEY(profile_id, version)
);
CREATE TABLE IF NOT EXISTS execution_retry_cycles (
    run_id TEXT NOT NULL REFERENCES execution_runs(id),
    cycle INTEGER NOT NULL CHECK (cycle > 1),
    created_at TEXT NOT NULL,
    PRIMARY KEY (run_id, cycle)
);

CREATE TABLE IF NOT EXISTS execution_acceptance (
    run_id TEXT PRIMARY KEY REFERENCES execution_runs(id),
    attempt INTEGER NOT NULL DEFAULT 1,
    status TEXT NOT NULL CHECK (status IN ('PASSED','FAILED')),
    report_json TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS execution_repair_tasks (
    run_id TEXT NOT NULL REFERENCES execution_runs(id),
    task_id TEXT NOT NULL,
    attempt INTEGER NOT NULL CHECK (attempt > 0),
    layer TEXT NOT NULL,
    node_id TEXT,
    module TEXT,
    status TEXT NOT NULL CHECK (status IN ('OPEN','RUNNING','RESOLVED','FAILED','CANCELED')),
    code TEXT,
    reason TEXT NOT NULL DEFAULT '',
    failures_json TEXT NOT NULL DEFAULT '[]',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (run_id, task_id)
);

CREATE TABLE IF NOT EXISTS execution_rework_archive (
    run_id TEXT NOT NULL,
    node_id TEXT NOT NULL,
    attempt INTEGER NOT NULL,
    node_status TEXT NOT NULL,
    node_outcome TEXT,
    node_error_code TEXT,
    evidence_json TEXT NOT NULL,
    stashed_files_json TEXT NOT NULL DEFAULT '[]',
    created_at TEXT NOT NULL,
    PRIMARY KEY (run_id, node_id)
);
