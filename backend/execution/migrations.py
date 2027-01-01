"""在应用实例锁内以单事务升级原执行账本。"""
from pathlib import Path


def initialize(store):
    statements = [part.strip() for part in Path(__file__).with_name("schema.sql").read_text(
        encoding="utf-8").split(";") if part.strip()]
    with store.connect() as conn:
        conn.execute("PRAGMA foreign_keys=OFF")
        conn.execute("BEGIN IMMEDIATE")
        try:
            _replace_legacy_table(conn, statements, "execution_runs", "control_revision")
            _replace_legacy_table(conn, statements, "execution_attempts", "UNIQUE(run_id, node_id)")
            for statement in statements:
                conn.execute(statement)
            columns = {row["name"] for row in conn.execute("PRAGMA table_info(execution_nodes)")}
            if "kind" not in columns:
                conn.execute("ALTER TABLE execution_nodes ADD COLUMN kind TEXT NOT NULL DEFAULT 'agent'")
            if "outcome" not in columns:
                conn.execute("ALTER TABLE execution_nodes ADD COLUMN outcome TEXT")
            verifications = {row["name"] for row in conn.execute("PRAGMA table_info(execution_verifications)")}
            if "origin" not in verifications:
                conn.execute("ALTER TABLE execution_verifications ADD COLUMN origin TEXT NOT NULL DEFAULT 'HOST'")
            if "evidence_json" not in verifications:
                conn.execute(
                    "ALTER TABLE execution_verifications ADD COLUMN evidence_json TEXT NOT NULL DEFAULT '{}'"
                )
            node_cache_columns = {
                row["name"] for row in conn.execute("PRAGMA table_info(execution_node_cache)")
            }
            if "last_hit_at" not in node_cache_columns:
                conn.execute("ALTER TABLE execution_node_cache ADD COLUMN last_hit_at TEXT")
                conn.execute("UPDATE execution_node_cache SET last_hit_at=created_at")
            if "hit_count" not in node_cache_columns:
                conn.execute(
                    "ALTER TABLE execution_node_cache ADD COLUMN hit_count INTEGER NOT NULL DEFAULT 0"
                )
            reservations = {
                row["name"] for row in conn.execute("PRAGMA table_info(execution_model_reservations)")
            }
            if "released" not in reservations:
                conn.execute(
                    "ALTER TABLE execution_model_reservations ADD COLUMN released INTEGER NOT NULL DEFAULT 0"
                )
            rework_columns = {row["name"] for row in conn.execute("PRAGMA table_info(execution_rework)")}
            if rework_columns and "cycle" not in rework_columns:
                conn.execute("ALTER TABLE execution_rework ADD COLUMN cycle INTEGER NOT NULL DEFAULT 1")
            if conn.execute("PRAGMA foreign_key_check").fetchone() is not None:
                raise RuntimeError("execution schema migration failed foreign key validation")
            conn.execute("COMMIT")
        except BaseException:
            conn.rollback()
            raise


def _replace_legacy_table(conn, statements, table, marker):
    row = conn.execute("SELECT sql FROM sqlite_master WHERE name=?", (table,)).fetchone()
    if row is None:
        return
    upgrade = marker not in row["sql"] if table == "execution_runs" else marker in row["sql"]
    if not upgrade:
        return
    prefix = f"CREATE TABLE IF NOT EXISTS {table} "
    create = next(statement for statement in statements if statement.startswith(prefix))
    target = f"{table}_upgrade"
    columns = ",".join(column["name"] for column in conn.execute(f"PRAGMA table_info({table})"))
    conn.execute(create.replace(prefix, f"CREATE TABLE {target} ", 1))
    conn.execute(f"INSERT INTO {target} ({columns}) SELECT {columns} FROM {table}")
    conn.execute(f"DROP TABLE {table}")
    conn.execute(f"ALTER TABLE {target} RENAME TO {table}")
