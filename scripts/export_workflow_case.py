"""Export one WorkFlow project and its run artifacts as a portable case bundle."""

from __future__ import annotations

import argparse
from collections import defaultdict
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import sys
from uuid import UUID
import zipfile


ROOT = Path(__file__).resolve().parents[1]
DEFAULT_DATABASE = ROOT / "backend" / ".data" / "discussions.sqlite3"
BUNDLE_SCHEMA = "workflow-case/v1"
EXCLUDED_TABLES = frozenset({"execution_node_cache", "execution_leases"})
MAX_BUNDLE_FILES = 5000
MAX_BUNDLE_BYTES = 100 * 1024 * 1024


def quote(identifier: str) -> str:
    return '"' + identifier.replace('"', '""') + '"'


def table_names(conn: sqlite3.Connection) -> list[str]:
    return [
        row[0]
        for row in conn.execute(
            """SELECT name FROM sqlite_master
               WHERE type='table' AND name NOT LIKE 'sqlite_%'
               ORDER BY name"""
        )
    ]


def table_columns(conn: sqlite3.Connection, table: str) -> list[str]:
    return [row["name"] for row in conn.execute(f"PRAGMA table_info({quote(table)})")]


def foreign_keys(conn: sqlite3.Connection, table: str):
    grouped: dict[int, list[sqlite3.Row]] = defaultdict(list)
    for row in conn.execute(f"PRAGMA foreign_key_list({quote(table)})"):
        grouped[row["id"]].append(row)
    result = []
    for identifier in sorted(grouped):
        rows = sorted(grouped[identifier], key=lambda row: row["seq"])
        result.append(
            (
                rows[0]["table"],
                [row["from"] for row in rows],
                [row["to"] or "id" for row in rows],
            )
        )
    return result


