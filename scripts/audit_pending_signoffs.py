"""Read-only report of hidden signed revisions without independently usable planning input."""

import argparse
from contextlib import closing
import json
from pathlib import Path
import sqlite3

from backend.main import create_app


def audit(database):
    repo = create_app(database).state.discussion.repo
    uri = Path(database).resolve(strict=True).as_uri() + "?mode=ro"
    with closing(sqlite3.connect(uri, uri=True)) as conn:
        conn.row_factory = sqlite3.Row
        conn.execute("BEGIN")
        for project, session in conn.execute("SELECT project_id,id FROM discussion_sessions WHERE deleted_at IS NOT NULL"):
            for draft in repo.pending_signoffs(conn, project, session):
                yield {"project_id": project, "session_id": session, "draft_id": draft}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("database", type=Path)
    print(json.dumps(list(audit(parser.parse_args().database)), indent=2))
