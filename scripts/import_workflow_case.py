"""Import a portable WorkFlow case bundle into a WorkFlow SQLite database."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import shutil
import sqlite3
import sys
from uuid import UUID, uuid4
import zipfile


ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

DEFAULT_DATABASE = Path(
    os.getenv("DISCUSSION_DB") or ROOT / "backend" / ".data" / "discussions.sqlite3"
)
BUNDLE_SCHEMA = "workflow-case/v1"
MAX_BUNDLE_FILES = 5000
MAX_BUNDLE_BYTES = 100 * 1024 * 1024


def quote(identifier: str) -> str:
    return '"' + identifier.replace('"', '""') + '"'


def safe_member(member: str) -> PurePosixPath:
    path = PurePosixPath(member)
    if path.is_absolute() or ".." in path.parts or "\\" in member or "\x00" in member:
        raise ValueError(f"Unsafe archive member: {member}")
    return path


def initialize_schema(database: Path) -> None:
    from backend.discussions.repository import DiscussionRepository
    from backend.execution import migrations as execution_migrations
    from backend.planning.repository import PlanningRepository
    from backend.platform.services import ApplicationServices
    from backend.platform.storage import SQLiteStore

    database.parent.mkdir(parents=True, exist_ok=True)
    store = SQLiteStore(database)
    services = ApplicationServices.bind(store)
    discussion = DiscussionRepository(database)
    discussion.init_schema()
    services.migrate(store, discussion)
    PlanningRepository(store, services.projects, services.planning).migrate()
    execution_migrations.initialize(store)


def load_bundle(bundle: Path) -> tuple[dict, dict, dict[str, bytes]]:
    with zipfile.ZipFile(bundle) as archive:
        names = set(archive.namelist())
        if not {"manifest.json", "database.json"} <= names:
            raise ValueError("Case bundle is missing manifest.json or database.json")
        manifest = json.loads(archive.read("manifest.json"))
        database = json.loads(archive.read("database.json"))
        if manifest.get("schema_version") != BUNDLE_SCHEMA:
            raise ValueError("Unsupported workflow case bundle schema")
        if database.get("schema_version") != BUNDLE_SCHEMA:
            raise ValueError("Unsupported workflow case database schema")
        project_id = str(UUID(database.get("project_id") or ""))
        if manifest.get("project", {}).get("id") != project_id:
            raise ValueError("Bundle project IDs do not match")
        if set(database.get("tables", {})) != set(manifest.get("tables", {})):
            raise ValueError("Bundle table metadata does not match database data")

        declared_files = manifest.get("files", [])
        if len(declared_files) > MAX_BUNDLE_FILES:
            raise ValueError("Case bundle contains too many artifact files")
        total = sum(int(item.get("size_bytes", -1)) for item in declared_files)
        if any(int(item.get("size_bytes", -1)) < 0 for item in declared_files):
            raise ValueError("Case bundle contains an invalid file size")
        if total > MAX_BUNDLE_BYTES:
            raise ValueError("Case bundle artifacts exceed the size limit")

        contents: dict[str, bytes] = {}
        for item in declared_files:
            relative = safe_member(item["path"])
            member = "execution/" + relative.as_posix()
            if member not in names:
                raise ValueError(f"Missing artifact: {item['path']}")
            data = archive.read(member)
            if len(data) != item["size_bytes"]:
                raise ValueError(f"Artifact size mismatch: {item['path']}")
            if hashlib.sha256(data).hexdigest() != item["sha256"]:
                raise ValueError(f"Artifact hash mismatch: {item['path']}")
            contents[relative.as_posix()] = data
    return manifest, database, contents


def validate_target(conn: sqlite3.Connection, manifest: dict, database: dict) -> None:
    target_tables = {
        row[0]
        for row in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table'"
        )
    }
    for table, metadata in manifest["tables"].items():
        if table not in target_tables:
            raise ValueError(f"Target database is missing table: {table}")
        target_columns = {
            row[1] for row in conn.execute(f"PRAGMA table_info({quote(table)})")
        }
        missing = set(metadata["columns"]) - target_columns
        if missing:
            raise ValueError(
                f"Target table {table} is missing columns: {', '.join(sorted(missing))}"
            )
        rows = database["tables"].get(table, [])
        if len(rows) != metadata["rows"]:
            raise ValueError(f"Row count mismatch for table: {table}")


def triggers(conn: sqlite3.Connection) -> list[tuple[str, str]]:
    return [
        (row["name"], row["sql"])
        for row in conn.execute(
            """SELECT name, sql FROM sqlite_master
               WHERE type='trigger' AND sql IS NOT NULL
               ORDER BY name"""
        )
    ]


def stage_artifacts(database: Path, contents: dict[str, bytes]) -> tuple[Path, Path]:
    execution_root = Path(str(database) + ".execution").resolve()
    execution_root.mkdir(parents=True, exist_ok=True)
    staging = execution_root / f".case-import-{uuid4().hex}"
    for relative, data in contents.items():
        safe = safe_member(relative)
        destination = (staging / Path(*safe.parts)).resolve()
        if staging.resolve() not in destination.parents:
            raise ValueError(f"Unsafe artifact path: {relative}")
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes(data)
    return staging, execution_root


def commit_artifacts(staging: Path, execution_root: Path) -> None:
    entries = list(staging.iterdir())
    conflicts = [execution_root / entry.name for entry in entries if (execution_root / entry.name).exists()]
    if conflicts:
        raise ValueError(f"Target already contains artifact directories: {conflicts[0]}")
    for entry in entries:
        os.replace(entry, execution_root / entry.name)
    staging.rmdir()


def import_case(bundle: Path, database: Path) -> dict:
    bundle = bundle.resolve(strict=True)
    database = database.resolve()
    manifest, payload, contents = load_bundle(bundle)
    project_id = payload["project_id"]
    initialize_schema(database)

    conn = sqlite3.connect(database, isolation_level=None)
    conn.row_factory = sqlite3.Row
    staging = None
    moved = False
    try:
        execution_root = Path(str(database) + ".execution").resolve()
        existing = conn.execute(
            "SELECT id, name FROM projects WHERE id=?", (project_id,),
        ).fetchone()
        if existing is not None:
            missing = [
                relative for relative in contents
                if not (
                    execution_root / Path(*safe_member(relative).parts)
                ).is_file()
            ]
            if missing:
                raise ValueError(
                    "Project already exists but case artifacts are missing: "
                    + missing[0]
                )
            return {
                "status": "already_present",
                "database": str(database),
                "project_id": project_id,
                "project_name": existing["name"],
            }

        validate_target(conn, manifest, payload)
        conflicts = []
        for relative in contents:
            top = safe_member(relative).parts[0]
            if (execution_root / top).exists():
                conflicts.append(str(execution_root / top))
        if conflicts:
            raise ValueError(f"Target artifact path already exists: {conflicts[0]}")
        staging, execution_root = stage_artifacts(database, contents)

        conn.execute("PRAGMA foreign_keys=OFF")
        conn.execute("BEGIN IMMEDIATE")
        inserted = 0
        try:
            saved_triggers = triggers(conn)
            for name, _sql in saved_triggers:
                conn.execute(f"DROP TRIGGER {quote(name)}")
            for table, metadata in manifest["tables"].items():
                columns = metadata["columns"]
                column_sql = ",".join(quote(column) for column in columns)
                placeholders = ",".join("?" for _ in columns)
                statement = (
                    f"INSERT INTO {quote(table)} ({column_sql}) VALUES ({placeholders})"
                )
                for row in payload["tables"].get(table, []):
                    conn.execute(statement, tuple(row.get(column) for column in columns))
                    inserted += 1
            violations = conn.execute("PRAGMA foreign_key_check").fetchall()
            if violations:
                sample = dict(violations[0])
                raise ValueError(f"Imported rows violate foreign keys: {sample}")
            for _name, sql in saved_triggers:
                conn.execute(sql)
            conn.execute("COMMIT")
        except BaseException:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
            raise

        commit_artifacts(staging, execution_root)
        staging = None
        moved = True
        return {
            "status": "imported",
            "database": str(database),
            "project_id": project_id,
            "project_name": manifest["project"]["name"],
            "tables": len(manifest["tables"]),
            "rows": inserted,
            "files": len(contents),
        }
    finally:
        conn.close()
        if staging is not None and staging.exists():
            shutil.rmtree(staging, ignore_errors=True)
        if not moved and staging is not None:
            staging.unlink(missing_ok=True)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("bundle", type=Path)
    parser.add_argument("--database", type=Path, default=DEFAULT_DATABASE)
    args = parser.parse_args()
    try:
        result = import_case(args.bundle, args.database)
    except (OSError, ValueError, sqlite3.Error, zipfile.BadZipFile) as error:
        print(f"import failed: {error}", file=sys.stderr)
        return 1
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