def row_signature(row: dict) -> str:
    return json.dumps(row, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def matching_rows(
    conn: sqlite3.Connection,
    table: str,
    columns: list[str],
    keys: list[tuple],
    existing: dict[str, dict],
) -> int:
    if not keys:
        return 0
    batch_size = max(1, 800 // len(columns))
    added = 0
    for start in range(0, len(keys), batch_size):
        batch = keys[start:start + batch_size]
        clauses, parameters = [], []
        for values in batch:
            clauses.append(
                "(" + " AND ".join(f"{quote(column)} IS ?" for column in columns) + ")"
            )
            parameters.extend(values)
        query = f"SELECT * FROM {quote(table)} WHERE " + " OR ".join(clauses)
        for row in conn.execute(query, parameters):
            item = dict(row)
            signature = row_signature(item)
            if signature not in existing:
                existing[signature] = item
                added += 1
    return added


def extract_project(conn: sqlite3.Connection, project_id: str) -> tuple[dict, dict[str, list[dict]], dict[str, list[str]]]:
    conn.row_factory = sqlite3.Row
    project = conn.execute(
        "SELECT * FROM projects WHERE id=?", (project_id,),
    ).fetchone()
    if project is None:
        raise ValueError(f"Project not found: {project_id}")

    tables = [name for name in table_names(conn) if name not in EXCLUDED_TABLES]
    columns = {table: table_columns(conn, table) for table in tables}
    selected: dict[str, dict[str, dict]] = {table: {} for table in tables}
    selected["projects"][row_signature(dict(project))] = dict(project)

    for table in tables:
        if table == "projects" or "project_id" not in columns[table]:
            continue
        for row in conn.execute(
            f"SELECT * FROM {quote(table)} WHERE project_id=?", (project_id,),
        ):
            item = dict(row)
            selected[table][row_signature(item)] = item

    references = {table: foreign_keys(conn, table) for table in tables}
    changed = True
    while changed:
        changed = False
        for table in tables:
            for parent, from_columns, to_columns in references[table]:
                if parent not in selected or not selected[parent]:
                    continue
                parent_rows = selected[parent].values()
                keys = sorted(
                    {
                        tuple(row.get(column) for column in to_columns)
                        for row in parent_rows
                    },
                    key=lambda item: json.dumps(item, ensure_ascii=False, sort_keys=True),
                )
                if matching_rows(
                    conn, table, from_columns, keys, selected[table],
                ):
                    changed = True

    rows = {
        table: sorted(values.values(), key=row_signature)
        for table, values in selected.items()
        if values
    }
    schema = {
        table: columns[table]
        for table in rows
    }
    return dict(project), rows, schema


def sha256_file(path: Path) -> tuple[str, int]:
    digest = hashlib.sha256()
    size = 0
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
            size += len(chunk)
    return digest.hexdigest(), size


def collect_files(database: Path, rows: dict[str, list[dict]]) -> list[dict]:
    execution_root = Path(str(database) + ".execution")
    collected: dict[str, dict] = {}

    def add_tree(directory: Path) -> None:
        if not directory.is_dir():
            return
        for path in sorted(directory.rglob("*")):
            if path.is_symlink():
                raise ValueError(f"Symlink is not allowed in case artifacts: {path}")
            if not path.is_file():
                continue
            relative = path.relative_to(execution_root).as_posix()
            if relative in collected:
                continue
            digest, size = sha256_file(path)
            collected[relative] = {
                "path": relative,
                "sha256": digest,
                "size_bytes": size,
                "_source": path,
            }

    for row in rows.get("run_refs", ()):
        add_tree(execution_root / row["id"])
    for row in rows.get("execution_releases", ()):
        add_tree(execution_root / "releases" / row["id"])

    files = [collected[key] for key in sorted(collected)]
    if len(files) > MAX_BUNDLE_FILES:
        raise ValueError(f"Case has too many artifact files: {len(files)} > {MAX_BUNDLE_FILES}")
    total = sum(item["size_bytes"] for item in files)
    if total > MAX_BUNDLE_BYTES:
        raise ValueError(f"Case artifacts are too large: {total} > {MAX_BUNDLE_BYTES} bytes")
    return files


def export_case(database: Path, project_id: str, output: Path, *, force: bool = False) -> dict:
    try:
        project_id = str(UUID(project_id))
    except ValueError as error:
        raise ValueError("project_id must be a canonical UUID") from error
    database = database.resolve(strict=True)
    output = output.resolve()
    if output.exists() and not force:
        raise FileExistsError(f"Output already exists: {output}")
    output.parent.mkdir(parents=True, exist_ok=True)

    with sqlite3.connect(database.as_uri() + "?mode=ro", uri=True) as conn:
        conn.row_factory = sqlite3.Row
        project, rows, schema = extract_project(conn, project_id)

    files = collect_files(database, rows)
    exported_at = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
    manifest = {
        "schema_version": BUNDLE_SCHEMA,
        "exported_at": exported_at,
        "project": {
            "id": project["id"],
            "name": project["name"],
            "description": project.get("description") or "",
        },
        "tables": {
            table: {"columns": schema[table], "rows": len(table_rows)}
            for table, table_rows in rows.items()
        },
        "files": [
            {
                "path": item["path"],
                "sha256": item["sha256"],
                "size_bytes": item["size_bytes"],
            }
            for item in files
        ],
    }
    database_payload = {
        "schema_version": BUNDLE_SCHEMA,
        "project_id": project_id,
        "columns": schema,
        "tables": rows,
    }

    temporary = output.with_name(output.name + ".tmp")
    temporary.unlink(missing_ok=True)
    try:
        with zipfile.ZipFile(
            temporary, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9,
        ) as archive:
            archive.writestr(
                "manifest.json",
                json.dumps(manifest, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
            )
            archive.writestr(
                "database.json",
                json.dumps(database_payload, ensure_ascii=False, separators=(",", ":")) + "\n",
            )
            for item in files:
                archive.write(item["_source"], "execution/" + item["path"])
        os.replace(temporary, output)
    except BaseException:
        temporary.unlink(missing_ok=True)
        raise

    return {
        "output": str(output),
        "bytes": output.stat().st_size,
        "project_id": project_id,
        "project_name": project["name"],
        "tables": len(rows),
        "rows": sum(len(table_rows) for table_rows in rows.values()),
        "files": len(files),
        "artifact_bytes": sum(item["size_bytes"] for item in files),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database", type=Path, default=DEFAULT_DATABASE)
    parser.add_argument("--project-id", required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--force", action="store_true")
    args = parser.parse_args()
    try:
        summary = export_case(
            args.database, args.project_id, args.output, force=args.force,
        )
    except (OSError, ValueError, sqlite3.Error, zipfile.BadZipFile) as error:
        print(f"export failed: {error}", file=sys.stderr)
        return 1
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
