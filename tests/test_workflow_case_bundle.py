"""Portable workflow case export/import regression."""

from pathlib import Path
import sqlite3
import sys

from fastapi.testclient import TestClient

from backend.main import create_app


ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

from export_workflow_case import export_case  # noqa: E402
from import_workflow_case import import_case  # noqa: E402


PROJECT_ID = "12b2d2a9-b197-4b1d-b4c0-00c54a68b8a4"
BUNDLE = ROOT / "workflow-cases" / "neon-snake-workflow.zip"


def test_neon_snake_case_bundle_round_trip(tmp_path):
    database = tmp_path / "case.sqlite3"
    imported = import_case(BUNDLE, database)
    assert imported["status"] == "imported"
    assert imported["project_id"] == PROJECT_ID
    assert imported["rows"] == 10057
    assert imported["files"] == 558

    again = import_case(BUNDLE, database)
    assert again["status"] == "already_present"

    connection = sqlite3.connect(database)
    connection.row_factory = sqlite3.Row
    try:
        assert connection.execute("PRAGMA foreign_key_check").fetchall() == []
        assert connection.execute("SELECT COUNT(*) FROM projects").fetchone()[0] == 1
        assert connection.execute(
            "SELECT COUNT(*) FROM discussion_sessions WHERE project_id=?", (PROJECT_ID,)
        ).fetchone()[0] == 8
        assert connection.execute(
            "SELECT COUNT(*) FROM execution_runs WHERE project_id=?", (PROJECT_ID,)
        ).fetchone()[0] == 46
        assembly = connection.execute(
            """SELECT a.run_id, a.archive_path
               FROM execution_assemblies a
               JOIN run_refs r ON r.id=a.run_id
               WHERE r.project_id=? AND a.archive_path IS NOT NULL
               ORDER BY a.run_id LIMIT 1""",
            (PROJECT_ID,),
        ).fetchone()
        assert assembly is not None
        assert (
            Path(str(database) + ".execution") / assembly["run_id"] / assembly["archive_path"]
        ).is_file()
    finally:
        connection.close()

    with TestClient(create_app(database)) as client:
        projects = client.get("/api/v1/projects")
        assert projects.status_code == 200
        project = next(item for item in projects.json() if item["id"] == PROJECT_ID)
        assert project["stage"] == "execution"
        quality = client.get(f"/api/v1/projects/{PROJECT_ID}/execution-quality")
        assert quality.status_code == 200
        assert quality.json()["execution"]["runs"] == 46

    exported = export_case(database, PROJECT_ID, tmp_path / "re-export.zip")
    assert exported["project_id"] == PROJECT_ID
    assert exported["tables"] == imported["tables"]
    assert exported["rows"] == imported["rows"]
    assert exported["files"] == imported["files"]
